from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN


async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    controller = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            RememberLevelButton(controller, entry),
            ApplyOutputButton(controller, entry),
        ]
    )


class _BaseButton(ButtonEntity):
    _attr_should_poll = False

    def __init__(self, controller, entry: ConfigEntry) -> None:
        self._c = controller
        self._entry = entry

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, self._entry.entry_id)})


class RememberLevelButton(_BaseButton):
    """Learn a lux->brightness point: read the current light level and the
    Output brightness, and write that pair into the map for hands-on tuning."""

    _attr_icon = "mdi:map-marker-plus"

    def __init__(self, controller, entry: ConfigEntry) -> None:
        super().__init__(controller, entry)
        self._attr_name = f"{controller.name} Auto Brightness Remember This Level"
        # unique_id kept stable so existing entities aren't orphaned/renamed.
        self._attr_unique_id = f"{entry.entry_id}_capture_map_point"

    @property
    def available(self) -> bool:
        # Needs a Brightness value to remember (a sent command or a manual set).
        return self._c.output_setpoint is not None

    async def async_press(self) -> None:
        await self._c.async_capture_map_point()

    async def async_added_to_hass(self) -> None:
        # Re-evaluate availability as the Output setpoint appears/changes.
        self._c.register_status_listener(self._on_update)

    async def async_will_remove_from_hass(self) -> None:
        self._c.unregister_status_listener(self._on_update)

    def _on_update(self) -> None:
        self.async_write_ha_state()


class ApplyOutputButton(_BaseButton):
    """Send the Brightness value to the device now (manual apply)."""

    _attr_icon = "mdi:brightness-7"

    def __init__(self, controller, entry: ConfigEntry) -> None:
        super().__init__(controller, entry)
        self._attr_name = f"{controller.name} Auto Brightness Apply Brightness"
        # unique_id kept stable so existing entities aren't orphaned/renamed.
        self._attr_unique_id = f"{entry.entry_id}_update_now"

    async def async_press(self) -> None:
        await self._c.async_apply_output()
