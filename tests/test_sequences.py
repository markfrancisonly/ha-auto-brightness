"""Orders of events that once left the screen wrong."""

import asyncio

import pytest

from .conftest import GRACE, LIGHT, LUX, MOTION, STATUS
from .test_options import submit
from .test_screen import _set_number


@pytest.fixture
def off_by_hand(hass, screen):
    async def _off() -> None:
        screen.changed_by_someone(False)
        await hass.async_block_till_done()
        screen.take()

    return _off


async def _while_blocked(hass, lux=None, manual=None):
    """A reading or a manual level while a command is still blocked. The clock is
    frozen, so the loop is turned by hand."""
    if lux is not None:
        hass.states.async_set(LUX, lux)
    if manual is not None:
        await _set_number(hass, manual, blocking=False)
    for _ in range(50):
        await asyncio.sleep(0)


async def test_readings_from_before_the_sensor_was_lost_are_dropped(
    hass, screen, setup, wait
):
    await setup(lux="100")
    await wait(GRACE + 1)
    screen.gate = asyncio.Event()
    await _while_blocked(hass, "0")
    screen.take()  # the dimming, still blocked
    await _while_blocked(hass, "200")
    await _while_blocked(hass, "unavailable")
    screen.gate.set()
    await hass.async_block_till_done()
    assert screen.take() == []


async def test_manual_off_survives_losing_the_sensor(hass, screen, setup, wait):
    await setup(lux="100")
    screen.gate = asyncio.Event()
    await _while_blocked(hass, manual=0)
    await _while_blocked(hass, "unavailable")
    screen.gate.set()
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("off", None)


async def test_only_new_motion_wakes(hass, screen, setup, wait, off_by_hand):
    await setup(lux="100", motion="on")
    await wait(GRACE + 1)
    await off_by_hand()
    hass.states.async_set(MOTION, "on", {"battery": 80})
    await hass.async_block_till_done()
    assert screen.take() == []


@pytest.mark.parametrize("motion", ["off", "on"])
async def test_brightness_going_to_zero_and_back_relights(
    hass, screen, setup, report, off_by_hand, motion
):
    await setup(lux="100", motion=motion)
    await off_by_hand()
    await report(LUX, "0")
    await report(LUX, "100")
    assert screen.take()[-1] == ("on", 100)


@pytest.mark.parametrize("lux", ["10", "unavailable"])
async def test_rename_does_not_touch_the_screen(hass, screen, setup, report, wait, lux):
    entry = await setup(lux="100")
    await wait(GRACE + 1)
    await report(LUX, "10")
    await report(LUX, lux)
    screen.take()
    await submit(hass, entry, name="Study")
    assert screen.take() == []
    assert hass.states.get(LIGHT).state == "off"
    await report(LUX, "100")
    assert screen.take() == [("on", 100)]


async def test_manual_off_twice_before_the_first_is_reported(hass, screen, setup):
    await setup(lux="100")
    screen.held_reports = []
    for _ in range(2):
        await _set_number(hass, 0)
        await hass.async_block_till_done()
    screen.release_reports()
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("off", None)
    assert hass.states.get(STATUS).state == "active  screen off"


async def test_late_reports_of_our_own_commands_are_not_taps(
    hass, screen, setup, report, wait
):
    await setup(lux="100")
    await wait(GRACE + 1)
    screen.held_reports = []
    await report(LUX, "0")
    await report(LUX, "100")
    screen.release_reports()
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "active  100 → 100"


async def test_motion_after_enabling_screen_power(
    hass, screen, setup, report, off_by_hand
):
    entry = await setup(lux="100", screen_off_at_zero=False)
    await report(LUX, "unavailable")
    await off_by_hand()
    await submit(hass, entry, screen_off_at_zero=True)
    await report(MOTION, "on")
    assert screen.take() == [("on", None)]


async def test_off_by_hand_outlives_an_options_change(
    hass, screen, setup, off_by_hand
):
    entry = await setup(lux="100")
    await off_by_hand()
    await submit(hass, entry, min_change_percent=10)
    assert screen.take() == []
    await submit(hass, entry, map_string="0:0, 100:150")
    assert screen.take() == [("on", 150)]


