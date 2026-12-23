"""Brightness and screen power through one light entity."""

import asyncio

import pytest

from .conftest import GRACE, LIGHT, LUX, MOTION, NUMBER, STATUS


async def test_follows_the_light_level(hass, screen, setup, report, wait):
    await setup(lux="100")
    assert screen.take() == [("on", 100)]
    assert hass.states.get(STATUS).state == "active  100 → 100"

    await report(LUX, "102")  # within the deadband
    assert screen.take() == []

    await wait(GRACE + 1)
    await report(LUX, "10")
    assert screen.take() == [("on", 1), ("off", None)]
    assert hass.states.get(STATUS).state == "active  screen off"


async def test_motion_wakes_a_dark_screen_and_grace_holds_it(
    hass, screen, setup, report, wait
):
    await setup()
    screen.take()
    await report(MOTION, "on")
    assert screen.take() == [("on", None)]
    await report(MOTION, "off")
    await wait(GRACE / 2)
    assert ("off", None) not in screen.take()
    await wait(GRACE)
    assert screen.take()[-1] == ("off", None)


async def test_screen_woken_in_the_dark_is_dimmed_after_the_grace(
    hass, screen, setup, report, wait
):
    """Started dark with the screen off, so no level was ever delivered and the
    screen wakes at its own old one."""
    await setup()
    status = hass.states.get(STATUS)
    await report(MOTION, "on")
    screen.take()
    await wait(GRACE + 1)
    assert screen.take() == [("on", 1)]
    assert "target_brightness" not in status.attributes


async def test_motion_wakes_a_screen_someone_turned_off(hass, screen, setup, report):
    await setup(lux="100")
    screen.changed_by_someone(False)
    await hass.async_block_till_done()
    status = hass.states.get(STATUS)
    screen.take()
    await report(MOTION, "on")
    assert screen.take() == [("on", None)]
    assert status.state == "active  screen off"


async def test_a_screen_someone_turned_off_is_not_relit_by_readings(
    hass, screen, setup, report, wait
):
    for lux, motion, change in (("100", "off", "101"), ("10", "on", "11")):
        entry = await setup(lux=lux, motion=motion)
        await wait(GRACE + 1)
        screen.changed_by_someone(False)
        await hass.async_block_till_done()
        screen.take()
        await report(LUX, change)
        await wait(GRACE + 1)
        assert screen.take() == [], lux
        assert await hass.config_entries.async_remove(entry.entry_id)
        screen.changed_by_someone(False)


async def test_a_new_level_relights_a_screen_someone_turned_off(
    hass, screen, setup, report
):
    await setup(lux="100")
    screen.changed_by_someone(False)
    await hass.async_block_till_done()
    screen.take()
    await report(LUX, "200")
    assert screen.take() == [("on", 200)]
    assert hass.states.get(STATUS).state == "active  200 → 200"


async def test_a_tap_after_someone_turned_it_off_gets_the_grace(
    hass, screen, setup, report, wait
):
    await setup(motion="on")
    await wait(GRACE + 1)
    screen.changed_by_someone(True)
    await hass.async_block_till_done()
    await wait(GRACE + 1)
    screen.changed_by_someone(False)
    await hass.async_block_till_done()
    screen.changed_by_someone(True)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "active  screen on"
    screen.take()

    await report(MOTION, "off")
    assert screen.take() == []
    await wait(GRACE + 1)
    assert screen.take()[-1] == ("off", None)


async def test_tap_in_the_dark_shows_the_screen_on(hass, screen, setup, wait):
    await setup()
    screen.changed_by_someone(True)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "active  screen on"
    await wait(GRACE + 1)
    assert hass.states.get(LIGHT).state == "off"
    assert hass.states.get(STATUS).state == "active  screen off"


async def test_rising_light_turns_the_screen_on_once(hass, screen, setup, report):
    """Whether the light reports before or after its command returns."""
    for late in (False, True):
        screen.reports_late = late
        entry = await setup()
        screen.take()
        await report(LUX, "100")
        assert screen.take() == [("on", 100)]
        assert hass.states.get(STATUS).state == "active  100 → 100"
        assert await hass.config_entries.async_remove(entry.entry_id)
        screen.changed_by_someone(False)


async def test_returning_light_gets_the_level_again(hass, screen, setup):
    await setup(lux="100")
    screen.take()
    screen._attr_available = False
    screen.async_write_ha_state()
    await hass.async_block_till_done()
    screen._attr_available = True
    screen.changed_by_someone(True)
    await hass.async_block_till_done()
    assert screen.take()[0] == ("on", 100)


async def test_no_data_no_action(hass, screen, setup, report, wait):
    for gone in ("unavailable", "unknown", "nan", "inf", "dark", None):
        entry = await setup()
        await report(MOTION, "on")
        await report(LUX, gone)
        assert hass.states.get(STATUS).state == "waiting for sensor", gone
        await wait(GRACE + 1)
        screen.take()
        await report(MOTION, "off")
        assert screen.take() == [], gone
        assert await hass.config_entries.async_remove(entry.entry_id)
        screen.changed_by_someone(False)


async def _set_number(hass, value, blocking=True):
    await hass.services.async_call(
        "number", "set_value", {"entity_id": NUMBER, "value": value}, blocking=blocking
    )


async def test_manual_level_wakes_the_screen_at_that_level(hass, screen, setup, wait):
    await setup()
    screen.take()
    await _set_number(hass, 40)
    await hass.async_block_till_done()
    assert screen.take() == [("on", 40)]
    await wait(GRACE + 1)
    assert screen.take() == [("on", 1), ("off", None)]


@pytest.mark.parametrize("screen_power", [True, False])
async def test_manual_level_is_sent_even_within_the_deadband(
    hass, screen, setup, screen_power
):
    """Set while the light level's own brightness is still on its way."""
    await setup(lux="100", screen_off_at_zero=screen_power)
    screen.gate = asyncio.Event()
    hass.states.async_set(LUX, "200")
    await asyncio.sleep(0.01)
    screen.take()
    await _set_number(hass, 202, blocking=False)
    await asyncio.sleep(0.01)
    screen.gate.set()
    await hass.async_block_till_done()
    assert screen.take()[-1] == ("on", 202)
    assert hass.states.get(NUMBER).state == "202.0"


async def test_unload_wakes_a_screen_it_turned_off(hass, screen, setup, report, wait):
    entry = await setup(lux="100")
    await wait(GRACE + 1)
    await report(LUX, "0")
    screen.take()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert screen.take() == [("on", None)]


async def test_level_that_turns_the_screen_on_is_the_last_command(
    hass, screen, setup, report, wait
):
    await setup(lux="100")
    await wait(GRACE + 1)
    await report(LUX, "0")
    assert hass.states.get(STATUS).attributes["last_screen_command"] == "light.turn_off"
    await report(LUX, "100")
    assert hass.states.get(STATUS).attributes["last_screen_command"] == "light.turn_on"
