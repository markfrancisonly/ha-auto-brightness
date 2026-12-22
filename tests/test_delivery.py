"""Delivery over REST and the Android companion app."""

import asyncio

from pytest_homeassistant.common import async_mock_service

from .conftest import LUX, NUMBER, STATUS

URL = "http://kiosk.test/brightness/{}"
REST = {
    "target_type": "rest",
    "url_template": URL.format("{brightness}"),
    "screen_off_at_zero": False,
}
ANDROID = {"target_type": "android", "notify_target": "notify.mobile_app_desk"}


async def test_rest_refusal_is_an_error_and_is_retried(
    hass, setup, report, aioclient_mock
):
    aioclient_mock.get(URL.format(100), status=500)
    await setup(lux="100", **REST)
    status = hass.states.get(STATUS)
    assert status.state == "error"
    assert "500" in status.attributes["last_error"]
    assert "target_brightness" not in status.attributes

    aioclient_mock.clear_requests()
    aioclient_mock.get(URL.format(100), text="ok")
    await report(LUX, "100.1")
    assert aioclient_mock.call_count == 1
    assert hass.states.get(STATUS).state == "active  100.1 → 100"


async def test_failed_manual_level_is_retried(hass, setup, report, aioclient_mock):
    aioclient_mock.get(URL.format(100), text="ok")
    await setup(lux="100", **REST)
    for status, act in ((500, None), (200, "100.1")):
        aioclient_mock.clear_requests()
        aioclient_mock.get(URL.format(100), status=status)
        if act:
            await report(LUX, act)
        else:
            await hass.services.async_call(
                "number", "set_value", {"entity_id": NUMBER, "value": 100}, blocking=True
            )
            await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "active  100.1 → 100"


async def test_rest_timeout_says_what_happened(hass, setup, aioclient_mock):
    aioclient_mock.get(URL.format(100), exc=TimeoutError())
    await setup(lux="100", **REST)
    assert hass.states.get(STATUS).attributes["last_error"] == "TimeoutError"


async def test_manual_level_recovering_from_an_error_still_waits_for_the_sensor(
    hass, setup, aioclient_mock
):
    await setup(lux="unavailable", **REST)
    for status, expected in ((500, "error"), (200, "waiting for sensor")):
        aioclient_mock.clear_requests()
        aioclient_mock.get(URL.format(40), status=status)
        await hass.services.async_call(
            "number", "set_value", {"entity_id": NUMBER, "value": 40}, blocking=True
        )
        await hass.async_block_till_done()
        assert hass.states.get(STATUS).state == expected


async def test_android_screen_is_turned_on_at_startup(hass, setup):
    calls = async_mock_service(hass, "notify", "mobile_app_desk")
    await setup(lux="100", **ANDROID)
    assert [call.data["message"] for call in calls] == [
        "command_screen_brightness_level",
        "command_screen_on",
    ]


async def test_android_manual_level_wakes_then_sets(hass, setup):
    calls = async_mock_service(hass, "notify", "mobile_app_desk")
    await setup(**ANDROID)
    calls.clear()
    await hass.services.async_call(
        "number", "set_value", {"entity_id": NUMBER, "value": 40}, blocking=True
    )
    await hass.async_block_till_done()
    assert [(c.data["message"], c.data["data"].get("command")) for c in calls] == [
        ("command_screen_on", None),
        ("command_screen_brightness_level", 40),
    ]


async def test_nothing_is_sent_after_stop(hass, setup):
    """A manual level waiting behind another command when the entry stops."""
    sent, gate = [], asyncio.Event()

    async def notify(call):
        sent.append(call.data["message"])
        await gate.wait()

    gate.set()
    hass.services.async_register("notify", "mobile_app_desk", notify)
    entry = await setup(lux="100", **ANDROID)
    controller = hass.data["auto_brightness"][entry.entry_id]
    gate.clear()
    hass.states.async_set(LUX, "200")
    await asyncio.sleep(0.01)
    sent.clear()
    manual = hass.async_create_task(controller.async_set_output(40))
    await asyncio.sleep(0)
    stop = hass.async_create_task(controller.async_stop())
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(manual, stop)
    await hass.async_block_till_done()
    assert sent == []
    assert controller._unsub_grace is None
