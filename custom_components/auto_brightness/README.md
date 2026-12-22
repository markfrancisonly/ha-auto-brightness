# Auto Brightness

Adjust a kiosk/tablet's screen brightness whenever a light-level sensor changes.
The interpolated brightness is delivered by **one** of three mutually-exclusive
methods, chosen per config entry:

1. **REST endpoint** — GET a URL template (original behaviour).
2. **Mobile-app companion** — send a notify command to the Home Assistant
   companion app (Android or iOS).
3. **Light entity** — drive a `light.*` entity that represents the screen
   (brightness and power in one), e.g. the `light.<device>_screen` a kiosk app
   exposes over the ESPHome native API.

## Common settings

- Map example: `0:0, 128:128, 255:200` (piecewise-linear).
- **Source** is not clamped; **destination** is clamped to 0–255.
- Updates are event-driven (state listener, no polling) and **responsive**:
  every reading is acted on as soon as it arrives — there is no fixed update
  interval. While one send is in flight, newer readings coalesce so a chatty
  sensor never queues unbounded work.
- The **deadband** (default 5%; stored key `min_change_percent`): skip sending
  when the brightness changes by less than this **percent change relative to the
  last value sent** (not a percent of the full scale). It's scale-independent
  (works for any REST range) and more sensitive at low brightness, matching
  perception. This is the only rate control; if a noisy source still updates too
  often, raise the deadband.
- A status sensor shows `active  <input> → <output>` for the **last brightness
  actually delivered** (state and `last_update` move only on a real change, not
  on every input→output remap), plus the active delivery target and any
  delivery error. Attributes are scoped to the active method; request/response
  details appear only in debug logs
  (`logger: custom_components.auto_brightness: debug`).

## Tuning: Brightness number + Remember button

Each controller exposes helper entities on its device for hands-on tuning:

- **Brightness** (number, 0–255): the tuning setpoint — what you last set, or
  the last brightness auto delivered. Setting it delivers that brightness
  immediately (bypassing the map), so you can nudge to the level you want. This
  works even while `waiting for sensor`, giving manual control with no light
  data; when the chosen brightness is above the screen-off cutoff, the screen
  is woken so you can see it. The value is restored across restarts.
- **Apply Brightness** (button): (re)sends the current Brightness value to the
  device immediately, independent of the light sensor.
- **Remember This Level** (button): reads the current light level and the
  Brightness value and writes that `lux:brightness` pair into the map
  (replacing any existing point at the same rounded lux), persisting it. Build
  the curve by setting a comfortable Brightness at several light levels and
  remembering each.

## Delivery methods

Pick **Delivery method** in the config/options flow:

### REST endpoint (GET a URL)
- URL template must include `{brightness}` (e.g. `http://kiosk/brightness/{brightness}`).
- An HTTP status of 400 or higher is a delivery error; the next reading retries.

### Mobile app companion — Android
Calls the device's notify service with the Android companion command. Equivalent to:

```yaml
action: notify.mobile_app_desk_tablet
data:
  message: command_screen_brightness_level
  data:
    command: 20
```

#### Optional screen off at brightness 0

Enable **turn the screen off when the mapped brightness is 0**, then choose a
**binary sensor that wakes the screen when on** (e.g. a motion sensor). This
feature is available with the Android and light-entity delivery methods; there
is no iOS or REST equivalent.

- Screen power is decided by the **mapped brightness**: any value **> 0** = on,
  **0** = off. You choose where the screen turns off by mapping that light
  level to `0` in the brightness map (e.g. `0:0, 80:0, 200:180` → off under
  ~80 lx). At brightness 0 the integration sends `command_screen_off` (a custom
  companion-app command, the symmetric counterpart to the stock
  `command_screen_on`). There is no separate lux cutoff.
- When the wake sensor changes to `on`, it sends `command_screen_on`. If the
  mapped brightness is still `0`, the screen turns off again after the sensor
  goes `off` — but never before the **grace period** (default 90 s,
  configurable; `0` disables the hold) has elapsed since the wake. Each wake
  refreshes the grace deadline; when the wait ends, the current sensor reading
  is re-read and the full procedure decides brightness and power.
- **Apply Brightness / setting the Brightness number** to a positive value
  takes the same path as a motion wake: the screen turns on and is held for the
  grace period, then re-evaluated (lapsing back to the mapped brightness / off).
  Setting it to `0` turns the screen off now, unless motion is holding it on;
  the next wake or light reading ends that.
- **No data, no action.** If the light sensor is unknown, unavailable or
  non-numeric, processing stops (status `waiting for sensor`): no brightness
  and no screen-power command is sent until numeric data returns. Likewise an
  unknown/unavailable wake sensor leaves screen power untouched. This matters
  when the lux source is fed by the tablet itself (e.g. a camera stream that
  dies with the display) — acting on its absence would cycle the panel on/off
  in darkness. Motion (`on` data) and manual wakes are the ways back on.

Screen-off command:

```yaml
action: notify.mobile_app_desk_tablet
data:
  message: command_screen_off
```

Wake command:

```yaml
action: notify.mobile_app_desk_tablet
data:
  message: command_screen_on
```

### Mobile app companion — iOS
Calls the device's notify service with the iOS companion command. Equivalent to:

```yaml
action: notify.mobile_app_desk_tablet
data:
  message: kiosk_set_brightness
  data:
    level: 20
```

For the mobile-app methods, pick the **Companion device** from the dropdown —
it lists the registered mobile-app devices by name (the notify service is
derived and stored internally; you never type or see the `notify.` string).

### Light entity (brightness + power)
Pick the **Screen light entity**. Brightness is delivered as
`light.turn_on` with `brightness: <0-255>`; screen power (when enabled) is
`light.turn_on` / `light.turn_off` on the same entity, with the same wake
sensor, grace period and no-data rules as Android. Equivalent to:

```yaml
action: light.turn_on
target:
  entity_id: light.desk_tablet_screen
data:
  brightness: 20
```

Some details follow from a light's model (a light that is on has brightness
1–255, never 0):

- A mapped brightness of **0** is delivered as the dimmest level (**1**), and
  only while the screen is **on** (held on by motion or the grace period). If
  the screen is off, nothing is sent — the power decision that follows a 0 is
  what turns it off, and it is never switched on just to be dimmed.
- A positive brightness turns the screen on in the same command.
- A motion **wake** turns the light on **without** a brightness, so the device
  restores its own last level, exactly like the Android `command_screen_on`;
  the grace re-check then re-sends the mapped brightness.
- A screen switched by something else (a tap, the power key) is noticed. Turned
  **on**, it is held for the grace period like a motion wake. Turned **off**, it
  stays off until new motion, a tap or a change of brightness.
