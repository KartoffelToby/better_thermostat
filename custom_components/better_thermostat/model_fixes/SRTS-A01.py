"""Quirks for the Aqara SRTS-A01 (Smart radiator thermostat E1) Zigbee TRV.

The SRTS-A01 regulates on an external temperature once its ``sensor``
selector is on ``external``, and reads that temperature from the
``external_temperature_input`` number (0 to 55 °C) nobody else keeps
current. The room temperature is mirrored into that input, with the
selector pointed at it first.

Unlike the Sonoff TRVZB, the SRTS-A01 does not fall back to its own sensor
when the input goes quiet: it keeps regulating on the last value written,
and reports that value as its ``local_temperature``. Once the room sensor
has lost its reading, Better Thermostat steps down its control-mode ladder
to ``SENSOR_FALLBACK`` and controls on the TRV temperature, which on this
device would be its own stale input read back.

So the quirk keeps the selector in line with the thermostat's control mode:

* ``OPTIMAL``, controlling on the room sensor: ``external``;
* any rung below it: ``internal``. Under ``SENSOR_FALLBACK`` the device then
  reports its real reading for the core to control on; under ``HOLD`` the
  input it would read has gone stale as well.

A room sensor on the TRV's own device is the exception. On ``external`` the
device reports the input as its temperature, so that sensor would read back
the value written from it and stop following the room. The input of such a
TRV is not written, and a selector Better Thermostat manages stays on
``internal`` on every rung.

The selector is brought in line before every write of the input, whenever
the thermostat entity changes state, which it does when the ladder commits
a new rung, and whenever the selector itself changes, so an option set by
hand or by another automation is put back. A selector already in line is
left alone. When the selector goes back to ``external`` outside a write, the
room temperature is written into the input with it. A TRV whose
``keep_sensor_selection`` option is on keeps the option the user picked; its
input is written all the same, unless the room sensor is on the TRV's own
device.

Everything else stays as the default quirks have it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
import logging
import time

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.entity import async_track_thermostat_state
from custom_components.better_thermostat.model_fixes.default import (
    initial_tweak as default_initial_tweak,
)
from custom_components.better_thermostat.model_fixes.types import (
    ExternalTemperatureQuirk,
    InitialTweakQuirk,
    ModelFixHost,
    ModelQuirks,
    OffsetResetNotSentError,
)
from custom_components.better_thermostat.utils.helpers import (
    device_released,
    external_temperature_input_celsius,
    external_temperature_input_value,
    find_keyed_device_entity,
    keeps_sensor_selection,
)
from custom_components.better_thermostat.utils.write_log import log_quirk_write

_LOGGER = logging.getLogger(__name__)


def fix_local_calibration(
    self: ModelFixHost, entity_id: str, calibration_offset: float
) -> float:
    """Return unchanged local calibration for SRTS-A01 by default."""
    return calibration_offset


def fix_target_temperature_calibration(
    self: ModelFixHost, entity_id: str, temperature: float
) -> float:
    """Return unchanged setpoint temperature for SRTS-A01 by default."""
    return temperature


async def override_set_hvac_mode(
    self: ModelFixHost, entity_id: str, hvac_mode: str
) -> bool:
    """No special HVAC mode handling for SRTS-A01; the generic adapter performs the write.

    Parameters
    ----------
    self : ModelFixHost
            Better Thermostat host providing device state and HA access
    entity_id : str
            entity_id of the TRV
    hvac_mode : str
            the HVAC mode to set

    Returns
    -------
    bool
            False, always: the generic adapter fallback performs the
            service call, including its retry handling
    """
    return False


async def override_set_temperature(
    self: ModelFixHost, entity_id: str, temperature: float
) -> bool:
    """No special setpoint handling for SRTS-A01; the generic adapter performs the write.

    Parameters
    ----------
    self : ModelFixHost
            Better Thermostat host providing device state and HA access
    entity_id : str
            entity_id of the TRV
    temperature : float
            the target temperature to set

    Returns
    -------
    bool
            False, always: the generic adapter fallback performs the
            service call, including step rounding and system-unit
            conversion
    """
    return False


# Translation keys Zigbee2MQTT uses for the input the room temperature is
# mirrored into.
_TK_EXTERNAL_TEMP = frozenset({"external_temperature_input", "external_temperature"})

# Translation keys Zigbee2MQTT uses for the selector that decides which sensor
# the SRTS-A01 regulates on.
_TK_SENSOR_SELECT = frozenset({"sensor_select", "sensor"})

# Zigbee2MQTT exposes the SRTS-A01 ``sensor`` enum with exactly these two
# values.
_EXTERNAL_SENSOR_OPTION = "external"
_INTERNAL_SENSOR_OPTION = "internal"

# Range of the external temperature input, in degrees Celsius, for an input
# that publishes no bounds of its own.
_EXTERNAL_TEMPERATURE_MIN_C = 0.0
_EXTERNAL_TEMPERATURE_MAX_C = 55.0

# The listener per TRV, keyed by the TRV's climate entity id: the thermostat
# it was registered for, and how to unsubscribe it. A reloaded thermostat is
# a new host and registers anew.
_SELECTOR_WATCHES: dict[str, tuple[ModelFixHost, Callable[[], None]]] = {}

# TRVs whose selector is being brought in line. A switch changes the selector,
# which is itself a change the watch answers, and states can arrive in a row;
# a change arriving meanwhile marks the TRV in ``_KEEP_AGAIN`` instead of
# starting a second run, and the run checks once more before it ends.
_KEEPING: set[str] = set()
_KEEP_AGAIN: set[str] = set()

# One check at a time per TRV. A write by Better Thermostat and the state
# change of its entity arrive together when the ladder commits a rung, and two
# checks side by side would both find the old option and both switch.
_SELECTOR_LOCKS: dict[str, asyncio.Lock] = {}

# The option last sent to each TRV's selector, and when. The device confirms a
# switch seconds later, and until it does the selector still reports the old
# option; a check in between waits for the confirmation instead of sending the
# switch again. One that has not arrived after ``_SWITCH_CONFIRM_S`` counts as
# lost, and the next check sends the switch again; one check runs when that
# window ends, so a quiet room does not leave the lost switch unsent.
_PENDING_SWITCHES: dict[str, tuple[str, float]] = {}
_SWITCH_CONFIRM_S = 30.0


def _sensor_selector(self: ModelFixHost, entity_id: str) -> str | None:
    """Return the ``sensor`` selector on the TRV's device, or ``None``."""
    entity_registry = er.async_get(self.hass)
    reg_entity = entity_registry.async_get(entity_id)
    if reg_entity is None:
        return None
    return find_keyed_device_entity(
        entity_registry, reg_entity.device_id, "select", _TK_SENSOR_SELECT, "sensor"
    )


