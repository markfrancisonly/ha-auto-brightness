from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN, BRIGHTNESS_SCALE


async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    controller = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([OutputBrightnessNumber(controller, entry)])


class OutputBrightnessNumber(RestoreNumber):
    """The screen brightness (0-255) — the tuning setpoint.

    Its value is what you last set, or the last brightness auto delivered.
    Setting it delivers that brightness immediately (bypassing the map/deadband),
    so it can be nudged to the desired level; Remember This Level saves it and
    Apply Brightness re-sends it. The value is restored across restarts so Apply
    works even before the first delivery (e.g. while waiting for sensor)."""

    _attr_should_poll = False
    _attr_icon = "mdi:brightness-6"
    _attr_native_min_value = 0
    _attr_native_max_value = BRIGHTNESS_SCALE
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, controller, entry: ConfigEntry) -> None:
        self._c = controller
        self._entry = entry
        self._attr_name = f"{controller.name} Auto Brightness Brightness"
        # unique_id kept stable so the existing entity isn't orphaned/renamed.
        self._attr_unique_id = f"{entry.entry_id}_output_brightness"

    @property
    def native_value(self) -> float | None:
        value = self._c.output_setpoint
        return None if value is None else float(value)

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, self._entry.entry_id)})

    async def async_set_native_value(self, value: float) -> None:
        await self._c.async_set_output(int(round(value)))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Seed the controller setpoint from the last saved value, or a mid-scale
        # default if there's nothing to restore — so the Brightness number
        # always has a value and Apply Brightness works immediately (even on a
        # fresh controller that's stuck 'waiting for sensor' and has never
        # delivered a brightness).
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._c.restore_setpoint(int(round(last.native_value)))
        else:
            self._c.restore_setpoint(BRIGHTNESS_SCALE // 2)
        # Follow the controller's setpoint (what you set / the last command).
        self._c.register_status_listener(self._on_update)

    async def async_will_remove_from_hass(self) -> None:
        self._c.unregister_status_listener(self._on_update)

    def _on_update(self) -> None:
        self.async_write_ha_state()
