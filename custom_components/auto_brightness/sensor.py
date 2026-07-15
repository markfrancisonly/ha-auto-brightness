from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN, TARGET_REST


async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    controller = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([StatusSensor(controller, entry)])


class StatusSensor(SensorEntity):
    _attr_should_poll = False

    def __init__(self, controller, entry: ConfigEntry) -> None:
        self._c = controller
        self._entry = entry
        self._attr_name = f"{controller.name} Auto Brightness"
        self._attr_unique_id = f"{entry.entry_id}_status"

    @property
    def native_value(self) -> str | None:
        # When active, surface the last DELIVERED change as "active  <in> → <out>"
        # so the input and output are visible at a glance. The values come from
        # the last actual brightness send, so the state moves only on a real
        # change — not on every input->output remap. Other statuses
        # (waiting for sensor, error, stopped, …) are shown verbatim.
        status = self._c.status
        if status == "active" and self._c.last_sent_target is not None:
            src = self._c.last_sent_source
            if src is None:
                src_txt = "?"
            else:
                # Trim noise: at most one decimal, no trailing zeros (123.2, 65).
                src_txt = f"{src:.1f}".rstrip("0").rstrip(".")
            return f"active  {src_txt} → {self._c.last_sent_target}"
        return status

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        # Ordered most-relevant first: the last delivered input/output, then the
        # delivery target, then tuning + error, then the screen-power block.
        # (No last_update — HA already stamps last_changed/last_updated.)
        attrs: dict[str, Any] = {
            # Input/output of the last brightness actually delivered.
            "source_brightness": self._c.last_sent_source,
            "target_brightness": self._c.last_sent_target,
            "target_type": self._c.target_type,
        }

        # Only the active delivery method's target is exposed; request/response
        # details are debug-log only.
        if self._c.target_type == TARGET_REST:
            attrs["url_template"] = self._c.url_template
        else:
            attrs["notify_target"] = self._c.notify_target

        # Deadband: minimum % change vs the last sent value required to send.
        # Delivery is otherwise responsive — no fixed update interval.
        attrs["deadband_percent"] = self._c.deadband_percent
        attrs["last_error"] = self._c.last_error

        if self._c.screen_power_enabled:
            wake_state = self._c.hass.states.get(
                self._c.screen_wake_sensor_entity_id
            )
            attrs.update(
                {
                    "screen_wake_sensor": self._c.screen_wake_sensor_entity_id,
                    "screen_wake_sensor_state": (
                        wake_state.state if wake_state is not None else None
                    ),
                    "screen_on_grace_seconds": self._c.screen_on_grace_seconds,
                    "last_screen_command": self._c.last_screen_command,
                }
            )

        # Home Assistant renders None-valued attributes as "Unknown"; omit
        # anything unset.
        return {key: value for key, value in attrs.items() if value is not None}

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name=f"{self._c.name} Auto Brightness",
            manufacturer="Custom",
            model="Auto Brightness Controller",
        )

    async def async_added_to_hass(self) -> None:
        self._c.register_status_listener(self._on_update)

    async def async_will_remove_from_hass(self) -> None:
        self._c.unregister_status_listener(self._on_update)

    def _on_update(self) -> None:
        self.async_write_ha_state()