async def _select_sensor(
    self: ModelFixHost, entity_id: str, selector: str, option: str
) -> bool:
    """Put ``selector`` on ``option`` unless it is already there.

    Parameters
    ----------
    self : ModelFixHost
        The Better Thermostat instance, supplying ``hass`` and the context
        the service call is made under.
    entity_id : str
        The TRV whose device carries the selector, for log lines.
    selector : str
        The ``select`` entity to set.
    option : str
        The option to put it on.

    Returns
    -------
    bool
        True when the selector is on ``option``, whether this call put it
        there or found it there.
    """
    state = self.hass.states.get(selector)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        # A selector that is not reporting names no option, and the device
        # behind it is in no state to take one either.
        return False
    if state.state == option:
        return True
    options = state.attributes.get("options")
    if not isinstance(options, (list, tuple)) or option not in options:
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 selector %s offers no '%s' option (%s)",
            self.device_name,
            selector,
            option,
            options,
        )
        return False
    await self.hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": selector, "option": option},
        blocking=True,
        context=self.context,
    )
    _LOGGER.debug(
        "better_thermostat %s: set SRTS-A01 %s from '%s' to '%s' (for %s)",
        self.device_name,
        selector,
        state.state,
        option,
        entity_id,
    )
    return True


def _room_sensor_on_trv(self: ModelFixHost, entity_id: str) -> bool:
    """Return whether the room sensor is an entity of the TRV's own device."""
    entity_registry = er.async_get(self.hass)
    trv = entity_registry.async_get(entity_id)
    room_sensor = entity_registry.async_get(self.sensor_entity_id)
    return (
        trv is not None
        and room_sensor is not None
        and room_sensor.device_id is not None
        and room_sensor.device_id == trv.device_id
    )


