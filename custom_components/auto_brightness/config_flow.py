from __future__ import annotations

from typing import Any, Dict, List, Optional

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import slugify
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    DOMAIN,
    CONF_NAME,
    CONF_SENSOR_ENTITY,
    CONF_MAPPING,
    CONF_MIN_CHANGE_PERCENT,
    CONF_URL_TEMPLATE,
    CONF_TARGET_TYPE,
    CONF_NOTIFY_TARGET,
    CONF_LIGHT_ENTITY,
    CONF_SCREEN_OFF_AT_ZERO,
    CONF_SCREEN_WAKE_SENSOR,
    CONF_SCREEN_ON_GRACE,
    DEFAULT_MIN_CHANGE_PERCENT,
    DEFAULT_TARGET_TYPE,
    DEFAULT_SCREEN_OFF_AT_ZERO,
    DEFAULT_SCREEN_ON_GRACE,
    TARGET_REST,
    TARGET_ANDROID,
    TARGET_IOS,
    TARGET_LIGHT,
    SCREEN_POWER_TARGETS,
)
from .helpers import (
    parse_map_string,
    canonical_notify_target,
    format_map_string,
)

DEFAULT_MAPPING = "0:0, 128:128, 255:200"
DEFAULT_URL_TEMPLATE = "http://kiosk/brightness/{brightness}"
# The form texts name the placeholder; it cannot be written in them literally.
FORM_PLACEHOLDERS = {"placeholder": "{brightness}"}

# Delivery-method dropdown. Labels here are shown verbatim; translations/*.json
# can override them via the select's translation_key if desired.
TARGET_TYPE_OPTIONS = [
    {"value": TARGET_REST, "label": "REST endpoint (GET a URL)"},
    {"value": TARGET_ANDROID, "label": "Mobile app companion — Android"},
    {"value": TARGET_IOS, "label": "Mobile app companion — iOS"},
    {"value": TARGET_LIGHT, "label": "Light entity (brightness + power)"},
]


def _mobile_app_targets(hass: HomeAssistant) -> List[Dict[str, str]]:
    """Dropdown options: one per registered mobile-app companion device.

    Sourced from the ``mobile_app`` config entries — every device the
    companion app has registered — so the picker stays complete even when a
    device's app is momentarily offline. (The live notify-services list drops
    disconnected devices, which is why an offline wallpanel used to be missing
    and had to be typed by hand.)

    The stored ``value`` is the device's notify id, ``notify.mobile_app_<slug>``,
    built with HA's own :func:`slugify` so it matches the service name the
    mobile_app integration registers. The ``label`` is the friendly device
    name shown in the dropdown.
    """
    options: List[Dict[str, str]] = []
    seen: set = set()
    try:
        entries = hass.config_entries.async_entries("mobile_app")
    except Exception:  # pragma: no cover - defensive
        entries = []
    for entry in entries:
        device_name = (entry.data or {}).get("device_name")
        if not device_name:
            continue
        value = f"notify.mobile_app_{slugify(device_name)}"
        if value in seen:
            continue
        seen.add(value)
        options.append({"value": value, "label": device_name})
    options.sort(key=lambda o: o["label"].lower())
    return options


def _clearable(key: str, value: Any) -> vol.Optional:
    """An optional field pre-filled with ``value``. A default would put the old
    value back when the user clears the field."""
    return vol.Optional(key, description={"suggested_value": value or None})


