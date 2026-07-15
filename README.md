# ha-auto-brightness

Home Assistant custom integration that drives a wall-panel/tablet screen brightness from an
ambient light sensor: responsive curve mapping (deadband, no polling), Android screen power
management (screen-off command with wake grace), delivery via the companion app notify command
channel, and tuning helpers (output number, capture/update buttons, feedback sensor).

## Install

Copy `custom_components/auto_brightness/` into `<config>/custom_components/` and restart.