def _wanted_option(self: ModelFixHost, entity_id: str) -> str:
    """Return the selector option the TRV's room sensor and control mode call for.

    ``external`` while Better Thermostat controls on a room sensor of another
    device, ``internal`` on every rung below. ``HOLD`` is no exception: it
    follows ``SENSOR_FALLBACK`` once the TRV temperature is gone too, and the
    input the device would read has gone stale with the room sensor. A room
    sensor on the TRV's own device calls for ``internal`` on every rung.
    """
    if _room_sensor_on_trv(self, entity_id):
        return _INTERNAL_SENSOR_OPTION
    if self.kernel_state.control_mode.mode == ControlMode.OPTIMAL:
        return _EXTERNAL_SENSOR_OPTION
    return _INTERNAL_SENSOR_OPTION


async def _keep_selector(self: ModelFixHost, entity_id: str) -> str | None:
    """Bring the TRV's sensor selector in line with the control mode.

    Parameters
    ----------
    self : ModelFixHost
        The Better Thermostat instance, supplying ``hass`` and the context
        the service call is made under.
    entity_id : str
        The TRV whose device carries the selector.

    Returns
    -------
    str | None
        The option the device confirmed in this check, a switch sent earlier
        now reported by the selector. ``None`` when a switch was only sent,
        awaits the device's confirmation, the selector was in line without
        one, the device has no selector or the selector is not reporting.
    """
    lock = _SELECTOR_LOCKS.setdefault(entity_id, asyncio.Lock())
    async with lock:
        return await _keep_selector_now(self, entity_id)


async def _keep_selector_now(self: ModelFixHost, entity_id: str) -> str | None:
    """Run one check of ``_keep_selector`` under the TRV's lock."""
    if device_released(self, entity_id):
        # The device is the user's: an option set by hand stays, and nothing
        # is written to it.
        return None
    if keeps_sensor_selection(self, entity_id):
        # The user keeps the selection: the option set by hand stays, while
        # the input is still written.
        return None
    selector = _sensor_selector(self, entity_id)
    if selector is None:
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 %s has no sensor selector to keep",
            self.device_name,
            entity_id,
        )
        return None
    mode = self.kernel_state.control_mode.mode
    wanted = _wanted_option(self, entity_id)
    state = self.hass.states.get(selector)
    current = state.state if state is not None else None
    pending = _PENDING_SWITCHES.get(entity_id)
    now = time.monotonic()
    if current == wanted:
        _PENDING_SWITCHES.pop(entity_id, None)
        outcome = (
            "switch confirmed by the device"
            if pending is not None and pending[0] == wanted
            else "left as it is"
        )
    elif (
        pending is not None
        and pending[0] == wanted
        and now - pending[1] < _SWITCH_CONFIRM_S
    ):
        outcome = (
            f"switch sent {now - pending[1]:.0f} s ago, waiting for the device "
            "to confirm it"
        )
    else:
        outcome = "switching"
    _LOGGER.debug(
        "better_thermostat %s: SRTS-A01 %s check: control mode '%s', "
        "selector %s is '%s', wants '%s': %s",
        self.device_name,
        entity_id,
        mode,
        selector,
        current,
        wanted,
        outcome,
    )
    if outcome == "switch confirmed by the device":
        return wanted
    if outcome != "switching":
        return None
    if not await _select_sensor(self, entity_id, selector, wanted):
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 %s selector %s not set to '%s' now "
            "(not reporting or no such option); the next change tries again",
            self.device_name,
            entity_id,
            selector,
            wanted,
        )
        return None
    _PENDING_SWITCHES[entity_id] = (wanted, time.monotonic())
    _recheck_when_unconfirmed(self, entity_id)
    # A device that keeps losing the switch gets it again every window; the
    # change it announces is logged once, not with every resend.
    level = (
        logging.DEBUG if pending is not None and pending[0] == wanted else logging.INFO
    )
    if _room_sensor_on_trv(self, entity_id):
        _LOGGER.log(
            level,
            "better_thermostat %s: room sensor %s belongs to SRTS-A01 %s, which "
            "regulates on its own sensor",
            self.device_name,
            self.sensor_entity_id,
            entity_id,
        )
    elif wanted == _INTERNAL_SENSOR_OPTION:
        _LOGGER.log(
            level,
            "better_thermostat %s: control mode '%s' leaves the room sensor, "
            "SRTS-A01 %s regulates on its own sensor until it is back",
            self.device_name,
            mode,
            entity_id,
        )
    else:
        _LOGGER.log(
            level,
            "better_thermostat %s: control mode '%s', SRTS-A01 %s regulates on "
            "the room temperature",
            self.device_name,
            mode,
            entity_id,
        )
    return None


