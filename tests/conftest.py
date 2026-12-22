"""Fixtures: a real light entity standing in for the tablet screen, and helpers
to run one controller against it."""

import asyncio
from datetime import timedelta

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    setup_test_component_platform,
)

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

LUX, MOTION, LIGHT = "sensor.lux", "binary_sensor.motion", "light.panel"
STATUS = "sensor.desk_auto_brightness"
NUMBER = "number.desk_auto_brightness_brightness"
GRACE = 60


class Screen(LightEntity):
    """A tablet screen: keeps its own level while off, and records commands as
    ("on", level or None) and ("off", None)."""

    _attr_name = "Panel"
    _attr_should_poll = False
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    def __init__(self) -> None:
        self._attr_is_on = False
        self._attr_brightness = 200
        self.calls: list[tuple[str, int | None]] = []
        self.gate: asyncio.Event | None = None  # commands wait here when set
        self.reports_late = False  # state follows after the command returns
        self.held_reports: list[bool] | None = None  # or only on release_reports

    async def _set(self, is_on: bool) -> None:
        if self.gate:
            await self.gate.wait()
        if self.held_reports is not None:
            self.held_reports.append(is_on)
        elif self.reports_late:
            self.hass.loop.call_soon(self.changed_by_someone, is_on)
        else:
            self.changed_by_someone(is_on)
            await asyncio.sleep(0)

    async def async_turn_on(self, **kwargs) -> None:
        self.calls.append(("on", kwargs.get(ATTR_BRIGHTNESS)))
        self._attr_brightness = kwargs.get(ATTR_BRIGHTNESS, self._attr_brightness)
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        self.calls.append(("off", None))
        await self._set(False)

    def changed_by_someone(self, is_on: bool) -> None:
        """The screen changed, by our command or by a tap or the power key."""
        self._attr_is_on = is_on
        self.async_write_ha_state()

    def release_reports(self) -> None:
        reports, self.held_reports = self.held_reports, None
        for is_on in reports:
            self.changed_by_someone(is_on)

    def take(self) -> list[tuple[str, int | None]]:
        """The commands since the last look."""
        calls, self.calls = self.calls, []
        return calls


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    """Load this repository's component."""


@pytest.fixture
async def screen(hass) -> Screen:
    entity = Screen()
    setup_test_component_platform(hass, "light", [entity])
    assert await async_setup_component(hass, "light", {"light": {"platform": "test"}})
    await hass.async_block_till_done()
    return entity


@pytest.fixture
def setup(hass):
    """Start a controller; the map is 0 up to 80 lx, then rises to 255."""

    async def _setup(lux="0", motion="off", **options) -> MockConfigEntry:
        hass.states.async_set(LUX, lux)
        hass.states.async_set(MOTION, motion)
        entry = MockConfigEntry(
            domain="auto_brightness",
            title="Desk",
            data={
                "name": "Desk",
                "sensor_entity_id": LUX,
                "map_string": "0:0, 80:0, 100:100, 255:255",
                "min_change_percent": 5,
                "target_type": "light",
                "light_entity_id": LIGHT,
                "screen_off_at_zero": True,
                "screen_wake_sensor_entity_id": MOTION,
                "screen_on_grace_seconds": GRACE,
                **options,
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _setup


@pytest.fixture
def report(hass):
    """Give a sensor a new state and let everything settle."""

    async def _report(entity_id: str, state: str | None) -> None:
        if state is None:
            hass.states.async_remove(entity_id)
        else:
            hass.states.async_set(entity_id, state)
        await hass.async_block_till_done()

    return _report


@pytest.fixture
def wait(hass, freezer):
    """Let time pass, running the timers that fall due."""

    async def _wait(seconds: float) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    return _wait
