from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional

from aiohttp import ClientTimeout
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession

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
    BRIGHTNESS_SCALE,
    TARGET_REST,
    TARGET_ANDROID,
    TARGET_LIGHT,
    SCREEN_POWER_TARGETS,
    LIGHT_MIN_BRIGHTNESS,
    LIGHT_REPORT_TIMEOUT,
    MOBILE_APP_MESSAGE,
    MOBILE_APP_DATA_KEY,
    ANDROID_SCREEN_ON_MESSAGE,
    ANDROID_SCREEN_OFF_MESSAGE,
)
from .helpers import (
    parse_map_string,
    parse_number,
    interpolate_target,
    clamp,
    canonical_notify_target,
    split_service_target,
    upsert_map_point,
    format_map_string,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.NUMBER]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    controller = Controller(hass, entry)
    try:
        await controller.async_start()
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = controller
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await controller.async_stop()
        await controller.async_release_screen()
        raise
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not ok:
        return False

    controller: Controller | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if controller:
        await controller.async_stop()
        await controller.async_release_screen()
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    controller: Controller | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not controller:
        return
    old_name = controller.name
    await controller.async_reload_from_entry()
    if controller.name == old_name:
        return
    # Entities take their names when added. Only they are reloaded: unloading the
    # controller would wake the screen.
    await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hass.config_entries.async_update_entry(entry, title=controller.name)