def _recheck_when_unconfirmed(self: ModelFixHost, entity_id: str) -> None:
    """Check the selector once more when the switch just sent goes unconfirmed.

    The watch answers state changes only, and Home Assistant reports none
    while neither the thermostat nor the selector changes. A switch the
    device lost would then stay unsent until something in the room changes.
    The check runs a second past the confirmation window, which it then
    finds over, and is skipped once the switch is confirmed or replaced. A
    thermostat reloaded meanwhile leaves the check to the one watching the
    TRV now, which found the switch pending and scheduled none of its own.
    """
    sent = _PENDING_SWITCHES[entity_id]

    @callback
    def _check(now: datetime) -> None:
        if _PENDING_SWITCHES.get(entity_id) is not sent:
            return
        host = self
        if host.is_removed:
            watch = _SELECTOR_WATCHES.get(entity_id)
            if watch is None or watch[0].is_removed:
                return
            host = watch[0]
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 %s did not confirm '%s' within %.0f s, "
            "checking its sensor selector again",
            host.device_name,
            entity_id,
            sent[0],
            _SWITCH_CONFIRM_S,
        )
        _start_keeping(host, entity_id)

    async_call_later(self.hass, _SWITCH_CONFIRM_S + 1.0, _check)


async def _keep_selector_once(self: ModelFixHost, entity_id: str) -> None:
    """Bring the selector in line outside a write, reporting a refused switch.

    Once the device confirms ``external``, it is handed the room temperature
    right away rather than at the next write, which can be half an hour off.
    A value written before the confirmation reached a device still on its
    own sensor, which drops it and goes on reporting its own reading.
    """
    try:
        confirmed = await _keep_selector(self, entity_id)
        if confirmed != _EXTERNAL_SENSOR_OPTION:
            return
        try:
            reading = self.room_temperature
        except RuntimeError:
            # Startup has set no room temperature yet; its first reading
            # is written with the next write.
            return
        target = _input_number(self, entity_id)
        if reading is not None and target is not None:
            await log_quirk_write(
                self.real_trvs[entity_id].write_log,
                "external_temperature",
                reading,
                _write_input(self, entity_id, target, reading),
            )
    except (HomeAssistantError, OSError, TypeError, ValueError, KeyError) as ex:
        # The device is asleep or out of reach. The next change of the
        # thermostat or the selector, or the next write, tries again.
        _LOGGER.warning(
            "better_thermostat %s: SRTS-A01 sensor selector of %s not set: %s",
            self.device_name,
            entity_id,
            ex,
        )


async def _keep_selector_until_settled(self: ModelFixHost, entity_id: str) -> None:
    """Run ``_keep_selector_once`` until no change arrived during the run."""
    try:
        while not self.is_removed:
            _KEEP_AGAIN.discard(entity_id)
            await _keep_selector_once(self, entity_id)
            if entity_id not in _KEEP_AGAIN:
                return
    finally:
        _KEEPING.discard(entity_id)
        _KEEP_AGAIN.discard(entity_id)


def _start_keeping(self: ModelFixHost, entity_id: str) -> None:
    """Bring the selector in line under the thermostat's task manager."""
    if entity_id in _KEEPING:
        _KEEP_AGAIN.add(entity_id)
        return
    # Marked before the task exists: Home Assistant may start it eagerly, and
    # a run that finishes within that start clears the mark itself.
    _KEEPING.add(entity_id)
    task = self.task_manager.create_task(
        _keep_selector_until_settled(self, entity_id),
        name=f"bt_srts_a01_sensor_selector_{entity_id}",
    )
    if task is None:
        # The thermostat is being removed and started nothing.
        _KEEPING.discard(entity_id)
        return

    def _forget_cancelled(done: asyncio.Task[None]) -> None:
        # A task cancelled before its first step never enters the run, so
        # the run's own cleanup does not clear the mark; left behind, it
        # would keep a reloaded thermostat from checking the TRV at all.
        if done.cancelled():
            _KEEPING.discard(entity_id)
            _KEEP_AGAIN.discard(entity_id)

    task.add_done_callback(_forget_cancelled)