async def test_off_by_hand_outlives_a_reconnect(hass, screen, setup, off_by_hand):
    await setup(lux="100")
    await off_by_hand()
    for available in (False, True):
        screen._attr_available = available
        screen.async_write_ha_state()
        await hass.async_block_till_done()
    assert screen.take() == []


async def test_started_dark_with_motion_is_dimmed_after_the_grace(
    hass, screen, setup, wait
):
    await setup(motion="on")
    assert screen.take() == [("on", None)]
    await wait(GRACE + 1)
    assert screen.take() == [("on", 1)]


async def test_wake_without_a_grace_is_dimmed(hass, screen, setup, report, wait):
    await setup(screen_on_grace_seconds=0)
    await report(MOTION, "on")
    await wait(1)
    assert screen.take()[-1] == ("on", 1)


async def test_a_reading_does_not_replace_a_waiting_manual_level(hass, screen, setup):
    await setup(lux="100")
    screen.gate = asyncio.Event()
    await _while_blocked(hass, "200")
    await _while_blocked(hass, manual=202)
    await _while_blocked(hass, "201")
    screen.gate.set()
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("on", 202)


async def test_a_shorter_grace_counts_from_the_wake(hass, screen, setup, report, wait):
    entry = await setup()
    await report(MOTION, "on")
    await report(MOTION, "off")
    await wait(40)
    await submit(hass, entry, screen_on_grace_seconds=10)
    assert screen.take()[-1] == ("off", None)


async def test_off_by_hand_before_the_first_command(
    hass, screen, setup, report, off_by_hand
):
    screen.changed_by_someone(True)
    await setup(lux="unavailable", motion="on")
    await off_by_hand()
    await report(LUX, "0")
    assert screen.take() == []


async def test_off_by_hand_ends_the_hold(
    hass, screen, setup, report, wait, off_by_hand
):
    """The re-check at its end would bring back the light level's brightness."""
    await setup(lux="100", motion="on")
    await _set_number(hass, 40)
    await hass.async_block_till_done()
    await off_by_hand()
    await wait(GRACE + 1)
    assert screen.take() == []


async def test_options_that_keep_the_target_send_nothing(hass, screen, setup):
    entry = await setup(lux="100")
    screen.take()
    await submit(hass, entry, min_change_percent=10)
    assert screen.take() == []


@pytest.mark.parametrize("woken_by", ["motion", "tap"])
@pytest.mark.parametrize("sensor_lost", ["before the wake", "after the wake"])
async def test_manual_off_does_not_outlive_a_wake(
    hass, screen, setup, report, wait, woken_by, sensor_lost
):
    await setup(lux="100")
    await _set_number(hass, 0)
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("off", None)
    if sensor_lost == "before the wake":
        await report(LUX, "unavailable")
    if woken_by == "tap":
        screen.changed_by_someone(True)
        await hass.async_block_till_done()
    else:
        await report(MOTION, "on")
    await report(LUX, "unavailable")
    await wait(GRACE + 1)
    screen.take()
    await report(MOTION, "on")
    await report(MOTION, "off")
    await wait(GRACE + 1)
    assert ("off", None) not in screen.take()


async def test_manual_off_wins_over_a_level_still_being_sent(hass, screen, setup):
    await setup()
    screen.gate = asyncio.Event()
    await _while_blocked(hass, manual=40)
    await _while_blocked(hass, manual=0)
    screen.gate.set()
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("off", None)


async def test_clearing_an_unused_target_sends_nothing(
    hass, screen, setup, off_by_hand
):
    entry = await setup(lux="100", url_template="http://kiosk.test/{brightness}")
    await off_by_hand()
    await submit(hass, entry, drop=("url_template",))
    assert screen.take() == []


async def test_manual_off_right_after_a_start_without_data(
    hass, screen, setup, report
):
    screen.changed_by_someone(True)
    await setup(lux="unavailable", motion="on")
    await _set_number(hass, 0)
    await hass.async_block_till_done()
    assert screen.take() == [("on", 1)]
    await report(MOTION, "off")
    assert screen.take() == [("off", None)]