class Controller:
    """Map a light-level sensor to screen brightness and optional power."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._unsub_state: Optional[Callable[[], None]] = None
        self._unsub_wake_sensor: Optional[Callable[[], None]] = None
        self._unsub_light: Optional[Callable[[], None]] = None
        self._pairs = []
        self._last_sent_brightness: Optional[int] = None
        self._send_task: Optional[asyncio.Task] = None
        # Brightness waiting to be sent, as (target, source, manual). The source
        # (lux) lets the status sensor show the input that drove an output.
        self._pending: list[tuple[int, Optional[float], bool]] = []
        self._outbound_lock = asyncio.Lock()
        self._last_requested_screen_on: Optional[bool] = None
        # A light screen we want on that something else turned off. It stays off
        # until a wake or a new brightness; unchanged readings do not relight it.
        self._turned_off_elsewhere = False
        # Our power commands a light has yet to report: (screen on, sent at).
        self._awaited_reports: list[tuple[bool, float]] = []
        self._active = False
        self._awake_since: Optional[float] = None
        self._unsub_grace: Optional[Callable[[], None]] = None

        self.name: str = ""
        self.url_template: str = ""
        self.target_type: str = DEFAULT_TARGET_TYPE
        self.notify_target: str = ""
        self.light_entity_id: str = ""
        self.screen_off_at_zero: bool = DEFAULT_SCREEN_OFF_AT_ZERO
        self.screen_wake_sensor_entity_id: str = ""
        self.screen_on_grace_seconds: float = DEFAULT_SCREEN_ON_GRACE
        self.deadband_percent: float = DEFAULT_MIN_CHANGE_PERCENT

        # Diagnostics surfaced on the status sensor. Request/response details
        # are debug-log only.
        self.status: str = "initializing"
        # Live values feed the lux/screen-power logic and update on every
        # sensor event. They are NOT what the status sensor shows.
        self.last_source: Optional[float] = None
        self.last_target: Optional[int] = None
        self._target_is_manual = False
        # "Last change" values: the input/output of the brightness actually
        # DELIVERED. The status sensor reflects only these, so it updates on a
        # real change — not on every input->output remap. See _record_sent.
        self.last_sent_source: Optional[float] = None
        self.last_sent_target: Optional[int] = None
        # (No last_update timestamp — HA stamps last_changed/last_updated.)
        # The Brightness number's value: the working setpoint the tuning buttons
        # act on — what you last set, or the last brightness auto delivered.
        # Remember This Level saves it; Apply Brightness (re)sends it.
        self.output_setpoint: Optional[int] = None
        self.last_error: Optional[str] = None
        self.last_screen_command: Optional[str] = None
        # What the last delivered outbound action was: "brightness",
        # "screen on" or "screen off" (for a light also when something else
        # switched it). The status sensor shows the screen actions as their own
        # states instead of re-showing the stale brightness change that preceded
        # them.
        self.last_action: Optional[str] = None
        self._listeners: set[Callable[[], None]] = set()

        self._load_config(entry)

    # ---- status helpers ----
    def register_status_listener(self, cb: Callable[[], None]) -> None:
        self._listeners.add(cb)

    def unregister_status_listener(self, cb: Callable[[], None]) -> None:
        self._listeners.discard(cb)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                _LOGGER.debug("Status listener error", exc_info=True)

    def _set_status(self, status: str, err: Optional[str] = None) -> None:
        changed = (status != self.status) or (err != self.last_error)
        self.status = status
        self.last_error = err
        if changed:
            self._notify()

    def _record_sent(self, source: Optional[float], target: int) -> None:
        """Record a brightness value that was actually DELIVERED.

        The status sensor updates only here — not on every input->output remap
        — so its state moves only when a real brightness change is sent, and it
        shows that last change's input and output."""
        self.last_sent_source = source
        self.last_sent_target = target
        self.last_action = "brightness"
        # The Brightness number tracks the last delivered command.
        self.output_setpoint = target
        self._notify()

    def restore_setpoint(self, value: int) -> None:
        """Seed the Brightness setpoint from the number's restored state (no
        send). Lets Apply Brightness work right after a restart — including in
        the 'waiting for sensor' state — before any delivery has happened."""
        if self.output_setpoint is None:
            self.output_setpoint = int(round(clamp(value, 0, 255)))
            self._notify()

    # ---- config ----
    def _load_config(self, entry: ConfigEntry) -> None:
        data = {**entry.data, **entry.options}
        self.name = data.get(CONF_NAME) or "Auto Brightness"
        self.sensor_entity_id: str = data[CONF_SENSOR_ENTITY]
        map_string: str = data[CONF_MAPPING]
        self.deadband_percent = float(
            data.get(CONF_MIN_CHANGE_PERCENT, DEFAULT_MIN_CHANGE_PERCENT)
        )
        self.url_template = data.get(CONF_URL_TEMPLATE, "")
        self.target_type = data.get(CONF_TARGET_TYPE, DEFAULT_TARGET_TYPE)
        # Stored targets may be bare ('mobile_app_x') from older versions;
        # qualify to the standard 'notify.mobile_app_x' form on load.
        self.notify_target = canonical_notify_target(data.get(CONF_NOTIFY_TARGET, ""))
        self.light_entity_id = data.get(CONF_LIGHT_ENTITY, "") or ""
        self.screen_off_at_zero = bool(
            data.get(CONF_SCREEN_OFF_AT_ZERO, DEFAULT_SCREEN_OFF_AT_ZERO)
        )
        self.screen_wake_sensor_entity_id = data.get(CONF_SCREEN_WAKE_SENSOR, "")
        try:
            self.screen_on_grace_seconds = float(
                data.get(CONF_SCREEN_ON_GRACE, DEFAULT_SCREEN_ON_GRACE)
            )
        except (TypeError, ValueError):
            self.screen_on_grace_seconds = DEFAULT_SCREEN_ON_GRACE
        self._pairs = parse_map_string(map_string)

    @property
    def screen_power_enabled(self) -> bool:
        """Whether the screen-power feature is fully configured (Android
        companion or light-entity target, plus a wake sensor)."""
        return bool(
            self.screen_off_at_zero
            and self.target_type in SCREEN_POWER_TARGETS
            and self.screen_wake_sensor_entity_id
        )

    @property
    def screen_target(self) -> str:
        """The device the screen-power commands go to: the notify service for
        the Android companion, the light entity for the light target."""
        return (
            self.light_entity_id if self.target_type == TARGET_LIGHT
            else self.notify_target
        )

    @property
    def _delivery_target(self) -> tuple[str, str]:
        if self.target_type == TARGET_REST:
            return self.target_type, self.url_template
        return self.target_type, self.screen_target

    # ---- lifecycle ----
    async def async_start(self) -> None:
        self._active = True
        if self._unsub_state is None:
            self._unsub_state = async_track_state_change_event(
                self.hass, [self.sensor_entity_id], self._handle_sensor_event
            )
        if self.screen_power_enabled and self._unsub_wake_sensor is None:
            self._unsub_wake_sensor = async_track_state_change_event(
                self.hass,
                [self.screen_wake_sensor_entity_id],
                self._handle_wake_sensor_event,
            )
        if (
            self.target_type == TARGET_LIGHT
            and self.light_entity_id
            and self._unsub_light is None
        ):
            self._unsub_light = async_track_state_change_event(
                self.hass, [self.light_entity_id], self._handle_light_event
            )

        st = self.hass.states.get(self.sensor_entity_id)
        await self._apply_from_state(st.state if st else None)

    async def async_stop(self) -> None:
        self._active = False
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        if self._unsub_wake_sensor:
            self._unsub_wake_sensor()
            self._unsub_wake_sensor = None
        if self._unsub_light:
            self._unsub_light()
            self._unsub_light = None
        self._cancel_grace_recheck()
        if self._send_task:
            task = self._send_task
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self._send_task = None
        # Wake-sensor callbacks are not represented by the brightness worker.
        # Drain the shared lock so no in-flight or already-queued callback can
        # issue a screen command after stop returns.
        async with self._outbound_lock:
            pass
        # Abandon any queued value; on reload the current sensor state is
        # re-applied fresh, so a stale pending value must not survive.
        self._pending = []
        self._set_status("stopped")

    async def async_release_screen(self) -> None:
        """Wake a screen this controller turned off before it is unloaded."""
        if self.screen_power_enabled:
            await self._async_set_screen_power(screen_on=True, force=True)

    async def async_reload_from_entry(self) -> None:
        new_data = {**self.entry.data, **self.entry.options}
        new_target_type = new_data.get(CONF_TARGET_TYPE, DEFAULT_TARGET_TYPE)
        if new_target_type == TARGET_LIGHT:
            new_screen_target = new_data.get(CONF_LIGHT_ENTITY, "") or ""
        else:
            new_screen_target = canonical_notify_target(
                new_data.get(CONF_NOTIFY_TARGET, "")
            )
        new_screen_power_enabled = bool(
            new_data.get(CONF_SCREEN_OFF_AT_ZERO, DEFAULT_SCREEN_OFF_AT_ZERO)
            and new_target_type in SCREEN_POWER_TARGETS
            and new_data.get(CONF_SCREEN_WAKE_SENSOR)
        )
        same_screen_target = bool(
            self.screen_power_enabled
            and new_screen_power_enabled
            and new_target_type == self.target_type
            and new_screen_target == self.screen_target
        )

        # If options disable the feature or move it to another device, release
        # the old device before its listener and notify target are discarded.
        release_old_screen = bool(self.screen_power_enabled and not same_screen_target)
        await self.async_stop()
        if release_old_screen:
            await self._async_set_screen_power(screen_on=True, force=True)
        preserved_screen_state = (
            self._last_requested_screen_on if same_screen_target else None
        )
        old_target = self._delivery_target
        self._load_config(self.entry)
        self._last_requested_screen_on = preserved_screen_state
        if not same_screen_target:
            self._turned_off_elsewhere = False
            self._awaited_reports = []
            self._awake_since = None
            self.last_screen_command = None
            # A screen state from the old device is meaningless for the new one
            if self.last_action != "brightness":
                self.last_action = (
                    "brightness" if self.last_sent_target is not None else None
                )
        if self._delivery_target != old_target:
            # Send the new target the current brightness even if it is unchanged.
            self._last_sent_brightness = None
        await self.async_start()

    # ---- sensor events ----
    async def _handle_sensor_event(self, event) -> None:
        if not self._active:
            return
        event_entity_id = event.data.get("entity_id")
        if event_entity_id and event_entity_id != self.sensor_entity_id:
            return
        ns = event.data.get("new_state")
        if event_entity_id and self.hass.states.get(self.sensor_entity_id) is not ns:
            return
        await self._apply_from_state(ns.state if ns else None)

    async def _handle_wake_sensor_event(self, event) -> None:
        """Reconcile screen power when the configured wake sensor changes."""
        if not self._active or not self.screen_power_enabled:
            return
        event_entity_id = event.data.get("entity_id")
        if event_entity_id and event_entity_id != self.screen_wake_sensor_entity_id:
            return
        wake_state = self.hass.states.get(self.screen_wake_sensor_entity_id)
        if event_entity_id and wake_state is not event.data.get("new_state"):
            return
        old_state = event.data.get("old_state")
        if old_state and wake_state and old_state.state == wake_state.state:
            return  # only an attribute changed
        self._notify()

        if wake_state and wake_state.state == STATE_OFF:
            # Motion cleared: the screen may now go off, but only if the mapped
            # brightness is 0 (the reconcile leaves it on for any positive
            # brightness).
            if self.last_target == 0:
                await self._async_reconcile_screen_power(self.last_target)
        elif wake_state and wake_state.state == STATE_ON:
            # ON wakes the screen. Always queue behind the lock and dedupe
            # there so a transition cannot be lost while the opposite screen
            # command is in flight. Start the hold first so an OFF already
            # queued behind the lock observes it and defers.
            self._retire_manual_level()
            self._hold_screen_on()
            await self._async_set_screen_power(
                screen_on=True, require_active=True
            )
        # Unknown/unavailable wake sensor: no data, no action.

    async def _handle_light_event(self, event) -> None:
        """A target light back from unavailable (device restart or reconnect)
        has its own screen state and brightness, not the last ones sent, so the
        dedup memory is dropped and the current light level applied again.

        A screen turned on by anything else (a tap, the power key, a remote
        viewer) is a wake like motion: held on for the grace period, then the
        light level decides. One turned off by anything else is remembered, so
        that the next wake is not taken for a repeat."""
        if not self._active:
            return
        old = event.data.get("old_state")
        new = event.data.get("new_state")
        if new is None or new.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return
        if old is None or old.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            if self._turned_off_elsewhere and new.state == STATE_OFF:
                return  # still off, as someone left it
            async with self._outbound_lock:
                self._last_requested_screen_on = None
                self._turned_off_elsewhere = False
                self._awaited_reports = []
                self._last_sent_brightness = None
            await self._follow_lux_procedure()
            return
        if not self.screen_power_enabled or new.state == old.state:
            return
        is_on = new.state == STATE_ON
        # Our own commands hold the lock until they have recorded themselves.
        async with self._outbound_lock:
            if self._take_awaited_report(is_on):
                return
            expected_on = (
                False if self._turned_off_elsewhere else self._last_requested_screen_on
            )
            if is_on == expected_on:
                return
            self._last_requested_screen_on = True
            self._turned_off_elsewhere = not is_on
            self.last_action = "screen on" if is_on else "screen off"
            if is_on:
                self._retire_manual_level()
                self._hold_screen_on()
            else:
                self._end_hold()
        self._notify()

    def _retire_manual_level(self) -> None:
        """A wake ends a level set by hand. Without light-sensor data that leaves
        no level at all, so an old "off now" cannot turn the screen off again."""
        self._target_is_manual = False
        if self.last_source is None:
            self.last_target = None

    def _take_awaited_report(self, is_on: bool) -> bool:
        """Whether a light's new state is the report of one of our commands.
        Reports come in order; one is missing if the light was already so."""
        since = time.monotonic() - LIGHT_REPORT_TIMEOUT
        awaited = [report for report in self._awaited_reports if report[1] > since]
        states = [screen_on for screen_on, _ in awaited]
        if is_on not in states:
            self._awaited_reports = []
            return False
        self._awaited_reports = awaited[states.index(is_on) + 1 :]
        return True

    async def _apply_from_state(self, raw: Optional[str]) -> None:
        try:
            src = parse_number(raw)  # source is not clamped
        except (TypeError, ValueError):
            # Non-numeric / unavailable light sensor: STOP. No brightness and
            # no screen-power command is ever sent without supporting data —
            # a camera-fed lux source dies with the screen, and acting on its
            # absence oscillated the panel on/off in darkness. Motion (wake
            # sensor), a manual wake, or the sensor returning resumes control.
            # The sensor state itself conveys this condition; last_error stays
            # reserved for actual REST/notify delivery failures.
            # A level set by hand needs no data and stays.
            self.last_source = None
            if not self._target_is_manual:
                self.last_target = None
            self._pending = [item for item in self._pending if item[2]]
            self._set_status("waiting for sensor")
            return

        target = interpolate_target(src, self._pairs)
        # Lower-bound only. The map is in the target's native units; the mobile
        # app's 0-255 protocol cap is applied at send, so REST can use any range.
        target_i = int(round(max(0.0, target)))

        # Live values only — no notify, no timestamp. The sensor is refreshed
        # from _record_sent when a brightness change is actually delivered.
        self.last_source = src
        self.last_target = target_i
        self._target_is_manual = False
        if self.last_error is None:
            self._set_status("active")
        self._queue_send_brightness(src, target_i)

    # ---- button actions ----
    async def async_set_output(self, value: int) -> None:
        """Deliver an explicit brightness now, bypassing the map and deadband.

        Backs the 'Brightness' number entity and the Apply Brightness button:
        set it to preview/hold a brightness while tuning. The value becomes the
        setpoint that Remember This Level saves."""
        if not self._active:
            return
        value = int(round(clamp(value, 0, 255)))
        # Optimistic: reflect the set value on the number immediately.
        self.output_setpoint = value
        # Make this the current target so the post-send screen reconcile isn't
        # rejected as "superseded" (it compares the value against last_target,
        # which otherwise still holds the last lux-mapped brightness).
        self.last_target = value
        self._target_is_manual = True
        self._notify()
        if self.screen_power_enabled and value > 0:
            # A manual Apply of a positive brightness takes the SAME path as a
            # motion wake: turn the screen on, hold it for the grace period, then
            # re-evaluate (lapsing back to the lux-mapped brightness / off, like
            # a motion wake does).
            self._hold_screen_on()
            if self.target_type != TARGET_LIGHT:
                # A light is turned on by the level itself.
                await self._async_set_screen_power(
                    screen_on=True, require_active=True, force=True
                )
        self._queue_send_brightness(self.last_source, value, manual=True)

    async def async_apply_output(self) -> None:
        """Send the Output brightness to the device now — manual apply.

        Backs the 'Apply Output' button. Independent of the light sensor, so it
        adjusts brightness immediately even while waiting for sensor. Does
        nothing only if no Output value exists yet (set the Output number first,
        which itself sends)."""
        if not self._active or self.output_setpoint is None:
            return
        await self.async_set_output(self.output_setpoint)

    async def async_capture_map_point(self) -> bool:
        """Capture (current lux -> Brightness value) into the map.

        Backs the 'Remember This Level' tuning button: read the light sensor and
        the Brightness setpoint (what you last set / the last command), upsert
        that point into the mapping keyed by rounded lux, and persist it to the
        config entry (which reloads the controller). Returns True if a point
        was written."""
        lux_state = self.hass.states.get(self.sensor_entity_id)
        if lux_state is None or lux_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return False
        try:
            lux = parse_number(lux_state.state)
        except (TypeError, ValueError):
            return False
        brightness = self.output_setpoint
        if brightness is None:
            _LOGGER.warning(
                "AutoBrightness(%s): nothing to capture — set the Brightness "
                "number first",
                self.name,
            )
            return False

        new_pairs = upsert_map_point(self._pairs, lux, brightness)
        new_map = format_map_string(new_pairs)
        _LOGGER.info(
            "AutoBrightness(%s): captured %s lux -> %s; map is now %r",
            self.name, round(lux), int(round(clamp(brightness, 0, 255))), new_map,
        )
        # Persist via options so it wins over entry.data and survives restarts;
        # the update listener reloads the controller with the new map.
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_MAPPING: new_map}
        )
        return True

    # ---- outbound ----
    def _queue_send_brightness(
        self, source: Optional[float], target: int, *, manual: bool = False
    ) -> None:
        if not self._active:
            return
        # The latest value replaces what is waiting, except that a reading does
        # not replace a level set by hand. The worker consumes this in a loop so
        # an update arriving during a service call cannot be lost.
        self._pending = [item for item in self._pending if item[2] and not manual]
        self._pending.append((target, source, manual))
        if self._send_task and not self._send_task.done():
            return

        self._send_task = asyncio.create_task(
            self._async_send_pending_brightness()
        )

    def _should_send_brightness(self, target: int) -> bool:
        """Deadband: require at least ``deadband_percent`` CHANGE relative to
        the last value actually sent — a real percent change, not a percent of
        the full scale. Scale-independent (works for any REST range) and matches
        perception, which is more sensitive to changes at low brightness."""
        last = self._last_sent_brightness
        if last is None:
            return True

        delta = abs(target - last)
        if delta == 0:
            return False
        if last == 0:
            # Any move off 0 is a real change (e.g. screen off -> on).
            return True
        return (delta / last) * 100.0 >= self.deadband_percent

    async def _async_send_pending_brightness(self) -> None:
        """Deliver the latest reading, then loop to pick up anything that
        arrived during delivery.

        Responsive by design: every reading is acted on as soon as it arrives
        (subject to the deadband) — there is no fixed update clock. The only
        pacing is natural: while one send is in flight, newer readings coalesce
        in ``_pending`` and the next loop iteration delivers just the latest, so
        a chatty sensor can never queue unbounded work."""
        try:
            while self._pending:
                value, source, manual = self._pending.pop(0)
                # Screen power is reconciled only after brightness delivery.
                # Power failures remain independently retryable on a repeated
                # (brightness-deduped) source or wake-sensor event.
                if manual or self._should_send_brightness(value):
                    sent = await self._send_brightness(value, manual=manual)
                    if sent is False:
                        continue
                    if sent:
                        # Surface the delivered change on the status sensor.
                        self._record_sent(source, value)
                if self.screen_power_enabled:
                    await self._async_reconcile_screen_power(value)
        finally:
            self._send_task = None

    async def _send_brightness(
        self, brightness: int, *, manual: bool = False
    ) -> Optional[bool]:
        """Dispatch to the configured target (mutually exclusive). Returns True
        only if the value was actually delivered, None if there was nothing to
        send."""
        async with self._outbound_lock:
            if not self._active:
                return False
            if not manual and brightness != self.last_target:
                return None  # superseded, or the sensor lost, while waiting
            if manual and brightness == 0:
                # An explicit "off now" ends any hold, also one started by the
                # command it waited for, so the reconcile after it powers the
                # screen off (unless motion is holding it on).
                self._end_hold()
            # Unknown until delivered: a failed, skipped or cancelled level does
            # not stop the next one from being sent.
            self._last_sent_brightness = None
            if self.target_type == TARGET_REST:
                delivered = await self._send_rest(brightness)
            elif self.target_type == TARGET_LIGHT:
                delivered = await self._send_light(brightness)
            else:
                delivered = await self._send_mobile_app(brightness)

            # Record the physical brightness command before releasing the lock.
            # A queued wake callback must see this new value when deciding
            # whether it is safe to issue screen-off.
            if delivered:
                self._last_sent_brightness = int(brightness)
                if self.target_type != TARGET_LIGHT:
                    pass  # a brightness command leaves the screen's power as it is
                elif brightness > 0 and (
                    self._last_requested_screen_on is not True
                    or self._turned_off_elsewhere
                ):
                    # light.turn_on with a level also turned the screen on.
                    self._record_screen_power(True)
                    self.last_screen_command = "light.turn_on"
                elif self._last_requested_screen_on is None:
                    self._last_requested_screen_on = True  # on already, and dimmed
            return delivered

    async def _async_reconcile_screen_power(self, brightness: int) -> bool:
        """Serialize a wake-sensor-driven power change with brightness sends."""
        async with self._outbound_lock:
            if not self._active:
                return False
            return await self._reconcile_screen_power_locked(brightness)

    async def _reconcile_screen_power_locked(self, brightness: int) -> bool:
        """Apply the desired Android screen state. Caller holds the lock."""
        if not self.screen_power_enabled:
            return True

        # A newer light-level event supersedes the value that was just sent; its
        # pending worker iteration will reconcile the latest state. Losing the
        # light sensor supersedes it too: no data, no action.
        if brightness != self.last_target:
            return True

        # Screen power follows the delivered BRIGHTNESS: any positive brightness
        # means the screen is on; brightness 0 means off (the map decides where
        # that happens). While brightness is 0, a motion wake still holds the
        # screen on.
        if brightness > 0:
            screen_on = True
        else:
            wake_state = self.hass.states.get(self.screen_wake_sensor_entity_id)
            if not wake_state or wake_state.state not in (STATE_ON, STATE_OFF):
                # Unknown/unavailable wake sensor: no data, no action. Screen
                # power is left exactly as it is until real data arrives.
                return True
            screen_on = wake_state.state == STATE_ON

        if screen_on == self._last_requested_screen_on:
            return True

        # A recent wake (motion, or a manual Apply) holds the screen on for the
        # configured grace period. Defer the OFF and re-evaluate once it elapses.
        if not screen_on:
            remaining = self._grace_remaining()
            if remaining > 0:
                self._schedule_grace_recheck(remaining)
                return True
        return await self._set_screen_power_locked(screen_on=screen_on)

    # ---- screen-on grace period ----
    def _grace_remaining(self) -> float:
        if self._awake_since is None:
            return 0.0
        until = self._awake_since + self.screen_on_grace_seconds
        return max(0.0, until - time.monotonic())

    def _hold_screen_on(self) -> None:
        """Start or refresh the hold that gates screen OFF, and re-evaluate from
        live data when it ends, even if no lux event fires meanwhile (a camera
        stream may only recover once the screen is back on).

        Started by every delivered screen ON (any path) and additionally ahead
        of a queued wake/Apply ON so an OFF already waiting on the outbound
        lock observes it and defers. Without a grace period nothing is held and
        the re-evaluation follows at once: a light wakes at its own old level."""
        self._awake_since = time.monotonic()
        self._schedule_grace_recheck(self._grace_remaining())

    def _end_hold(self) -> None:
        self._awake_since = None
        self._cancel_grace_recheck()

    def _cancel_grace_recheck(self) -> None:
        if self._unsub_grace:
            self._unsub_grace()
            self._unsub_grace = None

    def _schedule_grace_recheck(self, delay: float) -> None:
        self._cancel_grace_recheck()
        if not self._active:
            return
        self._unsub_grace = async_call_later(
            self.hass, delay + 0.5, self._handle_grace_expired
        )

    async def _handle_grace_expired(self, _now) -> None:
        """After the wait, follow the lux procedure with CURRENT data."""
        self._unsub_grace = None
        if not self._active or not self.screen_power_enabled:
            return
        await self._follow_lux_procedure()

    async def _follow_lux_procedure(self) -> None:
        """Re-run the full procedure from the light sensor's current state:
        recompute the target, deliver brightness if it changed, then decide
        screen power. Without a numeric reading: no data, no action."""
        st = self.hass.states.get(self.sensor_entity_id)
        if st and st.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            await self._apply_from_state(st.state)

    async def _async_set_screen_power(
        self,
        screen_on: bool,
        *,
        require_active: bool = False,
        force: bool = False,
    ) -> bool:
        """Set screen power outside an existing outbound critical section."""
        async with self._outbound_lock:
            if require_active and not self._active:
                return False
            if (
                not force
                and screen_on == self._last_requested_screen_on
                and not self._turned_off_elsewhere
            ):
                return True
            return await self._set_screen_power_locked(screen_on)

    async def _set_screen_power_locked(self, screen_on: bool) -> bool:
        """Send one screen power command. Caller holds the outbound lock.

        Android companion: command_screen_on / command_screen_off notify
        messages. Light entity: light.turn_on / light.turn_off. A light is
        woken WITHOUT a brightness so the device restores its own level, the
        same way the Android command does; the grace re-check then re-sends
        the mapped brightness."""
        if self.target_type == TARGET_LIGHT:
            service = "turn_on" if screen_on else "turn_off"
            if not await self._call_light(service, {}):
                return False
            message = f"light.{service}"
        else:
            message = (
                ANDROID_SCREEN_ON_MESSAGE if screen_on else ANDROID_SCREEN_OFF_MESSAGE
            )
            if not await self._send_notify_payload({"message": message}):
                return False

        self._record_screen_power(screen_on)
        self.last_screen_command = message
        self.last_action = "screen on" if screen_on else "screen off"
        self._notify()
        return True

    def _record_screen_power(self, screen_on: bool) -> None:
        """Remember a delivered power command. Caller holds the outbound lock."""
        self._last_requested_screen_on = screen_on
        self._turned_off_elsewhere = False
        if self.target_type == TARGET_LIGHT:
            self._awaited_reports.append((screen_on, time.monotonic()))
        if screen_on:
            # Every delivered screen ON starts the hold, no matter which path
            # requested it: a screen OFF cannot be sent until the grace period
            # elapses. Brightness deliveries (including 0) still flow
            # immediately — only the OFF command itself is gated.
            self._hold_screen_on()

    def _clear_delivery_error(self) -> None:
        """Clear a previous outbound error after a successful delivery."""
        if self.status == "error":
            self._set_status(
                "active" if self.last_source is not None else "waiting for sensor"
            )
        elif self.last_error is not None:
            self.last_error = None
            self._notify()

    async def _send_rest(self, brightness: int) -> bool:
        url = self.url_template.replace("{brightness}", str(int(brightness)))
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(url, timeout=ClientTimeout(total=8)) as resp:
                resp.raise_for_status()
                txt = await resp.text()
            self._clear_delivery_error()
            _LOGGER.debug(
                "AutoBrightness HTTP %s -> %s response=%r", resp.status, url, txt[:200]
            )
            self._notify()
            return True
        except Exception as e:
            msg = str(e) or type(e).__name__  # a timeout has no text
            repeat = self.status == "error" and self.last_error == msg
            self._set_status("error", msg)
            (_LOGGER.debug if repeat else _LOGGER.error)(
                "AutoBrightness HTTP error%s: %s url=%s",
                " (repeat)" if repeat else "", msg, url,
            )
            return False

    async def _send_light(self, brightness: int) -> Optional[bool]:
        """Deliver brightness to a light entity: light.turn_on with the level.

        A light cannot carry brightness 0 while on, so a mapped 0 becomes the
        dimmest level — but only if the screen is currently on. If it is off
        (or unknown), nothing is sent and None returned: turning it on just to
        dim it would flash the screen, and the power reconcile that follows a 0
        is what decides on/off."""
        level = int(clamp(brightness, 0, BRIGHTNESS_SCALE))
        if level < LIGHT_MIN_BRIGHTNESS:
            if self.screen_power_enabled:
                st = self.hass.states.get(self.light_entity_id)
                if (
                    st is None
                    or st.state != STATE_ON
                    or self._last_requested_screen_on is False  # not yet reported
                ):
                    return None
            level = LIGHT_MIN_BRIGHTNESS
        return await self._call_light("turn_on", {"brightness": level})

    async def _call_light(self, service: str, data: dict[str, Any]) -> bool:
        """Call light.<service> on the configured entity; shared diagnostics."""
        if not self.light_entity_id:
            self._set_status("error", "no_light_entity")
            _LOGGER.error("AutoBrightness: light target has no light entity configured")
            return False
        service_data = {"entity_id": self.light_entity_id, **data}
        try:
            await self.hass.services.async_call(
                "light", service, service_data, blocking=True
            )
            self._clear_delivery_error()
            _LOGGER.debug("AutoBrightness light.%s -> %s", service, service_data)
            self._notify()
            return True
        except Exception as e:
            msg = str(e)
            repeat = self.status == "error" and self.last_error == msg
            self._set_status("error", msg)
            (_LOGGER.debug if repeat else _LOGGER.error)(
                "AutoBrightness light error%s: %s entity=%s",
                " (repeat)" if repeat else "", e, self.light_entity_id,
            )
            return False

    async def _send_mobile_app(self, brightness: int) -> bool:
        """Send the brightness to a companion app via its notify service.

        Android: notify.<target> message='command_screen_brightness_level' data={'command': v}
        iOS:     notify.<target> message='kiosk_set_brightness'            data={'level':   v}
        """
        message = MOBILE_APP_MESSAGE[self.target_type]
        data_key = MOBILE_APP_DATA_KEY[self.target_type]
        # The companion command range is 0-255 — enforce it here, at the send.
        level = int(clamp(brightness, 0, BRIGHTNESS_SCALE))
        service_data = {"message": message, "data": {data_key: level}}

        return await self._send_notify_payload(service_data)

    async def _send_notify_payload(self, service_data: dict[str, Any]) -> bool:
        """Send a companion-app payload and update shared diagnostics."""
        if not self.notify_target:
            self._set_status("error", "no_notify_target")
            _LOGGER.error(
                "AutoBrightness: mobile-app target has no notify service configured"
            )
            return False

        # Everything this integration sends is a companion-app COMMAND (screen
        # power, brightness). When a target falls back to FCM (i.e. NOT local
        # push), ttl 0 asks for immediate delivery / no doze queueing so a stale
        # command isn't applied late. priority:high is deliberately NOT set:
        # these are SILENT commands, and Google throttles an app's high-priority
        # quota for high-priority FCM that shows no user notification — and per
        # the companion docs ttl/priority only matter without local push anyway.
        service_data = {
            **service_data,
            "data": {"ttl": 0, **service_data.get("data", {})},
        }

        domain, service = split_service_target(self.notify_target)
        try:
            await self.hass.services.async_call(
                domain, service, service_data, blocking=True
            )
            self._clear_delivery_error()
            _LOGGER.debug(
                "AutoBrightness notify -> %s %s", self.notify_target, service_data
            )
            self._notify()
            return True
        except Exception as e:
            msg = str(e)
            # Local push flaps for minutes (a dead/half-open panel socket after a
            # restart), and every lux reading retries — so log the failure ONCE
            # per episode and drop the repeats to DEBUG. The status sensor already
            # shows 'error' the whole time; a fresh ERROR logs on recovery->refail
            # or a changed message.
            repeat = self.status == "error" and self.last_error == msg
            self._set_status("error", msg)
            (_LOGGER.debug if repeat else _LOGGER.error)(
                "AutoBrightness notify error%s: %s target=%s",
                " (repeat)" if repeat else "", e, self.notify_target,
            )
            return False
