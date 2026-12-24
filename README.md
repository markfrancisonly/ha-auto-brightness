# Auto Brightness

A Home Assistant integration that adjusts the screen of a tablet or wall display as the room gets
brighter or darker. It can send the brightness to a web address, to the Home Assistant companion app,
or to a light entity that controls the screen. It can also turn the screen off in the dark and wake
it on motion.

## Install

1. Copy `custom_components/auto_brightness/` into `<config>/custom_components/` and restart
   Home Assistant.
2. Go to **Settings → Devices & services → Add integration → Auto Brightness**.
3. Enter a **Name**, select a **Light-level sensor**, check the **Brightness map** and choose a
   **Delivery method**. Add one entry per screen.

## Brightness map

Enter pairs of `sensor reading:brightness`. Values in between are calculated.

With `0:0, 128:128, 255:200`, a reading of 64 gives 64, and readings of 255 or more give 200.
Brightness goes from 0 to 255; only the REST method can send higher values.

Auto Brightness acts on every new reading and always uses the newest one. The **Deadband** skips
small changes. At the default of 5%, after sending 100 it waits for 95 or lower, or 105 or higher.
Raise it if a restless sensor causes too many updates.

## Set the brightness by hand

Each controller has a number and two buttons for this:

- **Brightness** (0–255) sends a level at once, also while the light sensor is offline. If you use
  screen power control, a level above 0 wakes the screen.
- **Remember This Level** saves the current brightness for the current light reading in the map. A
  point at the same rounded reading is replaced.
- **Apply Brightness** sends the current level again.

To tune the map, set a comfortable level, press **Remember This Level**, and repeat in different
light.

## Delivery methods

### REST endpoint

Auto Brightness opens the **REST URL template** with `{brightness}` replaced by the level, for example
`http://kiosk/brightness/{brightness}`. If the server answers with an error, the next reading tries
again.

The status sensor shows this template, and an error in the normal log contains the full URL. Keep
passwords out of it.

### Mobile app companion

Choose Android or iOS and select the **Companion device**. Auto Brightness sends
`command_screen_brightness_level` to an Android app, and `kiosk_set_brightness` to an iOS app. The app
must support that command.

### Light entity

Select the **Screen light entity**, such as the screen light that a kiosk app offers. A light has
brightness 1–255, so 0 is sent as 1:

- With screen power control off, that turns on a screen that was off.
- With screen power control on, it only dims a screen that is already on.

## Turn the screen off in the dark

Screen power control works with Android and light entities. Choose a binary sensor that wakes the
screen, such as a motion sensor, and enable **turn the screen off when the mapped brightness is 0**.

On Android, first check that your app supports `command_screen_off`. The standard companion app only
has `command_screen_on`.

- **Off:** a brightness of 0 turns the screen off. To choose when, give the whole dark range the
  value `0`: with `0:0, 80:0, 200:180` the screen is off below 80. If no point in your map is `0`,
  saving the settings changes the lowest one to `0`.
- **Wake:** when the wake sensor turns on, the screen turns on. It stays on while the sensor is on, and
  for at least 90 seconds after each wake. You can change that time; `0` removes it.
- **By hand:** setting **Brightness** above 0 wakes the screen like motion does. Setting it to `0`
  turns the screen off at once, unless the wake sensor is on. The next wake or light reading ends
  that.
- **At the screen:** a light entity's screen that you turn on with a tap or the power button counts
  as a wake. One that you turn off stays off until new motion, a tap or a change of brightness.
- **Sensor offline:** without a valid light reading nothing changes by itself; motion and manual
  control still wake the screen. While the wake sensor is unavailable, the screen is not turned off.

## Status sensor

The sensor shows the last brightness sent, such as `active  64 → 64`, or the last screen action, such as
`active  screen off`. It shows `waiting for sensor` without a valid light reading, and `error` if
sending failed; `last_error` has the reason.

For more detail, set the logger `custom_components.auto_brightness` to `debug`.
