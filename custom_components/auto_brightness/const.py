from __future__ import annotations

DOMAIN = "auto_brightness"

CONF_NAME = "name"
CONF_SENSOR_ENTITY = "sensor_entity_id"
CONF_MAPPING = "map_string"
CONF_MIN_CHANGE_PERCENT = "min_change_percent"
CONF_URL_TEMPLATE = "url_template"

# Delivery method — mutually exclusive per config entry: GET a REST URL, send a
# mobile-app companion notification, or drive a light entity. Android and iOS
# companion apps use different message + data schemas, so each is its own
# target type. A light entity (e.g. a kiosk app that exposes its screen as
# light.<device>_screen) carries brightness AND power in one entity.
CONF_TARGET_TYPE = "target_type"
CONF_NOTIFY_TARGET = "notify_target"
CONF_LIGHT_ENTITY = "light_entity_id"
# Checkbox gating the Android screen-power feature. The key predates the
# threshold and is kept verbatim so stored config entries stay valid.
CONF_SCREEN_OFF_AT_ZERO = "screen_off_at_zero"
CONF_SCREEN_WAKE_SENSOR = "screen_wake_sensor_entity_id"
CONF_SCREEN_ON_GRACE = "screen_on_grace_seconds"

TARGET_REST = "rest"
TARGET_ANDROID = "android"
TARGET_IOS = "ios"
TARGET_LIGHT = "light"
TARGET_TYPES = (TARGET_REST, TARGET_ANDROID, TARGET_IOS, TARGET_LIGHT)
# Targets that can also switch the screen's power (see screen_off_at_zero).
SCREEN_POWER_TARGETS = (TARGET_ANDROID, TARGET_LIGHT)

# Deadband: skip sending when the brightness changes by less than this percent
# CHANGE relative to the last value actually sent (a real % change, not a % of
# the full scale — so it's scale-independent and works for any REST range).
# Delivery is otherwise responsive — every reading is acted on as it arrives;
# there is no fixed update interval. Stored under the legacy "min_change_percent"
# key for config compatibility.
DEFAULT_MIN_CHANGE_PERCENT = 5
BRIGHTNESS_SCALE = 255

DEFAULT_TARGET_TYPE = TARGET_REST
DEFAULT_SCREEN_OFF_AT_ZERO = False

# After the wake sensor turns the screen on, hold it on at least this long
# before a screen-off is allowed again. 0 disables the hold.
DEFAULT_SCREEN_ON_GRACE = 90  # seconds

# Screen power is decided by the mapped BRIGHTNESS: > 0 = on, 0 = off. The map
# is where you choose the light level at which brightness reaches 0 (screen
# off). There is no separate lux cutoff.

# Companion-app notify payloads. The brightness value is placed under the
# per-platform data key:
#   Android: notify.mobile_app_<device>  message="command_screen_brightness_level"  data={"command": <v>}
#   iOS:     notify.mobile_app_<device>  message="kiosk_set_brightness"             data={"level":   <v>}
MOBILE_APP_MESSAGE = {
    TARGET_ANDROID: "command_screen_brightness_level",
    TARGET_IOS: "kiosk_set_brightness",
}
MOBILE_APP_DATA_KEY = {
    TARGET_ANDROID: "command",
    TARGET_IOS: "level",
}

# Light-entity target: a light's brightness is 1-255 when on, so a mapped 0
# is delivered as the dimmest level while the screen is on; power is
# light.turn_on / light.turn_off.
LIGHT_MIN_BRIGHTNESS = 1
# A light reports a new state shortly after our command returns. Within this
# time such a report is taken for ours, not for someone at the screen.
LIGHT_REPORT_TIMEOUT = 2  # seconds

# Android-only screen power commands. ``command_screen_off`` is provided by
# the user's Android companion-app implementation as the symmetric counterpart
# to the stock ``command_screen_on``. Neither takes a data payload.
ANDROID_SCREEN_ON_MESSAGE = "command_screen_on"
ANDROID_SCREEN_OFF_MESSAGE = "command_screen_off"