def _build_schema(hass: HomeAssistant, d: Dict[str, Any]) -> vol.Schema:
    """Build the shared config/options schema, pre-filled from ``d``."""
    mobile_targets = _mobile_app_targets(hass)

    # sensor_entity_id has no sensible default on first setup.
    if d.get(CONF_SENSOR_ENTITY):
        sensor_key = vol.Required(CONF_SENSOR_ENTITY, default=d[CONF_SENSOR_ENTITY])
    else:
        sensor_key = vol.Required(CONF_SENSOR_ENTITY)

    # Pre-fill the companion dropdown only with a device that still exists.
    # A stored target whose companion registration was removed (the tablet
    # moved to another delivery method) would otherwise be validated against
    # the current device list on every save and block the whole form.
    stored_notify = canonical_notify_target(d.get(CONF_NOTIFY_TARGET, ""))
    if not any(o["value"] == stored_notify for o in mobile_targets):
        stored_notify = ""

    return vol.Schema(
        {
            # --- Identity + input ---
            vol.Required(CONF_NAME, default=d.get(CONF_NAME, "")): TextSelector(
                TextSelectorConfig(multiline=False)
            ),
            sensor_key: EntitySelector(EntitySelectorConfig(domain=["sensor"])),
            vol.Required(CONF_MAPPING, default=d.get(CONF_MAPPING, DEFAULT_MAPPING)): TextSelector(
                TextSelectorConfig(multiline=False)
            ),
            # --- Delivery ---
            vol.Required(
                CONF_TARGET_TYPE, default=d.get(CONF_TARGET_TYPE, DEFAULT_TARGET_TYPE)
            ): SelectSelector(
                SelectSelectorConfig(
                    options=TARGET_TYPE_OPTIONS, mode=SelectSelectorMode.DROPDOWN
                )
            ),
            # Used only when target type is REST.
            _clearable(CONF_URL_TEMPLATE, d.get(CONF_URL_TEMPLATE)): TextSelector(
                TextSelectorConfig(multiline=False)
            ),
            # Used only when target type is a mobile-app companion. Pure dropdown
            # of registered companion DEVICE names (label); the notify service is
            # stored as the value but never shown.
            _clearable(CONF_NOTIFY_TARGET, stored_notify): SelectSelector(
                SelectSelectorConfig(
                    options=mobile_targets,
                    custom_value=False,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            # Used only when target type is a light entity (e.g. a kiosk app's
            # light.<device>_screen): brightness and power in one entity.
            _clearable(CONF_LIGHT_ENTITY, d.get(CONF_LIGHT_ENTITY)): EntitySelector(
                EntitySelectorConfig(domain=["light"])
            ),
            # Deadband: min % change (of 0-255) before a send.
            vol.Optional(
                CONF_MIN_CHANGE_PERCENT,
                default=d.get(CONF_MIN_CHANGE_PERCENT, DEFAULT_MIN_CHANGE_PERCENT),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0, max=100, step=1, mode=NumberSelectorMode.BOX,
                    unit_of_measurement="%",
                )
            ),
            # --- Android screen power (optional) ---
            vol.Optional(
                CONF_SCREEN_OFF_AT_ZERO,
                default=bool(
                    d.get(CONF_SCREEN_OFF_AT_ZERO, DEFAULT_SCREEN_OFF_AT_ZERO)
                ),
            ): BooleanSelector(),
            _clearable(
                CONF_SCREEN_WAKE_SENSOR, d.get(CONF_SCREEN_WAKE_SENSOR)
            ): EntitySelector(EntitySelectorConfig(domain=["binary_sensor"])),
            vol.Optional(
                CONF_SCREEN_ON_GRACE,
                default=float(d.get(CONF_SCREEN_ON_GRACE, DEFAULT_SCREEN_ON_GRACE)),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0, max=3600, step=1, mode=NumberSelectorMode.BOX,
                    unit_of_measurement="s",
                )
            ),
        }
    )


def _validate(user_input: Dict[str, Any], errors: Dict[str, str]) -> None:
    """Validate common fields plus the field required by the chosen target type."""
    if not user_input.get(CONF_NAME):
        errors[CONF_NAME] = "required"

    # Validate the map the same way the controller parses it, so a map that
    # would crash setup (e.g. 'on:off', '0:', ':5') is rejected in the form.
    try:
        parse_map_string(user_input.get(CONF_MAPPING, ""))
    except ValueError:
        errors[CONF_MAPPING] = "invalid_mapping"

    target_type = user_input.get(CONF_TARGET_TYPE, DEFAULT_TARGET_TYPE)
    if target_type == TARGET_REST:
        if "{brightness}" not in user_input.get(CONF_URL_TEMPLATE, ""):
            errors[CONF_URL_TEMPLATE] = "invalid_url_template"
    elif target_type == TARGET_LIGHT:
        if not user_input.get(CONF_LIGHT_ENTITY):
            errors[CONF_LIGHT_ENTITY] = "light_entity_required"
    else:  # android / ios — validate the canonical value so 'notify.' -> '' is caught
        if not canonical_notify_target(user_input.get(CONF_NOTIFY_TARGET)):
            errors[CONF_NOTIFY_TARGET] = "notify_target_required"

    if user_input.get(CONF_SCREEN_OFF_AT_ZERO):
        if target_type not in SCREEN_POWER_TARGETS:
            errors[CONF_SCREEN_OFF_AT_ZERO] = "screen_off_android_only"
        if not user_input.get(CONF_SCREEN_WAKE_SENSOR):
            errors[CONF_SCREEN_WAKE_SENSOR] = "wake_sensor_required"