def _stop_watching(self: ModelFixHost, entity_id: str) -> None:
    """Unsubscribe the selector watch ``self`` registered for the TRV."""
    existing = _SELECTOR_WATCHES.get(entity_id)
    if existing is not None and existing[0] is self:
        del _SELECTOR_WATCHES[entity_id]
        existing[1]()


def _watch_selector(self: ModelFixHost, entity_id: str) -> None:
    """Keep the selector in line whenever the thermostat or the selector changes.

    Registered once per TRV and thermostat. The thermostat entity changes
    state when its ladder commits a new rung, which can call for the other
    option; the selector changing, by hand or by another automation, is put
    back to the option the control mode calls for.
    """
    existing = _SELECTOR_WATCHES.get(entity_id)
    if existing is not None:
        if existing[0] is self:
            return
        # A thermostat that was reloaded leaves the listener of its old self.
        existing[1]()
        del _SELECTOR_WATCHES[entity_id]
    selector = _sensor_selector(self, entity_id)
    if selector is None:
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 %s has no sensor selector to watch",
            self.device_name,
            entity_id,
        )
        return

    @callback
    def _on_change(event: Event[EventStateChangedData]) -> None:
        if self.is_removed:
            _stop_watching(self, entity_id)
            return
        if keeps_sensor_selection(self, entity_id):
            # The user keeps the selection; a check would write nothing.
            return
        selected = self.hass.states.get(selector)
        if (
            selected is not None
            and selected.state == _wanted_option(self, entity_id)
            and entity_id not in _PENDING_SWITCHES
        ):
            # The thermostat writes its state with every new reading; one
            # that leaves the selector in line needs no check.
            return
        new_state = event.data["new_state"]
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 %s changed to '%s', checking the "
            "sensor selector of %s",
            self.device_name,
            event.data["entity_id"],
            new_state.state if new_state is not None else None,
            entity_id,
        )
        _start_keeping(self, entity_id)

    unsubscribe = async_track_thermostat_state(
        self.hass, self, _on_change, also=[selector]
    )
    _SELECTOR_WATCHES[entity_id] = (self, unsubscribe)
    _LOGGER.debug(
        "better_thermostat %s: SRTS-A01 watching %s and %s to keep the sensor "
        "selector of %s in line",
        self.device_name,
        self.entity_id,
        selector,
        entity_id,
    )


async def initial_tweak(self: ModelFixHost, entity_id: str) -> None:
    """Run the default tweaks, bring the selector in line and start watching it.

    A thermostat that starts on ``SENSOR_FALLBACK`` writes the input not a
    single time, so the selector is brought in line here as well. An offset
    reset the default tweaks could not send is raised once the selector is
    taken care of.

    Raises
    ------
    OffsetResetNotSentError
        When the default tweaks could not send the offset reset.
    """
    unsent_offset_reset: OffsetResetNotSentError | None = None
    try:
        await default_initial_tweak(self, entity_id)
    except OffsetResetNotSentError as exc:
        unsent_offset_reset = exc
    _watch_selector(self, entity_id)
    await _keep_selector_once(self, entity_id)
    if unsent_offset_reset is not None:
        raise unsent_offset_reset


def _input_number(self: ModelFixHost, entity_id: str) -> str | None:
    """Return the ``external_temperature_input`` number on the TRV's device."""
    entity_registry = er.async_get(self.hass)
    reg_entity = entity_registry.async_get(entity_id)
    if reg_entity is None:
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 no registry entity for %s",
            self.device_name,
            entity_id,
        )
        return None
    target = find_keyed_device_entity(
        entity_registry,
        reg_entity.device_id,
        "number",
        _TK_EXTERNAL_TEMP,
        "external_temperature_input",
    )
    if target is None:
        _LOGGER.debug(
            "better_thermostat %s: SRTS-A01 external_temperature_input number entity not found for %s",
            self.device_name,
            entity_id,
        )
    return target


async def _write_input(
    self: ModelFixHost, entity_id: str, target: str, celsius: float
) -> bool:
    """Write ``celsius`` into the external temperature input ``target``.

    Returns
    -------
    bool
        True once the write went out; a refused one raises.
    """
    target_state = self.hass.states.get(target)
    value = external_temperature_input_value(
        target_state, celsius, _EXTERNAL_TEMPERATURE_MIN_C, _EXTERNAL_TEMPERATURE_MAX_C
    )
    self.real_trvs[entity_id].write_log.went_out_as(
        "external_temperature", external_temperature_input_celsius(target_state, value)
    )
    await self.hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": target, "value": value},
        blocking=True,
        context=self.context,
    )
    _LOGGER.debug(
        "better_thermostat %s: set SRTS-A01 external_temperature_input=%.2f on %s (for %s)",
        self.device_name,
        value,
        target,
        entity_id,
    )
    return True


async def maybe_set_external_temperature(
    self: ModelFixHost, entity_id: str, temperature: float
) -> bool:
    """Mirror the room temperature into the SRTS-A01 external temperature input.

    Looks for the number entity matching ``external_temperature_input`` on
    the TRV's device and writes the temperature, rounded to a tenth of a
    degree Celsius, converted into the unit the input publishes and held
    inside the range it publishes. The sensor selector is brought in line
    with the control mode first, because a device regulating on its own
    sensor never reads the input and may discard a value written to it.
    Under ``SENSOR_FALLBACK`` it stays on ``internal`` and the value is
    written all the same, ready for the return to ``OPTIMAL``. A room sensor
    on the TRV's own device is not mirrored at all.

    Parameters
    ----------
    self : ModelFixHost
        The Better Thermostat instance, supplying ``hass``, the TRV registry
        and the context the service calls are made under.
    entity_id : str
        The TRV whose device carries the input.
    temperature : float
        The room temperature to mirror into the device, in degrees Celsius.

    Returns
    -------
    bool
        True when the input was written, False when the device names no
        such input, the room sensor belongs to the TRV, the value is not a
        number, or the device refused the write.
    """
    try:
        target = _input_number(self, entity_id)
        if target is None:
            return False

        try:
            celsius = float(temperature)
        except TypeError, ValueError:
            _LOGGER.debug(
                "better_thermostat %s: SRTS-A01 maybe_set_external_temperature got non-float: %s",
                self.device_name,
                temperature,
            )
            return False

        _watch_selector(self, entity_id)

        # The selector goes first: a device on its internal sensor discards
        # the input. It takes the switch seconds after the call returns, so
        # the value written here can still be dropped; the watch writes the
        # room temperature again once the device confirms the switch.
        await _keep_selector(self, entity_id)

        if _room_sensor_on_trv(self, entity_id):
            _LOGGER.debug(
                "better_thermostat %s: SRTS-A01 external temperature not mirrored: room sensor %s belongs to %s",
                self.device_name,
                self.sensor_entity_id,
                entity_id,
            )
            return False

        return await _write_input(self, entity_id, target, celsius)
    except (
        HomeAssistantError,
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
    ) as ex:
        # The device did not take the value: it is asleep, out of reach, its
        # integration is reloading, or it declares a narrower range than the
        # clamp above. Reporting the refused write as a declined one leaves
        # the caller free to serve the remaining TRVs and to control on the
        # new reading; the next write retries.
        _LOGGER.warning(
            "better_thermostat %s: SRTS-A01 external temperature write for %s failed: %s",
            self.device_name,
            entity_id,
            ex,
        )
        return False


class _Surface:
    """Quirk surface of the module, bound below to each Protocol it implements."""

    fix_local_calibration = staticmethod(fix_local_calibration)
    fix_target_temperature_calibration = staticmethod(
        fix_target_temperature_calibration
    )
    override_set_hvac_mode = staticmethod(override_set_hvac_mode)
    override_set_temperature = staticmethod(override_set_temperature)
    initial_tweak = staticmethod(initial_tweak)
    maybe_set_external_temperature = staticmethod(maybe_set_external_temperature)


_MODEL_QUIRKS: ModelQuirks = _Surface()
_EXTERNAL_TEMPERATURE_QUIRK: ExternalTemperatureQuirk = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