def _normalize(user_input: Dict[str, Any]) -> Dict[str, Any]:
    """Tidy stored values. Both delivery fields are kept — target_type selects
    which one the controller uses at runtime — so switching methods never loses
    the other method's value. The notify target is canonicalised identically to
    how it was validated."""
    data = dict(user_input)
    data[CONF_NOTIFY_TARGET] = canonical_notify_target(data.get(CONF_NOTIFY_TARGET))
    data[CONF_URL_TEMPLATE] = data.get(CONF_URL_TEMPLATE) or ""
    data[CONF_LIGHT_ENTITY] = data.get(CONF_LIGHT_ENTITY) or ""
    data[CONF_SCREEN_OFF_AT_ZERO] = bool(
        data.get(CONF_SCREEN_OFF_AT_ZERO, DEFAULT_SCREEN_OFF_AT_ZERO)
    )
    data[CONF_SCREEN_WAKE_SENSOR] = data.get(CONF_SCREEN_WAKE_SENSOR) or ""
    try:
        data[CONF_SCREEN_ON_GRACE] = float(
            data.get(CONF_SCREEN_ON_GRACE, DEFAULT_SCREEN_ON_GRACE)
        )
    except (TypeError, ValueError):
        data[CONF_SCREEN_ON_GRACE] = float(DEFAULT_SCREEN_ON_GRACE)

    # Normalize the brightness map on save: parse (sorts by lux / reorders),
    # floor every brightness at 0 (negative brightness is meaningless), and —
    # when the screen-off feature is enabled — anchor the darkest point at 0 if
    # the curve never bottoms out there, otherwise the screen could never turn
    # off. The off-band width (the zero plateau) is left to the map's shape.
    # The UPPER end is NOT clamped here: the map is in the target's native units
    # and REST may use any range; the mobile app's 0-255 cap is enforced at send.
    try:
        pairs = [(s, max(0.0, d)) for s, d in parse_map_string(data[CONF_MAPPING])]
        if data[CONF_SCREEN_OFF_AT_ZERO] and pairs and min(d for _, d in pairs) > 0:
            s0, _ = pairs[0]
            pairs[0] = (s0, 0.0)
        data[CONF_MAPPING] = format_map_string(pairs)
    except (KeyError, ValueError):
        pass
    return data


class AutoBrightnessConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: Optional[Dict[str, Any]] = None):
        errors: Dict[str, str] = {}
        if user_input is not None:
            _validate(user_input, errors)
            if not errors:
                data = _normalize(user_input)
                return self.async_create_entry(title=data[CONF_NAME], data=data)

        defaults = user_input or {CONF_URL_TEMPLATE: DEFAULT_URL_TEMPLATE}
        return self.async_show_form(
            step_id="user",
            data_schema=_build_schema(self.hass, defaults),
            errors=errors,
            description_placeholders=FORM_PLACEHOLDERS,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return OptionsFlow(config_entry)


class OptionsFlow(config_entries.OptionsFlow):
    """Options flow."""

    def __init__(self, entry: config_entries.ConfigEntry) -> None:
        self.entry = entry

    async def async_step_init(self, user_input: Optional[Dict[str, Any]] = None):
        errors: Dict[str, str] = {}
        if user_input is not None:
            _validate(user_input, errors)
            if not errors:
                return self.async_create_entry(title="", data=_normalize(user_input))

        defaults = (
            user_input
            if user_input is not None
            else {**self.entry.data, **self.entry.options}
        )
        return self.async_show_form(
            step_id="init",
            data_schema=_build_schema(self.hass, defaults),
            errors=errors,
            description_placeholders=FORM_PLACEHOLDERS,
        )
