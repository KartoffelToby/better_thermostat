"""Controlling module for Better Thermostat."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterable, Sequence
import contextlib
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
import logging
import math
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple

from homeassistant.components.climate.const import (
    ATTR_HVAC_ACTION,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    HVACAction,
    HVACMode,
)
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import (
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.util.unit_conversion import TemperatureConverter

from custom_components.better_thermostat.adapters import ramses_cc
from custom_components.better_thermostat.adapters.base import published_reading
from custom_components.better_thermostat.adapters.delegate import (
    VALVE_WRITE_PATHS,
    WritePath,
    calibration_entity_disabled,
    get_calibration_offset,
    set_calibration_offset,
    set_temperature,
    set_valve,
    setpoint_on_device_grid,
    valve_channel_available,
    write_hvac_mode,
)
from custom_components.better_thermostat.adapters.valve_entity import (
    ValveEntityRange,
    valve_entity_range,
    valve_entity_value,
)
from custom_components.better_thermostat.calibration import effective_room_temperature
from custom_components.better_thermostat.core.decide import (
    KernelState,
    decide,
    is_boost_heating,
)
from custom_components.better_thermostat.core.desired import (
    DesiredState,
    Suppression,
    TrvDesired,
)
from custom_components.better_thermostat.core.fsm.anomaly import (
    gating_codes as anomaly_gating_codes,
    next_evaluation_monotonic as anomaly_next_evaluation_monotonic,
    visible_codes as anomaly_visible_codes,
)
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.fsm.maintenance import (
    MAX_RUN_S,
    MaintenanceRunning,
)
from custom_components.better_thermostat.core.fsm.night_setback import (
    HeatSupply,
    NightSetbackState,
    SetbackWindow,
    heat_supply,
)
from custom_components.better_thermostat.core.safety import (
    clamp as safety_clamp,
    resolve_offset_bounds,
)
from custom_components.better_thermostat.core.snapshot import HvacMode, WorldSnapshot
from custom_components.better_thermostat.core.watchdog import (
    WATCHDOG_MAX_AGE_S,
    control_loop_stalled,
)
from custom_components.better_thermostat.entity import (
    announce_cycle_done,
    announce_learned_state,
)
from custom_components.better_thermostat.events.cooler import cooling_writes_as_held
from custom_components.better_thermostat.events.trv import (
    convert_outbound_states,
    reports_written_setpoint,
    trigger_trv_change,
)
from custom_components.better_thermostat.model_fixes.model_quirks import (
    offset_from_device,
    override_set_temperature,
    trv_report_is_unreadable,
    trv_state_unknown_as_available,
    valve_readings,
)
from custom_components.better_thermostat.model_fixes.types import (
    ValveKeepaliveQuirk,
    ValveReading,
)
from custom_components.better_thermostat.trv import BudgetRetry, WithdrawnHvacMode
from custom_components.better_thermostat.utils.advanced_flags import advanced_flag
from custom_components.better_thermostat.utils.anomaly_repairs import (
    sync_anomaly_repairs_and_actions,
)
from custom_components.better_thermostat.utils.calibration.pid import resolve_unique_id
from custom_components.better_thermostat.utils.clock import (
    HaDeadline,
    wait_for_change,
    wait_for_ha_timer,
)
from custom_components.better_thermostat.utils.command_context import newer_cause
from custom_components.better_thermostat.utils.const import (
    CONF_CHILD_LOCK,
    CONF_HOMEMATICIP,
    CONF_NO_OFF_SYSTEM_MODE,
    VALVE_CALIBRATION_MODES,
    VALVE_HOLD_OPENING_PERCENT,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.helpers import (
    COOLER_QUANTIZATION_TOLERANCE_K,
    COOLER_SETPOINT_KEYS,
    SETPOINT_MATCH_TOLERANCE,
    TRV_SETPOINT_KEYS,
    CoolerCommand,
    CoolerFailureRun,
    CoolerSendCache,
    SentCommand,
    as_published_setpoint,
    attr_to_celsius,
    clamp_valve_percent,
    configured_calibration_mode,
    configured_calibration_output,
    convert_to_float,
    cooler_mode_diverges,
    cooler_send_cache,
    cooling_owns_dual_role_device,
    device_released,
    dual_role_entity_id,
    get_current_set_temperatures,
    is_own_context,
    last_sent_cooler_temperature,
    matches_any_setpoint,
    mode_remap,
    normalize_step,
    on_cooler_grid,
    read_bound_celsius,
    read_setpoint_celsius,
    regulation_target,
    setpoint_echo_window,
    settle_cooler_reading,
    state_is_assumed,
    state_is_live,
    state_temperature_unit,
    supports_single_target_temperature,
    supports_temperature_range,
    target_offset_of,
)
from custom_components.better_thermostat.utils.hvac_action import (
    COOLER_MODE_HYSTERESIS_K,
    should_cool_with_tolerance,
)
from custom_components.better_thermostat.utils.retry import (
    DeviceCallTimeoutError,
    command_cancellation_as_disconnect,
    device_call_deadline,
)
from custom_components.better_thermostat.utils.scheduler import request_control_cycle
from custom_components.better_thermostat.utils.snapshot import build_snapshot
from custom_components.better_thermostat.utils.stored_values import finite_or_none
from custom_components.better_thermostat.utils.watcher import (
    UNAVAILABLE_OR_UNKNOWN_STATES,
    clear_unapplied_setpoint,
    follow_calibration_offset_at_limit,
    report_invalid_valve_calibration,
    report_unapplied_setpoint,
)
from custom_components.better_thermostat.utils.write_log import log_quirk_write

if TYPE_CHECKING:
    from custom_components.better_thermostat.climate import BetterThermostat
    from custom_components.better_thermostat.trv import Trv, WriteChannel
    from custom_components.better_thermostat.utils.telemetry import ValveCommand

_LOGGER = logging.getLogger(__name__)

# Write budget: minimum spacing between non-safety writes to one TRV.
# TRVs are battery- and radio-constrained; bursts of writes are a real
# failure cause. Safety-relevant writes (frost floor, OFF) bypass this.
MIN_WRITE_INTERVAL_S = 30.0

# How far short of its interval a write may come and still find its budget
# open. A cycle scheduled for the end of the interval measures the interval
# as a difference of two clock readings, which rounding can leave a few
# 1e-14 s short; a millisecond is far above that and far below any spacing
# the budget keeps.
WRITE_BUDGET_TOLERANCE_S = 0.001

# A HomematicIP head shares its access point's 1 % radio duty cycle (36 s of
# airtime an hour) with every other HomematicIP device in the home, so it is
# written at most once per ten minutes per channel, the interval its own
# internal temperature is read at.
HOMEMATICIP_MIN_WRITE_INTERVAL_S = 600.0
# Device tolerance when comparing commanded vs reported setpoints.
RECONCILE_TOLERANCE_K = 0.05
# Floor for the commanded-vs-reported offset comparison. One declared offset
# step is the right window only while that step describes the grid the device
# reports on; an adapter declaring a nominal 0.01 K step describes a
# continuous range instead, and any report rounded coarser than that then reads
# as a divergence the write gate re-asserts on every control cycle. The floor
# covers those roundings and stays below the 0.1 K resolution a TRV reports its
# own temperature at, so no calibration error the room can feel hides beneath
# it. The setpoint channel's read-back tolerance describes a different
# comparison, so the offset channel carries its own floor.
OFFSET_MATCH_TOLERANCE_K = 0.05
# Resend throttle for the cooler path: cooler commands go straight to the
# service call (no reconciler in between), so an identical command is
# suppressed while the device's state feedback lags. A changed desired value
# passes this throttle untouched; only the failure backoff below can hold it.
# A mode command also passes it once per interval when the cooler has
# reported a mode change since the send (see _write_cooler_mode).
#
# An air conditioner protects its compressor by ignoring commands for
# several minutes after a mode change, so re-asserting inside that window
# cannot achieve anything: manufacturers state three minutes, and dedicated
# thermostats hold the compressor off for four to five. The interval sits in
# that band and strictly below the periodic ticks that drive a control cycle
# — the five-minute reconcile and time triggers, the fifteen-minute watchdog
# — because the throttle compares strictly and the clock is read partway
# into a cycle: at exactly one tick period, scheduling jitter would decide
# whether a tick counts, and the pacing would land anywhere between one and
# two tick periods. A device that applies what it is told never reaches the
# interval at all — the timestamp only advances on a send, so a converged
# cooler leaves the window permanently open and a divergence appearing after
# that convergence is corrected on the next cycle.
COOLER_RESEND_INTERVAL_S = 240.0
# A rejected cooler command is not a completed send, so the resend throttle
# cannot pace its retry. Consecutive failures on one channel are paced by
# their own backoff instead, starting at this base. The base is deliberately
# shorter than the resend interval: a rejected command never reached the
# device, so there is no compressor window to respect, and the wait exists
# only to keep a rate-limited endpoint from being retried on every cycle.
COOLER_FAILURE_BACKOFF_BASE_S = 30.0
# Growth of that backoff: the first retry waits the base, each further one
# doubles the wait by this factor.
COOLER_FAILURE_BACKOFF_FACTOR = 2.0
# Ceiling of that backoff, half an hour. A channel that has been rejected
# this often is not going to accept the next command either, so the run is
# paced well beyond the resend interval; a device that starts working again
# is picked up on the following attempt.
COOLER_FAILURE_BACKOFF_MAX_S = 1800.0
# Longest run the backoff can tell apart. Past it the wait is pinned at the
# ceiling anyway, while the exponent would keep growing on a device that
# rejects every write until the float power overflows and takes the whole
# cooler cycle down with it.
COOLER_FAILURE_BACKOFF_MAX_RUN = 1 + math.ceil(
    math.log(
        COOLER_FAILURE_BACKOFF_MAX_S / COOLER_FAILURE_BACKOFF_BASE_S,
        COOLER_FAILURE_BACKOFF_FACTOR,
    )
)
# What the send cache answers for a channel that has sent nothing yet.
_NOTHING_SENT: Final = SentCommand(None, None)
# Valve deviations below this share of an entity's range, in percent, are
# the device's own business.
RECONCILE_VALVE_TOLERANCE_PCT = 5.0
# Pause before re-queueing a cycle in which a TRV reported failure, so a
# persistently failing device cannot spin the control queue. Each further
# failure of the same cycle doubles the pause.
FAILED_CYCLE_BACKOFF_S = 2.0
# Ceiling of that pause. The five-minute reconcile tick queues a cycle for a
# device that does not hold what it was sent anyway, so a longer pause would
# not space the attempts any further; it would only hold back the retry that
# picks up a device which starts accepting the command again.
FAILED_CYCLE_BACKOFF_MAX_S = 300.0
# Once a run of failed cycles has reached that ceiling it is reported as a
# warning at most this often, with how long it has lasted; the attempts in
# between go to the debug log. A device that refuses for good would otherwise
# leave the same warning every few minutes all day.
FAILED_CYCLE_WARNING_INTERVAL_S = 3600.0
# Pause at the end of a TRV's control call while its state events are still
# ignored, so the device's reports of what was just written land inside that
# window instead of being taken as a change made at the device.
TRV_STATE_SETTLE_S = 3.0

# Pause a write watchdog waits after an optimistic match before confirming it.
# Strictly longer than TRV_STATE_SETTLE_S so a delayed packet carrying the
# replaced value during the settle pause cannot replay against a cleared record.
WRITE_CONFIRM_SETTLE_SECONDS = 4.0

# How long after a write is confirmed a report of the setpoint the device held
# before it still counts as the device repeating that setpoint rather than as a
# press. Tuya heads under ZHA show a written setpoint at once, so the settle
# pause confirms the write, and then report the setpoint they held before the
# write once more up to about 16 s after it went out. 30 s covers that with
# margin and stays short enough that a deliberate turn back to the previous
# setpoint half a minute later is a press again.
SUPERSEDED_SETPOINT_ECHO_SECONDS = 30.0

# Pause after a calibration watchdog ends, before it reopens the offset
# write gate, so the device's reports of the offset just confirmed land
# before the next offset write may go out.
CALIBRATION_CONFIRM_SETTLE_SECONDS = 2.0

# How long a write channel waits for the device to confirm a command
# before its watchdog releases the in-flight flag and assumes the command
# applied. Shared by the mode, setpoint and calibration watchdogs, so a
# device that never confirms paces its re-assert at this interval on
# every channel.
WRITE_CONFIRM_TIMEOUT_S = 360

# A setpoint the device has not taken is written again by the next control
# cycle that finds the device holding another value. While the device keeps
# not taking it, each further write of the run waits this factor longer than
# the one before, starting at the channel's write interval: a write lost on
# the air is repeated at the normal pace, and a device that refuses the value
# is not written every cycle for as long as it refuses.
SETPOINT_RETRY_BACKOFF_FACTOR = 2.0
# Ceiling of that wait. A device that refuses the value is still written once
# an hour, so one that starts taking it again converges without a change of
# target.
SETPOINT_RETRY_BACKOFF_MAX_S = 3600.0
# Longest run the backoff tells apart; past it the wait is pinned at the
# ceiling anyway, and the exponent stays finite on a device that refuses
# every write for weeks.
SETPOINT_RETRY_BACKOFF_MAX_RUN = 1 + math.ceil(
    math.log(
        SETPOINT_RETRY_BACKOFF_MAX_S / MIN_WRITE_INTERVAL_S,
        SETPOINT_RETRY_BACKOFF_FACTOR,
    )
)
# Writes in a run, the first one and five retries, after which a device that
# still does not hold the value is reported as a device error. At the normal
# write interval the run has lasted a quarter of an hour by then, far longer
# than a sleeping device takes to wake and answer.
SETPOINT_UNAPPLIED_WRITES_LIMIT = 6

# A valve write the device refused is attempted again, and each further
# attempt of the run waits this factor longer than the one before, starting
# at the normal write interval. A refusing battery head woken for every
# attempt congests its radio network. The close of an OFF or of an open
# window or door is repeated at the normal write interval instead, and a
# write after a user change since the last attempt waits only for the
# write budget.
VALVE_REFUSAL_BACKOFF_FACTOR = 2.0
# Ceiling of that wait, the period of the five-minute recompute tick that
# re-derives the valve position anyway. A device that starts taking writes
# again is picked up within one tick.
VALVE_REFUSAL_BACKOFF_MAX_S = 300.0
# Longest run the backoff tells apart; past it the wait is pinned at the
# ceiling, and the exponent stays finite on a device that refuses for weeks.
VALVE_REFUSAL_BACKOFF_MAX_RUN = 1 + math.ceil(
    math.log(
        VALVE_REFUSAL_BACKOFF_MAX_S / MIN_WRITE_INTERVAL_S, VALVE_REFUSAL_BACKOFF_FACTOR
    )
)

# A mode written again in a run of writes of the same mode waits this factor
# longer with each further write, starting at the normal write interval and
# ending at the mode channel's own interval. A device that keeps leaving the
# mode it is sent, or keeps reporting the mode it held before, is then not
# written on each of its reports. A write more than twice the channel's
# interval after the one before starts a new run.
MODE_REPEAT_BACKOFF_FACTOR = 2.0
# Longest run the backoff tells apart; past it the wait is pinned at the
# channel's interval anyway.
MODE_REPEAT_BACKOFF_MAX_RUN = 1 + math.ceil(
    math.log(
        HOMEMATICIP_MIN_WRITE_INTERVAL_S / MIN_WRITE_INTERVAL_S,
        MODE_REPEAT_BACKOFF_FACTOR,
    )
)


def _mode_write_wait_remaining(
    self: BetterThermostat, trv: Trv, mode: str, *, suppressed: bool
) -> float:
    """Seconds until ``mode`` may be written to this TRV; zero when it may now.

    A mode other than the one last written goes out at once, and so does the
    first write after the device was seen holding the mode and left it again,
    on a HomematicIP head for a ``suppressed`` OFF only (see
    :func:`_mode_write_repeats`).
    Writing again a mode the device has not been seen taking waits for the
    mode channel's interval. ``suppressed`` marks the OFF of an open window,
    door or no call for heat that keeps the normal pace (see
    :func:`_suppression_off_keeps_normal_pace`): it waits the normal write
    interval on a HomematicIP head too, so the head does not heat into the
    open window for its whole interval. Each further write of a run waits
    longer than the one before, up to the channel's interval.
    """
    last_write = trv.last_write_monotonic.get("mode")
    if last_write is None or mode != trv.mode_write_run_mode:
        return 0.0
    run = min(trv.mode_write_run, MODE_REPEAT_BACKOFF_MAX_RUN)
    repeats = (
        mode == trv.last_hvac_mode_sent
        if suppressed
        else _mode_write_repeats(trv, mode)
    )
    if not repeats and run <= 1:
        return 0.0
    interval = _write_interval_seconds(self, trv, "mode")
    wait = interval
    if suppressed:
        wait = min(
            MIN_WRITE_INTERVAL_S * MODE_REPEAT_BACKOFF_FACTOR ** (run - 1),
            max(interval, MIN_WRITE_INTERVAL_S),
        )
    return max(wait - (self.clock.monotonic() - last_write), 0.0)


def _count_mode_write(self: BetterThermostat, trv: Trv, mode: str) -> None:
    """Count a write of ``mode`` into the TRV's run of writes of one mode.

    Read before the write stamps the mode channel: the run goes on while
    the write before carried the same mode and lies less than twice the
    channel's interval back.
    """
    last_write = trv.last_write_monotonic.get("mode")
    if (
        mode == trv.mode_write_run_mode
        and last_write is not None
        and self.clock.monotonic() - last_write
        < 2 * _write_interval_seconds(self, trv, "mode")
    ):
        trv.mode_write_run = min(trv.mode_write_run + 1, MODE_REPEAT_BACKOFF_MAX_RUN)
        return
    trv.mode_write_run_mode = mode
    trv.mode_write_run = 1


def _valve_refusal_wait_remaining(
    self: BetterThermostat, trv: Trv, *, safety_close: bool
) -> float:
    """Seconds until a TRV that refused its last valve write is written again.

    Zero when the last valve write went through, when the user changed the
    room's target or mode since that attempt, or when the run's wait has
    already passed. ``safety_close`` marks the close of an OFF or of an open
    window or door, which waits only the normal write interval.
    """
    run = min(trv.refused_valve_writes, VALVE_REFUSAL_BACKOFF_MAX_RUN)
    last_attempt = trv.last_write_monotonic.get("valve")
    if run == 0 or last_attempt is None:
        return 0.0
    user_change = self.last_user_change_monotonic
    if user_change is not None and user_change > last_attempt:
        return 0.0
    wait = (
        MIN_WRITE_INTERVAL_S
        if safety_close
        else min(
            MIN_WRITE_INTERVAL_S * VALVE_REFUSAL_BACKOFF_FACTOR ** (run - 1),
            VALVE_REFUSAL_BACKOFF_MAX_S,
        )
    )
    return max(wait - (self.clock.monotonic() - last_attempt), 0.0)


def _user_changed_since_write(
    self: BetterThermostat, trv: Trv, channel: WriteChannel
) -> bool:
    """Whether the user changed the room's target or mode since the last write on ``channel``."""
    user_change = self.last_user_change_monotonic
    last_write = trv.last_write_monotonic.get(channel)
    return user_change is not None and (last_write is None or last_write < user_change)


def _write_interval_seconds(
    self: BetterThermostat, trv: Trv, channel: WriteChannel
) -> float:
    """Minimum spacing between non-safety writes to this TRV on ``channel``.

    The first setpoint or mode write after the user changed the room's
    target or mode goes out at the normal pace on a HomematicIP head too: the user
    expects the head to follow within the normal interval, and a flurry of
    changes still coalesces on it. That write consumes the exemption.

    A setpoint the device has not taken backs off from that interval with
    every further write of the run, up to ``SETPOINT_RETRY_BACKOFF_MAX_S``.
    A user change since the last write is exempt from the backoff as well:
    the value the user asked for may be one the device takes.
    """
    homematicip = advanced_flag(trv.advanced, CONF_HOMEMATICIP)
    interval = HOMEMATICIP_MIN_WRITE_INTERVAL_S if homematicip else MIN_WRITE_INTERVAL_S
    if channel == "mode":
        if homematicip and _user_changed_since_write(self, trv, channel):
            return MIN_WRITE_INTERVAL_S
        return interval
    if channel != "setpoint":
        return interval
    run = min(trv.unapplied_setpoint_writes, SETPOINT_RETRY_BACKOFF_MAX_RUN)
    if run <= 1 and not homematicip:
        return interval
    if _user_changed_since_write(self, trv, channel):
        return MIN_WRITE_INTERVAL_S
    if run <= 1:
        return interval
    backoff = interval * SETPOINT_RETRY_BACKOFF_FACTOR ** (run - 1)
    return max(interval, min(backoff, SETPOINT_RETRY_BACKOFF_MAX_S))


def _mode_write_repeats(trv: Trv, mode: str) -> bool:
    """Whether writing ``mode`` to ``trv`` repeats a mode write, which waits for the budget.

    A mode the device has not been seen taking yet is a repeat. On a
    HomematicIP head the mode Better Thermostat last commanded is one as
    well after the device took it and left it again: every mode write
    costs airtime on the access point's duty cycle, and a head that keeps
    leaving the mode would otherwise be written on every report (#2968).
    """
    if mode == trv.last_hvac_mode_sent:
        return True
    return mode == trv.last_hvac_mode and advanced_flag(trv.advanced, CONF_HOMEMATICIP)


def _suppression_off_keeps_normal_pace(
    self: BetterThermostat, trv: Trv, mode: str, state: State
) -> bool:
    """Whether the OFF of an open window, door or no call for heat repeats at the normal pace.

    It does on every head that is not HomematicIP. On a HomematicIP head it
    does while the head has not been seen taking the OFF last sent, and
    while the head's current report shows it able to heat: a setpoint above
    the head's minimum, or the head saying it is heating. Such a head heats
    into the open window, whether it never got the OFF or was switched back
    on the device, so it is not left alone for the head's whole interval.
    A head that took the OFF and dropped back to heating mode at its
    minimum without heating waits for the head's interval instead, so a
    head that keeps dropping back is not written every few seconds on the
    access point's duty cycle.
    """
    if not advanced_flag(trv.advanced, CONF_HOMEMATICIP):
        return True
    if mode == trv.last_hvac_mode_sent:
        return True
    if state.attributes.get(ATTR_HVAC_ACTION) == HVACAction.HEATING:
        return True
    setpoints = get_current_set_temperatures(self, state, "controlling()")
    if trv.min_temp is None or not setpoints:
        return True
    return max(setpoints) > trv.min_temp + _reconcile_tolerance(self, state)


def _budget_open(
    last_write: float, now_monotonic: float, interval_seconds: float
) -> bool:
    """Whether a channel's write-budget slot is free again.

    A follow-up cycle is scheduled for the time the budget has left, so it
    reads the elapsed time as a sum on a float clock that can fall a
    rounding error short of the interval. Such a cycle finds the slot free.
    """
    return now_monotonic - last_write >= interval_seconds - WRITE_BUDGET_TOLERANCE_S


def _consume_budget(
    self: BetterThermostat,
    entity_id: str,
    channel: WriteChannel,
    *,
    bypass: bool = False,
) -> bool:
    """Occupy one channel's write-budget slot, or defer the write.

    Returns True when the write may proceed; the slot is stamped — also
    for bypassing (safety-relevant) writes, so the spacing stays
    accurate. Returns False when the budget defers, after logging it.
    """
    trv = self.real_trvs[entity_id]
    now = self.clock.monotonic()
    last = trv.last_write_monotonic.get(channel)
    if (
        not bypass
        and last is not None
        and not _budget_open(last, now, _write_interval_seconds(self, trv, channel))
    ):
        _LOGGER.debug(
            "better_thermostat %s: write budget defers %s write to %s "
            "(%.0fs since last write)",
            self.device_name,
            channel,
            entity_id,
            now - last,
        )
        return False
    trv.last_write_monotonic[channel] = now
    return True


def _budget_remaining(
    self: BetterThermostat, entity_id: str, channel: WriteChannel
) -> float:
    """Seconds until a channel's write-budget slot reopens."""
    trv = self.real_trvs[entity_id]
    last = trv.last_write_monotonic.get(channel)
    if last is None:
        # Never written on this channel, so the slot is already open.
        # Subtracting a monotonic clock from zero would yield a large
        # negative interval instead.
        return 0.0
    return _write_interval_seconds(self, trv, channel) - (self.clock.monotonic() - last)


def _no_off_system_mode(trv: Trv) -> bool:
    """Whether this TRV cannot be switched off.

    Such devices receive their min temperature in place of OFF and keep
    reporting a heating mode, by design. Answered by the capability
    descriptor, not by re-deriving from raw fields.
    """
    return not trv.capabilities().supports_off_mode


def _heating_rests_dual_role_device(self: BetterThermostat, entity_id: str) -> bool:
    """Whether the heating channel switches a device carrying both roles off.

    A reversible air conditioner held in its heating mode runs its own
    thermostat on its own sensor, and the lowest setpoint it accepts does not
    keep it from heating: it heats a room that needs no heat, and in a room
    with a cooling target it heats the room into the cooling band, where the
    cooling channel takes it over and cools it back down. While the room
    needs no heat, the heating channel therefore switches the device off, as
    the cooling channel switches a cooler of its own off.

    Heating starts below the regulation target, the heating target shifted by
    the target offset, minus the tolerance, the edge the room's heating action
    uses. Once the heating channel has switched the
    device into a heating mode it stays there until the room is back at the
    target; a tolerance narrower than COOLER_MODE_HYSTERESIS_K takes the
    missing width from above the target, so a device whose own thermostat
    holds the room at the target is not switched off and on with every
    reading there. The room's temperature is the one the heating law reads:
    under SENSOR_FALLBACK the TRV readings, since the value the failed room
    sensor last sent stays on the entity. A room without a usable
    temperature, which HOLD is, keeps the heating mode, as the heating
    channel's other devices do. A device that cannot be
    switched off keeps its heating mode as well: in place of OFF it would
    receive its lowest setpoint without a mode, and a device the cooling
    channel left in COOL would keep cooling at that setpoint.
    """
    if entity_id != dual_role_entity_id(self):
        return False
    if _no_off_system_mode(self.real_trvs[entity_id]):
        return False
    if self.kernel_state.control_mode.mode == ControlMode.HOLD:
        return False
    room_temperature = effective_room_temperature(self)
    if room_temperature is None:
        return False
    heat_target_temperature = regulation_target(self)
    tolerance = max(0.0, self.tolerance)
    last_mode = self.real_trvs[entity_id].last_hvac_mode
    if last_mode not in (None, HVACMode.OFF, HVACMode.COOL):
        return room_temperature >= heat_target_temperature + max(
            0.0, COOLER_MODE_HYSTERESIS_K - tolerance
        )
    return room_temperature >= heat_target_temperature - tolerance


def _schedule_budget_retry(
    self: BetterThermostat, entity_id: str, retry_in_seconds: float
) -> None:
    """Queue one control cycle for when the write budget reopens.

    A deferred setpoint write needs this follow-up: the reconciler
    compares the device against the last value actually written — which
    the device still matches — and configurations without a calibration
    tick have no other periodic trigger.

    A retry already due no later than this one covers it. A retry due
    later, such as one waiting out a HomematicIP head's interval when a
    user change has since shortened it, is cancelled and replaced. Whichever
    timer stays, the retry answers the newer of the two causes: a room's
    cycle covers every TRV, so a cycle answering an older call can defer a
    write that a newer call asked for.
    """
    trv = self.real_trvs[entity_id]
    delay = max(retry_in_seconds, 0.0)
    due_at = self.clock.monotonic() + delay
    # The deferred write answers the cause of the cycle that deferred it,
    # not that cycle's own context: the logbook reads the user behind a
    # write from the parent of its context alone.
    origin = self.command_contexts.cause_of(self.context)
    scheduled = trv.budget_retry
    if scheduled is not None:
        # A cycle nothing asked for, or one that answers an older cause,
        # leaves the retry the cause it has.
        origin = newer_cause(scheduled.origin, origin)
        if scheduled.due_at <= due_at:
            # The retry already pending carries this cycle's write as well.
            if origin is not scheduled.origin:
                trv.budget_retry = replace(scheduled, origin=origin)
            return
        scheduled.task.cancel()
        trv.budget_retry = None

    async def _retry() -> None:
        answered = origin
        try:
            await wait_for_ha_timer(self.hass, delay)
        finally:
            # A replacement retry owns the bookkeeping from here on.
            pending = trv.budget_retry
            if pending is not None and pending.due_at == due_at:
                answered = pending.origin
                trv.budget_retry = None
        request_control_cycle(self, origin=answered)

    task = self.task_manager.create_task(_retry(), name=f"bt_budget_retry_{entity_id}")
    if task is not None:
        trv.budget_retry = BudgetRetry(due_at=due_at, task=task, origin=origin)


def _offset_entity_reports_an_offset(state: State | None) -> bool:
    """Return whether a calibration entity reports an offset it holds.

    Only such a report confirms an offset write. Without an entity, or with
    one that is unavailable, holds no number or holds a value it reserves,
    the adapter reads 0.0, which says nothing about the TRV.
    """
    if not state_is_live(state):
        return False
    try:
        return published_reading(state) is not None
    except ValueError, TypeError:
        return False


def _end_write_outage(
    self: BetterThermostat, entity_id: str, channel: WritePath
) -> None:
    """End the outage of a write channel whose value the device holds."""
    if self.real_trvs[entity_id].unreachable_write_channels.pop(channel, None):
        _LOGGER.info(
            "better_thermostat %s: %s holds what its failed %s write carried; "
            "the channel no longer counts as failing",
            self.device_name,
            entity_id,
            channel,
        )


def _schedule_reachability_retry(self: BetterThermostat, entity_id: str) -> None:
    """Queue one control cycle for an offline TRV's next retry window.

    Consumes the reachability region's ``retry_at``: the cycle re-reads
    the device's state without actively probing it. If the TRV is
    reachable when the cycle runs, normal control resumes and may write
    to it. If it stays offline, the kernel does not address it outside
    boost heating, and the region's step advances the exponential
    backoff. Availability events still trigger an immediate cycle when
    the device returns by itself.

    The wait runs on Home Assistant's timer rather than a sleep, so it
    follows Home Assistant's clock; the task around it is what the entity
    cancels when it is removed.
    """
    region = self.kernel_state.reachability.get(entity_id)
    if region is None or region.online or region.retry_at is None:
        return
    trv = self.real_trvs[entity_id]
    if trv.reachability_retry_pending:
        return
    trv.reachability_retry_pending = True
    delay = max(region.retry_at - self.clock.monotonic(), 0.0)

    async def _retry() -> None:
        due: asyncio.Future[None] = self.hass.loop.create_future()

        @callback
        def _due(_now: datetime) -> None:
            if not due.done():
                due.set_result(None)

        cancel_timer = async_call_later(self.hass, delay, _due)
        try:
            await due
        finally:
            cancel_timer()
            trv.reachability_retry_pending = False
        request_control_cycle(self)

    self.task_manager.create_task(_retry(), name=f"bt_reachability_retry_{entity_id}")


def _stamp_heartbeat(self: BetterThermostat) -> None:
    """Record that a control cycle ran to a deliberate decision.

    Skipping an unavailable TRV or deferring a write to the budget is
    such a decision; error paths that bail out without one deliberately
    leave the stamp alone so the watchdog can detect a silent hang.
    """
    self.kernel_state = replace(
        self.kernel_state, last_control_monotonic=self.clock.monotonic()
    )


def _released_during_cycle(self: BetterThermostat, entity_id: str | None) -> bool:
    """Return whether the device is the user's at this write.

    A cycle decides once and then writes device after device, awaiting each
    write. The room's devices, or this one alone, can be released meanwhile,
    and from then on nothing is sent to it, whatever the cycle decided
    before. Every write of a cycle asks this right before it goes out.
    """
    if not device_released(self, entity_id):
        return False
    _LOGGER.debug(
        "better_thermostat %s: device released during the cycle, leaving %s alone",
        self.device_name,
        entity_id,
    )
    return True


def _get_valve_control(
    self: BetterThermostat,
    snapshot: WorldSnapshot,
    entity_id: str,
    calibration_mode: CalibrationMode | None,
    calibration_output: CalibrationOutput | None,
    *,
    hvac_mode: HvacMode | None,
) -> tuple[ValveCommand | None, str | None]:
    """Determine valve control settings from the intent, boost or calibration.

    BT drives the valve only under a calibration mode that computes a valve
    opening. Under a mode that only sends setpoints, nothing writes the
    valve again later, so any write, a boost opening or an OFF close, would
    stay for good; such a TRV heats by setpoint, boost included. Where BT
    drives the valve, an OFF intent (``hvac_mode``: BT off, an open window
    or door, no call for heat) closes it, since the controllers publish no
    valve command then. A valve-only device closes for an incompatible
    stored calibration mode and uses a fixed emergency opening in HOLD,
    since it has no thermostat to take over.

    Returns a tuple of (valve_command, source_name).
    Returns (None, None) if no valve control should be applied.
    """
    # Forcing the valve on a non-direct-valve TRV bypasses the calibration chain
    # and leaves the valve stuck open after boost ends.
    if calibration_output != CalibrationOutput.DIRECT_VALVE_BASED:
        return None, None

    trv = self.real_trvs.get(entity_id)
    valve_only = trv is not None and trv.uses_valve_only_control
    if valve_only and calibration_mode not in VALVE_CALIBRATION_MODES:
        # Stored configurations may predate the form validation. Neither
        # boost nor an OFF intent may leave an invalid controller's valve open.
        return {"valve_percent": 0, "apply_valve": True}, "invalid_calibration_mode"
    if calibration_mode not in VALVE_CALIBRATION_MODES:
        return None, None

    if hvac_mode == HvacMode.OFF:
        return {"valve_percent": 0, "apply_valve": True}, "hvac_off"

    if valve_only and self.kernel_state.control_mode.mode == ControlMode.HOLD:
        return {
            "valve_percent": VALVE_HOLD_OPENING_PERCENT,
            "apply_valve": True,
        }, "hold"

    if is_boost_heating(snapshot):
        _trv = self.real_trvs.get(entity_id)
        max_opening = _trv.valve_max_opening if _trv is not None else 100
        if isinstance(max_opening, (int, float)):
            target_percent = clamp_valve_percent(max_opening)
        else:
            target_percent = 100
        return {"valve_percent": target_percent, "apply_valve": True}, "boost_mode"

    # Try calibration balance from various calibration modes
    cal_bal = self.real_trvs[entity_id].calibration_balance
    if (
        cal_bal is not None
        and cal_bal.get("apply_valve")
        and cal_bal.get("valve_percent") is not None
    ):
        return cal_bal, calibration_mode.value

    return None, None


def _schedule_anomaly_followup(self: BetterThermostat, now_monotonic: float) -> None:
    """Arm or cancel the anomaly dwell/recovery/liveness follow-up timer."""
    due_at = (
        anomaly_next_evaluation_monotonic(
            self.kernel_state.anomaly,
            room_time_constant_minutes=(
                self.anomaly_evidence.room_time_constant_minutes(now_monotonic)
            ),
        )
        if self.kernel_state.anomaly_detection
        else None
    )
    existing_task = self._anomaly_followup_task
    existing_due = self._anomaly_followup_due
    if due_at is None:
        if existing_task is not None and not existing_task.done():
            existing_task.cancel()
        self._anomaly_followup_task = None
        self._anomaly_followup_due = None
        return
    if (
        existing_task is not None
        and not existing_task.done()
        and existing_due is not None
        and existing_due <= due_at + 1e-6
    ):
        return
    if existing_task is not None and not existing_task.done():
        existing_task.cancel()
    self._anomaly_followup_task = None
    self._anomaly_followup_due = None
    loop = getattr(self.hass, "loop", None) if self.hass is not None else None
    if (
        not isinstance(loop, asyncio.AbstractEventLoop)
        or not loop.is_running()
        or self.task_manager.closed
    ):
        return
    delay_seconds = max(0.05, due_at - now_monotonic)

    async def _followup() -> None:
        try:
            await wait_for_ha_timer(self.hass, delay_seconds)
        except asyncio.CancelledError:
            return
        if self._anomaly_followup_due == due_at:
            self._anomaly_followup_task = None
            self._anomaly_followup_due = None
        request_control_cycle(self)

    self._anomaly_followup_due = due_at
    self._anomaly_followup_task = self.task_manager.create_task(
        _followup(), name=f"anomaly_followup_{self.device_name}"
    )


def store_night_setback(
    self: BetterThermostat, before: NightSetbackState, after: NightSetbackState
) -> None:
    """Hand the night setback to the store when what the store keeps changed."""
    if (before.window, before.episodes) == (after.window, after.episodes):
        return
    self.state_mgr.record_night_setback(after)
    self.schedule_save_state()


def _shown_heat_supply(state: KernelState) -> tuple[HeatSupply, SetbackWindow | None]:
    """Return what the "Heat supply" sensor shows of ``state``."""
    return (
        heat_supply(
            state.night_setback,
            supply_missing=state.anomaly.no_heat_delivery.is_visible,
        ),
        state.night_setback.window,
    )


def compute_control_cycle(
    self: BetterThermostat, *, record: bool = True, commit: bool = True
) -> tuple[WorldSnapshot, DesiredState]:
    """Build one consistent observation and decision for a control cycle.

    Records the (snapshot, pre-decide state, desired) tuple in the
    flight recorder — exactly once per cycle. decide() treats its input
    state as immutable; the recorder copies what it stores. Probes (the
    reconciler) pass ``record=False`` to run the same observe-decide
    step without filling the recorder ring, and ``commit=False`` to
    leave the kernel regions (e.g. reachability retry counters)
    untouched — a probe is not a real cycle.
    """
    snapshot = build_snapshot(self)
    pre_state = self.kernel_state
    desired, post_state = decide(snapshot, pre_state)
    if commit:
        self.kernel_state = post_state
        if post_state.anomaly_detection and bool(
            anomaly_gating_codes(post_state.anomaly, snapshot.now_monotonic)
        ):
            self.learning_held = True
        watch_before = self.anomaly_evidence.parasitic_loss_watch
        self.anomaly_evidence.commit_cycle(
            snapshot,
            post_state.anomaly,
            anomaly_detection=post_state.anomaly_detection,
            control_mode=post_state.control_mode.mode,
            learning_held=self.lasting_learning_held,
            heating_blocked_by=desired.heating_blocked_by,
            contact_open=bool(snapshot.window_open)
            or post_state.window.effective_open
            or post_state.door.effective_open,
            addressed_trvs=tuple(desired.trvs),
        )
        _schedule_anomaly_followup(self, snapshot.now_monotonic)
        store_night_setback(self, pre_state.night_setback, post_state.night_setback)
        sync_anomaly_repairs_and_actions(self, snapshot, pre_state, post_state)
        block_changed = desired.heating_blocked_by != self.heating_blocked_by
        publish_heating_blocked_by(self, desired)
        pre_visible = (
            anomaly_visible_codes(pre_state.anomaly)
            if pre_state.anomaly_detection
            else ((), {})
        )
        post_visible = (
            anomaly_visible_codes(post_state.anomaly)
            if post_state.anomaly_detection
            else ((), {})
        )
        if not block_changed and pre_visible != post_visible and self.hass is not None:
            self.async_write_ha_state()
        # The anomaly entities also show the phase of a room-wide anomaly,
        # what the parasitic-loss detector makes of the room and the heat
        # supply. None is an attribute of the thermostat, so a change of
        # them alone is announced.
        if self.hass is not None and (
            watch_before is not self.anomaly_evidence.parasitic_loss_watch
            or _shown_heat_supply(pre_state) != _shown_heat_supply(post_state)
            or pre_state.anomaly.rapid_loss.phase
            is not post_state.anomaly.rapid_loss.phase
            or pre_state.anomaly.parasitic_loss.phase
            is not post_state.anomaly.parasitic_loss.phase
        ):
            announce_learned_state(self.hass, resolve_unique_id(self))
    if record:
        self.flight_recorder.record(snapshot, pre_state, desired)
    return snapshot, desired


def publish_heating_blocked_by(self: BetterThermostat, desired: DesiredState) -> None:
    """Publish the block a decision names, writing the state when it changed.

    The ``heating_blocked_by`` attribute carries the kernel's word for why
    the room is not heated, never one the shell derives from the inputs.
    """
    if desired.heating_blocked_by == self.heating_blocked_by:
        return
    self.heating_blocked_by = desired.heating_blocked_by
    if self.hass is not None:
        self.async_write_ha_state()


def publish_kernel_verdict(self: BetterThermostat) -> None:
    """Ask the kernel about the room as it is now and publish its block.

    For a change of a cascade input that no control cycle follows: the
    devices being released, and valve maintenance starting or ending. Like
    the reconciler's probe it records nothing and commits no region. A
    failure is logged and leaves the attribute on the last decision, so the
    caller's own work goes on.
    """
    try:
        _, desired = compute_control_cycle(self, record=False, commit=False)
        publish_heating_blocked_by(self, desired)
    except Exception:
        _LOGGER.exception(
            "better_thermostat %s: asking the kernel for the heating block failed",
            self.device_name,
        )


def _reconcile_tolerance(self: BetterThermostat, state: State) -> float:
    """Per-device tolerance for the commanded-vs-reported comparison.

    Devices snap a written setpoint onto their own reported grid; a
    snapped value sits at most half a step away from the commanded one.
    The base tolerance covers devices that report no usable step.
    """
    step = convert_to_float(
        str(state.attributes.get("target_temp_step")), self.device_name, "reconcile()"
    )
    if step is None or step <= 0:
        return RECONCILE_TOLERANCE_K
    unit = state_temperature_unit(
        state.attributes, self.hass.config.units.temperature_unit
    )
    # A Kelvin interval equals a Celsius one, so only Fahrenheit scales.
    if unit == UnitOfTemperature.FAHRENHEIT:
        step = step * 5.0 / 9.0
    # Slack against float noise when the difference is exactly half a step.
    return max(RECONCILE_TOLERANCE_K, step / 2.0 + 1e-6)


def _calibration_match_tolerance(self: BetterThermostat, entity_id: str) -> float:
    """Per-device tolerance for the commanded-vs-reported offset comparison.

    A written offset travels to the device as a count of its declared
    step, and the ZHA number platform truncates that count toward zero
    (``int(value / step)``). Float division lands just short of the
    whole number, so a value written as 6.3 arrives as
    ``int(6.3 / 0.1) == 62`` counts and the device reports 6.2: the
    truncated count lands one step nearer zero than the command, in
    either sign. A device whose own grid is one declared step coarser
    lands there too. A report within one step of the command is
    therefore the command or its truncated neighbour, and a report
    further away is a lost write.
    OFFSET_MATCH_TOLERANCE_K is the floor: it covers devices that report
    no usable step and those whose declared step is finer than the grid
    they actually report on.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV whose offset step decides the tolerance

    Returns
    -------
    float
        Tolerance in Kelvin for an offset comparison
    """
    step = convert_to_float(
        str(self.real_trvs[entity_id].local_calibration_step),
        self.device_name,
        "controlling()",
    )
    if step is None or step <= 0:
        return OFFSET_MATCH_TOLERANCE_K
    # Slack against float noise when the difference is exactly one step.
    return max(OFFSET_MATCH_TOLERANCE_K, step + 1e-6)


def _offset_diverges(self: BetterThermostat, trv: Trv) -> bool:
    """Whether the device's calibration offset left the commanded value.

    Compared only once the device has confirmed the last write — an
    in-flight write is the write path's business, not the reconciler's.
    The comparison shares its tolerance with that write path, so what
    the reconciler calls a divergence is what the gate re-asserts.
    """
    if not trv.capabilities().supports_offset_write:
        return False
    if trv.calibration is not CalibrationOutput.LOCAL_BASED:
        # Only the offset calibration commands an offset; any other TRV's
        # offset is the device's own and no control cycle writes to it.
        return False
    if trv.local_temperature_calibration_entity is None:
        # Service-call ecosystems have no readable calibration entity;
        # divergence is only verifiable through one.
        return False
    if trv.calibration_received is not True:
        return False
    state = self.hass.states.get(trv.local_temperature_calibration_entity)
    if not state_is_live(state):
        return False
    if convert_to_float(state.state, self.device_name, "reconcile()") is None:
        return False
    # A reserved value is no offset; the write path reads it as 0 and so
    # does the comparison here.
    reading = published_reading(state)
    reported = offset_from_device(
        self, trv.entity_id, 0.0 if reading is None else reading
    )
    return abs(trv.last_calibration - reported) > _calibration_match_tolerance(
        self, trv.entity_id
    )


class ValveReadback(Enum):
    """What the device's entities say about the valve opening last written."""

    HOLDS = "holds"
    """Every entity the write set reports the written value."""
    DIVERGED = "diverged"
    """An entity reports a value other than the one written."""
    UNCONFIRMED = "unconfirmed"
    """An entity shows only what was sent to it, not what the device holds."""
    UNREADABLE = "unreadable"
    """No entity reports a value the write could be checked against."""


def _valve_readings(
    self: BetterThermostat, trv: Trv, percent: int
) -> Sequence[ValveReading]:
    """Collect the entities the last valve write set, with what each holds.

    A write through a model quirk is read back through the entities that
    quirk names. Any other write is read back through the adopted valve
    entity, provided that entity takes writes: a read-only one reports the
    device's own position, not what was written.
    """
    if trv.last_valve_method == "override":
        readings = valve_readings(self, trv.entity_id, percent)
        if readings is not None:
            return readings
    if not (trv.valve_position_entity and trv.valve_position_writable is True):
        return ()
    state = self.hass.states.get(trv.valve_position_entity)
    if not state_is_live(state):
        return ()
    valve_range = _usable_valve_range(state)
    if valve_range is None:
        return ()
    return (ValveReading(state, valve_entity_value(valve_range, percent)),)


def _usable_valve_range(state: State) -> ValveEntityRange | None:
    """Return the grid a valve entity publishes, or None when it is unusable.

    An entity that publishes no bounds or step has the 0-100 grid with step
    1 the write assumes for it. The range is unusable when a bound or the
    step is not a finite number, or the maximum does not lie above the
    minimum.
    """
    try:
        valve_range = valve_entity_range(state)
    except ValueError:
        return None
    if not all(math.isfinite(value) for value in valve_range):
        return None
    if valve_range.maximum <= valve_range.minimum:
        return None
    return valve_range


def _valve_band(state: State) -> tuple[float, float] | None:
    """How far below and above the value written a valve entity may report.

    ``RECONCILE_VALVE_TOLERANCE_PCT`` of the entity's range either way, and
    at least one step of its grid below: ZHA truncates a number onto its
    grid, so a write can land one step below the value sent. A write is
    always a point of the grid or its clamped maximum, so no device rounds
    it upwards. A step that spans the whole range gets no such allowance:
    one step below would take in every position the entity has. None when
    the entity publishes no usable range.
    """
    valve_range = _usable_valve_range(state)
    if valve_range is None:
        return None
    minimum, maximum, step = valve_range
    span = maximum - minimum
    above = span * RECONCILE_VALVE_TOLERANCE_PCT / 100.0
    if step >= span:
        return above, above
    return max(step, above), above


def _valve_readback(self: BetterThermostat, trv: Trv, percent: int) -> ValveReadback:
    """Compare the valve entities with a written opening.

    A value outside the entity's band around what the write put there is a
    divergence. That holds for an assumed state too: it repeats the last
    command, so a different value means a later command replaced this one.
    An assumed state that matches only repeats the write and confirms
    nothing. An entity without a usable range is not read. The write is
    held only when every entity it set reports its value: one entity that
    cannot be read leaves a write the others match unreadable, since the
    device may never have taken that part of it.
    """
    if not trv.capabilities().supports_valve_write:
        return ValveReadback.UNREADABLE
    verdict = ValveReadback.UNREADABLE
    every_entity_read = True
    for reading in _valve_readings(self, trv, percent):
        state = reading.state
        if not state_is_live(state):
            every_entity_read = False
            continue
        reported = finite_or_none(state.state)
        band = _valve_band(state)
        if reported is None or band is None:
            every_entity_read = False
            continue
        below, above = band
        if not -below <= reported - reading.expected_value <= above:
            return ValveReadback.DIVERGED
        if state_is_assumed(state):
            verdict = ValveReadback.UNCONFIRMED
        elif verdict is ValveReadback.UNREADABLE:
            verdict = ValveReadback.HOLDS
    if verdict is ValveReadback.HOLDS and not every_entity_read:
        return ValveReadback.UNREADABLE
    return verdict


def _valve_diverges(self: BetterThermostat, trv: Trv) -> bool:
    """Whether a valve entity left the commanded percentage.

    Only a divergence counts. An assumed state that matches the command
    stays matched after every rewrite, so treating it as one would queue a
    cycle on every reconcile tick.
    """
    if trv.last_valve_percent is None:
        return False
    return (
        _valve_readback(self, trv, round(trv.last_valve_percent))
        is ValveReadback.DIVERGED
    )


def _valve_repeat_readback(
    self: BetterThermostat, entity_id: str, target_percent: float
) -> ValveReadback | None:
    """Read back a valve write that would repeat the last one.

    None when there is nothing to repeat: no write went out yet, or the
    (int-rounded) target differs from the last commanded percentage.
    Otherwise the verdict on the last write: HOLDS and UNREADABLE need no
    write, a diverged entity and one whose state is only assumed take it
    again. A closed valve the device reports open again has diverged too:
    the reported position is a fraction or a percentage depending on the
    device, and any value above zero is open on either scale. One close
    answers one report; the cached position stays open until the device
    reports again.
    """
    trv = self.real_trvs[entity_id]
    if trv.last_valve_percent is None:
        return None
    last_percent = round(trv.last_valve_percent)
    if last_percent != round(target_percent):
        return None
    if (
        last_percent == 0
        and trv.valve_position is not None
        and trv.valve_position > 0
        and not trv.valve_report_answered
    ):
        return ValveReadback.DIVERGED
    return _valve_readback(self, trv, last_percent)


def _valve_keepalive_due(
    self: BetterThermostat, trv: Trv, hvac_mode: HvacMode | None
) -> bool:
    """Whether a valve demand has to be written again before the device forgets it.

    Only a TRV whose quirk declares a keepalive interval is written again,
    and only while it is driven by its valve. ``hvac_mode`` is the kernel's
    intended mode for the TRV: a closed valve is kept alive unless that
    mode is OFF, since a head left to its own controller below its setpoint
    opens again, and left as it is under an OFF intent, which commands no
    heating. The
    interval counts from the last valve write a channel took, so any such
    write in between, a changed opening or a repeat the readback asked for,
    starts it afresh, and a refused write leaves the keepalive due for the
    retry that follows it.
    """
    quirks: object = trv.model_quirks
    if not isinstance(quirks, ValveKeepaliveQuirk):
        return False
    if (
        configured_calibration_output(trv.advanced)
        != CalibrationOutput.DIRECT_VALVE_BASED
    ):
        return False
    if trv.last_valve_percent is None or (
        round(trv.last_valve_percent) <= 0 and hvac_mode == HvacMode.OFF
    ):
        return False
    last_write = trv.last_valve_written_monotonic
    if last_write is None:
        return False
    return (
        self.clock.monotonic() - last_write >= quirks.VALVE_KEEPALIVE_INTERVAL_SECONDS
    )


def _valve_keepalive_pending(self: BetterThermostat, desired: DesiredState) -> bool:
    """Whether a TRV the intent commands is due a valve keepalive.

    The intent leaves out a TRV that is unreachable or released, so neither
    queues a cycle that would write nothing to it.
    """
    return any(
        (trv := self.real_trvs.get(entity_id)) is not None
        and _valve_keepalive_due(self, trv, intent.hvac_mode)
        for entity_id, intent in desired.trvs.items()
    )


def desired_diverges(
    self: BetterThermostat, snapshot: WorldSnapshot, desired: DesiredState
) -> bool:
    """Whether any device's reported state diverges from the intent.

    Compares each TRV's commanded setpoint with the device-reported target
    and the intended mode with the device-reported mode, and the cooler's
    reported mode with the mode the cooling channel decided on; a lost write
    shows up here and the next control cycle re-sends it.
    """
    # A cooler that is also a released TRV reports what the user set.
    if (
        self.cooler_entity_id is not None
        and not device_released(self, self.cooler_entity_id)
        and cooler_mode_diverges(self, self.hass.states.get(self.cooler_entity_id))
    ):
        return True
    for entity_id, intent in desired.trvs.items():
        trv = self.real_trvs.get(entity_id)
        if trv is None:
            continue
        state = self.hass.states.get(entity_id)
        if not state_is_live(state):
            continue
        if cooling_owns_dual_role_device(self, entity_id):
            # The cooling channel drives this device, so the mode and setpoint
            # it reports are that channel's write and not a heating write that
            # went missing. The heating intent it would be compared against is
            # one no control cycle applies while the handover stands, so the
            # divergence would be permanent and the tick would queue a cycle
            # for the whole length of every cooling period.
            continue

        if trv.uses_valve_only_control:
            if _valve_diverges(self, trv):
                return True
            continue

        if intent.hvac_mode is not None:
            if intent.hvac_mode == HVACMode.OFF or _heating_rests_dual_role_device(
                self, entity_id
            ):
                # A device that cannot switch off converges on its min
                # temperature instead; the setpoint comparison below covers it.
                if not _no_off_system_mode(trv) and state.state not in (
                    HVACMode.OFF,
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                ):
                    return True
                # A device carrying both roles that holds OFF has converged:
                # the setpoint it holds may be the one the cooling channel
                # wrote, and a cycle that keeps it off writes neither a
                # setpoint nor an offset, so comparing them with the heating
                # channel's last command would queue a cycle on every tick.
                if (
                    state.state == HVACMode.OFF
                    and not _no_off_system_mode(trv)
                    and entity_id == dual_role_entity_id(self)
                ):
                    if _valve_diverges(self, trv):
                        return True
                    continue
            elif state.state == HVACMode.OFF:
                return True

        reported_target = attr_to_celsius(
            self, state, "temperature", None, "reconcile()"
        )
        commanded = trv.commanded_setpoint
        if (
            commanded is not None
            and reported_target is not None
            and abs(float(commanded) - float(reported_target))
            > _reconcile_tolerance(self, state)
        ):
            return True

        if _offset_diverges(self, trv) or _valve_diverges(self, trv):
            return True
    return False


def _report_overrunning_cycle(self: BetterThermostat) -> None:
    """Log a control cycle that has run for longer than ``WATCHDOG_MAX_AGE_S``.

    The cycle holds the inbound handler and the reconciler off for as long as
    it runs, so one that never ends stops the room's control without either
    of them noticing. Valve maintenance holds them off as well, on purpose,
    and is not a cycle.
    """
    started = self.control_cycle_started_monotonic
    if (
        started is None
        or self.in_maintenance
        or not control_loop_stalled(started, self.clock.monotonic())
    ):
        return
    self.control_cycle_started_monotonic = None
    _LOGGER.error(
        "better_thermostat %s: control watchdog: a control cycle has been "
        "running for more than %.0f minutes; the room's devices get no "
        "updates until it ends",
        self.device_name,
        WATCHDOG_MAX_AGE_S / 60.0,
    )


async def reconcile_tick(self: BetterThermostat, now: datetime | None = None) -> None:
    """Periodic reconciliation: re-converge devices onto the intent.

    Builds a snapshot, asks the kernel for the desired state, and
    enqueues one control cycle when any device diverges — the general
    mechanism that heals lost writes. A device that holds the intent gets
    a cycle too when its valve keepalive is due, since it would otherwise
    drop the valve demand it holds.

    The control watchdog is read here too. A divergence behind a loop that
    has not completed a cycle for ``WATCHDOG_MAX_AGE_S`` is the silent hang
    it exists for and is logged as an error. A room whose devices hold the
    intent has nothing for a cycle to do, however long ago the last one
    ran, so a quiet loop is not reported. A cycle that is still running
    ``WATCHDOG_MAX_AGE_S`` after it began is the other form of that hang,
    and is logged as an error once.
    """
    if self.startup_running:
        return
    if self.ignore_states:
        _report_overrunning_cycle(self)
        return
    if self.kernel_state.maintenance.is_blocking(self.clock.monotonic()):
        return
    try:
        snapshot, desired = compute_control_cycle(self, record=False, commit=False)
        if desired.devices_released:
            # A released device diverges by design; it is the user's.
            return
        desired = safety_clamp(desired, snapshot)
        if not desired_diverges(self, snapshot, desired):
            if _valve_keepalive_pending(self, desired):
                _LOGGER.debug(
                    "better_thermostat %s: reconcile: valve keepalive due, "
                    "queueing a control cycle",
                    self.device_name,
                )
                request_control_cycle(self)
            return
        if control_loop_stalled(
            self.kernel_state.last_control_monotonic, self.clock.monotonic()
        ):
            _LOGGER.error(
                "better_thermostat %s: control watchdog: device state diverged "
                "and no control cycle for more than %.0f minutes, forcing one",
                self.device_name,
                WATCHDOG_MAX_AGE_S / 60.0,
            )
        else:
            _LOGGER.debug(
                "better_thermostat %s: reconcile: device state diverged, "
                "queueing a control cycle",
                self.device_name,
            )
        request_control_cycle(self)
    except Exception:
        _LOGGER.exception(
            "better_thermostat %s: reconcile tick failed", self.device_name
        )


def _through_safety_hull(
    snapshot: WorldSnapshot,
    entity_id: str,
    *,
    setpoint: float | None = None,
    valve_percent: float | None = None,
    calibration_offset: float | None = None,
) -> TrvDesired:
    """Run one intent through the safety hull at the command boundary."""
    desired = DesiredState(
        trvs={
            entity_id: TrvDesired(
                entity_id=entity_id,
                setpoint=setpoint,
                valve_percent=valve_percent,
                calibration_offset=calibration_offset,
            )
        }
    )
    return safety_clamp(desired, snapshot).trvs[entity_id]


class TaskManager:
    """Manages background asyncio tasks with automatic cleanup.

    Tracks created tasks and automatically removes them from the set when they complete.
    The entity cancels what is still running when it is removed; from then on
    the manager starts nothing.
    """

    def __init__(self, hass: HomeAssistant | None = None) -> None:
        """Initialize the task manager with an empty task set."""
        self.tasks: set[asyncio.Task[object]] = set()
        self.hass = hass
        self.closed = False

    def create_task[T](
        self, coro: Coroutine[Any, Any, T], name: str | None = None
    ) -> asyncio.Task[T] | None:
        """Create and track an asyncio task with automatic cleanup on completion.

        Parameters
        ----------
        coro : Coroutine
            The coroutine to execute as a task
        name : str, optional
            A descriptive name for the background task

        Returns
        -------
        asyncio.Task or None
            The created task, or None once the manager is closed
        """
        if self.closed:
            coro.close()
            return None
        if self.hass is not None:
            task = self.hass.async_create_background_task(
                coro, name=name or "bt_task_manager_task"
            )
        else:
            task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def cancel_all(self) -> list[asyncio.Task[object]]:
        """Cancel every tracked task and close the manager to new ones.

        Returns
        -------
        list[asyncio.Task]
            The cancelled tasks, for the caller to await
        """
        self.closed = True
        tasks = list(self.tasks)
        self.tasks.clear()
        for task in tasks:
            task.cancel()
        return tasks


class _UserIntent(NamedTuple):
    """The room targets a user sets."""

    heat_target_temperature: float
    cool_target_temperature: float | None
    hvac_mode: HVACMode | None
    target_offset: float


@dataclass
class _FailedCycleRun:
    """Consecutive control cycles that failed while the user's targets stood.

    ``intent`` is the room targets the user had set at the time and the whole
    of what tells one run from the next. ``failing`` holds the TRVs that
    failed during the run and ``reported`` the failures already logged with
    their traceback, as the TRV and the kind of error,
    ``wait_seconds`` the pause the run has reached, ``started_at`` when its first
    failure happened, ``warned_at`` when a failure at the ceiling was last
    reported as a warning and ``retry`` the pending re-queue.

    A TRV that starts failing during a run joins it and inherits its pause,
    up to the ceiling, for the retry of its own write. The five-minute
    reconcile tick queues a cycle for a device that does not hold what it
    was sent anyway, so that write is not held back any longer than the
    periodic ticks already space it.
    """

    intent: _UserIntent
    failing: frozenset[str]
    reported: frozenset[tuple[str, str]]
    count: int
    wait_seconds: float
    started_at: float
    warned_at: float | None
    retry: asyncio.Task[None]


def _user_intent(self: BetterThermostat) -> _UserIntent:
    """Return the room targets a user sets, as the failure pacing compares them."""
    return _UserIntent(
        heat_target_temperature=self.heat_target_temperature,
        cool_target_temperature=self.cool_target_temperature,
        hvac_mode=self.bt_hvac_mode,
        target_offset=target_offset_of(self),
    )


async def _requeue_failed_cycle(
    self: BetterThermostat, delay_seconds: float, origin: Context | None
) -> None:
    """Request a control cycle once a failed cycle's pause has passed.

    The retry answers the cause of the cycle that failed, ``origin``.
    """
    await wait_for_ha_timer(self.hass, delay_seconds)
    request_control_cycle(self, origin=origin)


def _controlled_cleanly(
    self: BetterThermostat,
    entity_id: str,
    dispatched: list[str],
    desired: DesiredState | None,
) -> bool:
    """Return whether a clean cycle controlled this TRV rather than skipping it.

    A cycle leaves out a TRV the cooling channel drives and skips one its
    decision did not address, and either way reports nothing wrong without
    having written to it. The decision addresses a TRV the snapshot reads as
    available, which includes one whose quirk runs it while it reports
    unknown, and during a heating boost every TRV. Without a shared decision
    each TRV decided on a snapshot of its own, and the TRV counts as
    controlled when its state reads as available.
    """
    if entity_id not in dispatched:
        return False
    state = self.hass.states.get(entity_id)
    if state is None:
        return False
    if desired is not None:
        return entity_id in desired.trvs
    return not trv_report_is_unreadable(self, entity_id, state)


def _pace_failed_cycle(
    self: BetterThermostat,
    run: _FailedCycleRun | None,
    failures: list[tuple[str, BaseException | bool]],
    dispatched: list[str],
    desired: DesiredState | None,
    retried: bool,
) -> _FailedCycleRun | None:
    """Report a cycle's failures and schedule its retry; return the run.

    A cycle that fails while the user's targets stand continues the run and
    doubles the pause, up to its ceiling, whichever TRV failed and whatever
    its error said: a refusal that numbers its messages, a payload the
    calibration moves between cycles and devices failing in turn are all
    still the same run. A failure after the user set new targets starts a
    run at the base pause. The retry is a task of its own, so the queue goes
    on serving requests while it waits: a new target reaches the devices at
    once. Each TRV and kind of error is logged with its traceback the first
    time it fails in a run, and in a single line after that.

    A clean cycle ends the run once the retry has fired and it controlled
    every TRV that failed in the run, or once the user has set new targets.
    A clean cycle that started before the retry fired, one the write budget
    deferred for instance, never tried the refused write again and keeps the
    run, even when the retry fires while it runs, and so does one whose
    decision left a failing TRV unaddressed or left it to the cooling
    channel. ``desired`` is the decision the cycle ran on, None when the
    cycle had no shared one. ``retried`` tells whether the run's retry had
    fired when the cycle started.
    """
    if not failures:
        if run is None:
            return None
        if run.intent == _user_intent(self) and (
            not retried
            or not all(
                _controlled_cleanly(self, entity_id, dispatched, desired)
                for entity_id in run.failing
            )
        ):
            return run
        run.retry.cancel()
        return None

    intent = _user_intent(self)
    now = self.clock.monotonic()
    if run is not None and run.intent == intent:
        count = run.count + 1
        wait_seconds = min(run.wait_seconds * 2, FAILED_CYCLE_BACKOFF_MAX_S)
        reported = run.reported
        failing = run.failing | {entity_id for entity_id, _ in failures}
        started_at = run.started_at
        warned_at = run.warned_at
    else:
        count = 1
        wait_seconds = FAILED_CYCLE_BACKOFF_S
        reported = frozenset()
        failing = frozenset(entity_id for entity_id, _ in failures)
        started_at = now
        warned_at = None
    # At the ceiling the run is reported hourly; below it every failure is.
    at_ceiling = wait_seconds >= FAILED_CYCLE_BACKOFF_MAX_S
    warn_again = not at_ceiling or (
        warned_at is None or now - warned_at >= FAILED_CYCLE_WARNING_INTERVAL_S
    )
    if run is not None:
        run.retry.cancel()

    # A retry inside the setpoint's write-budget window writes nothing, so
    # it is not due before the refused setpoint could go out again.
    delay_seconds = max(
        [wait_seconds]
        + [_budget_remaining(self, entity_id, "setpoint") for entity_id, _ in failures]
    )
    for entity_id, outcome in failures:
        if not isinstance(outcome, BaseException):
            continue
        kind = (entity_id, type(outcome).__name__)
        if kind not in reported:
            reported = reported | {kind}
            _LOGGER.error(
                "better_thermostat %s: ERROR controlling TRV %s: %s",
                self.device_name,
                entity_id,
                outcome,
                exc_info=outcome,
            )
        elif not at_ceiling:
            _LOGGER.warning(
                "better_thermostat %s: controlling TRV %s failed again (%d cycles "
                "in a row): %s; retrying in %.0f s",
                self.device_name,
                entity_id,
                count,
                outcome,
                delay_seconds,
            )
        else:
            _LOGGER.log(
                logging.WARNING if warn_again else logging.DEBUG,
                "better_thermostat %s: controlling TRV %s still failing after %d "
                "cycles in %.0f min: %s; retrying every %.0f s",
                self.device_name,
                entity_id,
                count,
                (now - started_at) / 60.0,
                outcome,
                delay_seconds,
            )
    if at_ceiling and warn_again:
        warned_at = now
    retry = asyncio.create_task(
        _requeue_failed_cycle(
            self, delay_seconds, self.command_contexts.cause_of(self.context)
        ),
        name=f"bt_failed_cycle_retry_{self.device_name}",
    )
    return _FailedCycleRun(
        intent, failing, reported, count, wait_seconds, started_at, warned_at, retry
    )


def advance_hvac_action(self: BetterThermostat) -> None:
    """Recompute the heating action and commit its hysteresis state.

    The heating action and the hysteresis band behind it advance once per
    control cycle. Every dispatched device advances them, and a cycle that
    dispatches none advances them itself, so the band never rests on the state
    an earlier cycle left it in. The recompute is non-critical: a cycle that
    cannot take it goes on to the device writes rather than failing, so the
    traceback is the only trace a band that stops advancing leaves behind.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    """
    try:
        self.old_attr_hvac_action = self.attr_hvac_action
        result = self._compute_hvac_action_pure()
        self._commit_hvac_action(result)
        self.attr_hvac_action = result.action
    except Exception:
        _LOGGER.debug(
            "better_thermostat %s: hvac action recompute failed (non critical)",
            self.device_name,
            exc_info=True,
        )


def refresh_cached_trv_modes(self: BetterThermostat) -> None:
    """Settle every TRV's mode cache on what the handler has yet to read.

    ``Trv.hvac_mode`` holds the raw state string a device publishes, and the
    inbound event handler is its only other writer. That handler stands down
    for the whole length of a control cycle, and a cycle runs for seconds
    while the adapters wait for their writes to be confirmed. The caller runs
    this at the end of the cycle, before it releases ``ignore_states``.

    A device reporting the mode Better Thermostat last commanded it into is
    cached as holding it. A device reporting any other mode was changed at
    the device while nobody listened, or has not yet taken the command. The
    handler tells the two apart, and it only looks at a report whose mode
    differs from the cache, so the cache is set to the commanded mode: the
    device's next report then reaches the handler as the change it is, and
    the handler's guards decide whether the room follows it. Caching the
    reported mode instead would make that report read as no change, and the
    next cycle would drive the device back out of a mode the user chose.

    The mode of the Better Thermostat entity does not move here: a mode
    reported while the handler was standing down is read as user intent on
    the device's next report, not from a report nobody read.

    A device that says nothing, one that is unavailable or unknown, and one
    under a child lock keep the cache they have, which is how the event
    handler reads all three.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    """
    for entity_id, trv in self.real_trvs.items():
        state = self.hass.states.get(entity_id)
        if state is None or state.state in UNAVAILABLE_OR_UNKNOWN_STATES:
            continue
        if advanced_flag(trv.advanced, CONF_CHILD_LOCK):
            continue
        # A released TRV was commanded nothing, and its cache keeps the mode
        # it reports.
        if device_released(self, entity_id):
            continue
        _settled_mode = state.state
        if trv.last_hvac_mode is not None and state.state != trv.last_hvac_mode:
            _settled_mode = trv.last_hvac_mode
        if trv.hvac_mode == _settled_mode:
            continue
        _LOGGER.debug(
            "better_thermostat %s: TRV %s reports %s while its cached mode is "
            "%s, caching %s",
            self.device_name,
            entity_id,
            state.state,
            trv.hvac_mode,
            _settled_mode,
        )
        trv.hvac_mode = _settled_mode


async def read_reports_held_during_cycle(self: BetterThermostat) -> None:
    """Read what every TRV reported while the cycle held the handler off.

    A setpoint turned at the device inside a cycle is otherwise read on the
    device's next report, and a cycle that starts before that report, such
    as the reconciler's, writes over the turn before anyone has read it. The
    caller runs this right after it releases ``ignore_states`` and before it
    takes the next cycle, so each TRV that reported meanwhile has its current
    state read by the inbound handler as a report of its own. That report
    replaces the state the first held report replaced, so a device that came
    back from ``unavailable`` inside the cycle is read as a return, the way
    the handler reads it outside a cycle, and not as a setpoint turned at the
    device.

    The mode such a state carries is read the same way, unless a mode
    command to the device is still unconfirmed. The handler declines a mode
    then, and reading it would take it into the cache and let the report
    that could adopt it once the command is settled pass as no change; it is
    left to the device's next report, the way ``refresh_cached_trv_modes``
    settled it. A device that is unavailable has nothing to read, and so has
    one reporting ``unknown`` unless its model reads that as operating, the
    way the handler reads it.

    The setpoint such a state carries is judged against the mode the device
    was cached in before the held report, not the mode
    ``refresh_cached_trv_modes`` settled since, so a head switched on inside
    the cycle does not bring a setpoint turned while it was off, as it does
    not outside a cycle.

    A control cycle is requested only when the report moved what the next
    cycle acts on: the room's targets or mode, the setpoint or mode the
    device is known to hold, or the internal temperature it reported while
    the cycle ran. A turn the room adopts at a target it already had moves
    only the setpoint the device holds, and the cycle is what writes the
    device's own share of that target back over the turn.
    The handler takes that reading as it arrives, as it does outside a cycle,
    unless it came too soon after the previous one; such a reading is taken
    here once that interval has passed, and asks for a cycle all the same. A
    head switched on inside the cycle asks for one as well, as its mode
    change does outside a cycle: the cache already holds the commanded mode,
    so the report moves nothing, yet the setpoint it was not adopted for
    has to be driven back to the room target. A device answering inside
    every cycle with a report that carries nothing new would otherwise keep
    one cycle following the next.

    A setpoint turned while the device was on is read on its own first when
    the state read here hides it: a device switched off after the turn
    refuses any setpoint, and a device that came back after it is judged
    against the state it came back from. Outside a cycle the handler has
    read the turn before either report arrives.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    """
    for entity_id, trv in list(self.real_trvs.items()):
        trv.switched_on_during_cycle = False
        unread = trv.unread_report
        if unread is None:
            continue
        trv.unread_report = None
        previous = unread.state_before
        prior_hvac_mode = unread.hvac_mode_before
        temperature_moved = trv.temperature_moved_while_held
        trv.temperature_moved_while_held = False
        held_turn = trv.held_turn
        trv.held_turn = None
        state = self.hass.states.get(entity_id)
        # Both reports below are read as of this state, so a release or a
        # take-back while the first is read makes the second a report that
        # crossed it.
        handovers = trv.handovers
        if trv_report_is_unreadable(self, entity_id, state):
            continue
        held_report = Event(
            EVENT_STATE_CHANGED,
            EventStateChangedData(
                entity_id=entity_id, old_state=previous, new_state=state
            ),
            context=Context(),
        )
        acted_on_before = _held_report_control_inputs(self, trv)
        turn_hidden = held_turn is not None and _turn_hidden_by_later_report(
            self, trv, previous, state
        )
        woke_with = trv.wake_up_setpoint
        echo = trv.held_echo
        shows_held_turn = not turn_hidden and _state_shows_held_turn(
            self, held_turn, state
        )
        # A state that still shows the held turn moves the target for the
        # turn, whatever report replaced it since.
        last_report_context = state.context if state is not None else None
        report_context = (
            held_turn[1].context
            if shows_held_turn and held_turn is not None
            else last_report_context
        )
        try:
            if held_turn is not None and turn_hidden:
                turned_from, turned_to = held_turn
                await trigger_trv_change(
                    self,
                    Event(
                        EVENT_STATE_CHANGED,
                        EventStateChangedData(
                            entity_id=entity_id,
                            old_state=turned_from,
                            new_state=turned_to,
                        ),
                        context=Context(),
                    ),
                    mode_settled=True,
                    request_cycle=False,
                    prior_hvac_mode=turned_from.state,
                    earlier_turn=True,
                    handovers=handovers,
                    report_context=turned_to.context,
                )
                # Adopting the turn forgets the setpoint the device woke with
                # and the held echo, one of which the state read next can show.
                trv.wake_up_setpoint = woke_with
                trv.held_echo = echo
            await trigger_trv_change(
                self,
                held_report,
                mode_settled=trv.system_mode_received is False,
                request_cycle=False,
                prior_hvac_mode=prior_hvac_mode,
                earlier_turn=shows_held_turn,
                handovers=handovers,
                held_state=unread.held_state,
                report_context=report_context,
            )
        except Exception:
            _LOGGER.exception(
                "better_thermostat %s: reading the report TRV %s sent during the "
                "cycle failed",
                self.device_name,
                entity_id,
            )
            continue
        # What a released TRV reports moves nothing a cycle acts on.
        if device_released(self, entity_id):
            continue
        switched_on = (
            prior_hvac_mode == HVACMode.OFF
            and state is not None
            and state.state != HVACMode.OFF
        )
        inputs_moved = _held_report_control_inputs(self, trv) != acted_on_before
        locked_device_moved = _locked_device_moved(self, entity_id, trv, state)
        if (
            temperature_moved
            or switched_on
            or inputs_moved
            or locked_device_moved
            or _holds_superseded_setpoint(self, trv, state)
        ):
            # The cycle answers what moved its inputs: the held turn where
            # the state read above still showed it, so a later report that
            # repeats the turn's values does not take the cycle from the
            # turn's cause. A cycle only the last report asks for, with a
            # new reading or a device switched on, answers that report.
            # A turn reported under BT's own context is the device's and
            # names no cause, whether the room takes it or the lock keeps it
            # out.
            origin = report_context if inputs_moved else last_report_context
            if (inputs_moved or locked_device_moved) and is_own_context(self, origin):
                origin = None
            request_control_cycle(self, origin=origin)
    for trv in self.real_trvs.values():
        # A report held while these were read brought its own.
        if trv.unread_report is None:
            trv.held_echo = None


def _state_shows_held_turn(
    self: BetterThermostat, held_turn: tuple[State, State] | None, state: State | None
) -> bool:
    """Return whether the state read at cycle end still shows a held turn.

    The turn was no copy of a neighbour's write when it arrived. A write BT
    sends a neighbour later in the cycle can land on the same value, so the
    state that still shows the turn is read as the turn, not as a copy.
    """
    if held_turn is None:
        return False
    shown = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "read_reports_held_during_cycle()"
    )
    turned_to = read_setpoint_celsius(
        self, held_turn[1], TRV_SETPOINT_KEYS, "read_reports_held_during_cycle()"
    )
    return shown is not None and shown == turned_to


def _turn_hidden_by_later_report(
    self: BetterThermostat, trv: Trv, previous: State | None, state: State | None
) -> bool:
    """Return whether the state read at cycle end hides a turn held before it.

    A device switched off after the turn reports a mode that refuses any
    setpoint, and a device that came back inside the cycle is judged against
    the state it came back from, which carries no setpoint. A device that
    woke up after the turn shows the setpoint it wakes with instead, and one
    that sent a late echo shows a setpoint it held before. In each case the
    state read at the end of the cycle no longer shows the turn as one.
    """
    if state is not None and state.state == HVACMode.OFF:
        return True
    shown = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "read_reports_held_during_cycle()"
    )
    if trv.shows_wake_up_setpoint(shown):
        return True
    if shown is not None and shown == trv.held_echo:
        return True
    return (
        read_setpoint_celsius(
            self, previous, TRV_SETPOINT_KEYS, "read_reports_held_during_cycle()"
        )
        is None
    )


def _locked_device_moved(
    self: BetterThermostat, entity_id: str, trv: Trv, state: State | None
) -> bool:
    """Return whether a child-locked TRV holds a setpoint or mode it was not sent.

    The lock keeps a press at the device from being adopted, so it moves no
    control input, and the cycle that turns the device back has to be asked
    for by what the device holds. A mode command still waiting for its
    confirmation is left to its watchdog, since the report can lag it; a
    setpoint report that lags a write shows a value the device was sent
    before.

    The mode is held against the command of the channel that drives the
    device: while the cooling channel owns a device that carries both roles,
    that is the mode the cooler last sent, not the heating channel's. A device
    reporting ``unknown`` names no mode, which is how a model that reads
    ``unknown`` as operating reports, so only its setpoint is compared.
    """
    if state is None or not advanced_flag(trv.advanced, CONF_CHILD_LOCK):
        return False
    if state.state != STATE_UNKNOWN:
        if cooling_owns_dual_role_device(self, entity_id):
            commanded_mode = (
                cooler_send_cache(self).get("hvac_mode", _NOTHING_SENT).value
            )
        elif trv.system_mode_received:
            commanded_mode = trv.last_hvac_mode
        else:
            commanded_mode = None
        if commanded_mode is not None and state.state != commanded_mode:
            return True
    reported = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "read_reports_held_during_cycle()"
    )
    step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    known = [
        trv.commanded_setpoint,
        trv.confirmed_setpoint,
        *trv.echo_setpoint_values(),
        *trv.superseded_setpoint_values(self.clock.monotonic()),
    ]
    if entity_id == dual_role_entity_id(self):
        # The cooling channel's writes as the device holds them, on the grid
        # the cooling channel sends on, the way the inbound handler compares
        # them.
        known += cooling_writes_as_held(self, state)
    known_values = [value for value in known if value is not None]
    if reported is None or not known_values:
        return False
    window = setpoint_echo_window(step)
    return all(abs(reported - value) >= window for value in known_values)


def _holds_superseded_setpoint(
    self: BetterThermostat, trv: Trv, state: State | None
) -> bool:
    """Return whether a TRV reports a setpoint a confirmation replaced.

    Such a report is no press and moves no control input, so the cycle that
    writes the command back has to be asked for by what the device holds.
    """
    reported = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "read_reports_held_during_cycle()"
    )
    if reported is None:
        return False
    step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    return trv.holds_superseded_setpoint(
        reported, setpoint_echo_window(step), self.clock.monotonic()
    )


def _held_report_control_inputs(self: BetterThermostat, trv: Trv) -> tuple[object, ...]:
    """Return what a report read at cycle end can move that a cycle acts on."""
    return (
        self.heat_target_temperature,
        target_offset_of(self),
        self.cool_target_temperature,
        self.bt_hvac_mode,
        trv.hvac_mode,
        trv.confirmed_setpoint,
        last_sent_cooler_temperature(self),
        trv.current_temperature,
    )


def _end_offset_at_limit_runs(
    self: BetterThermostat, entity_ids: Iterable[str]
) -> None:
    """End the run of cycles with the offset at its limit for these TRVs.

    The run has to be unbroken, so a TRV that a paused queue or a cycle
    leaves out starts it afresh with its next control cycle. A report the
    run raised stands until a cycle takes it back.
    """
    for entity_id in entity_ids:
        trv = self.real_trvs.get(entity_id)
        if trv is not None:
            trv.calibration_offset_at_limit = None


def _maintenance_hold_left_seconds(self: BetterThermostat) -> float | None:
    """Return the seconds until a blocking maintenance stops holding, or None.

    A run older than the maximum runtime stops blocking with no state
    change, so the held loop needs that instant as its deadline. A run past
    it holds nothing: a loop still held then waits for the next change of
    a hold.
    """
    maintenance = self.kernel_state.maintenance
    now = self.clock.monotonic()
    if not isinstance(maintenance, MaintenanceRunning) or not maintenance.is_blocking(
        now, MAX_RUN_S
    ):
        return None
    return MAX_RUN_S - (now - maintenance.running_since)


async def _wait_for_hold_change(self: BetterThermostat) -> None:
    """Wait until a hold on the control loop may have lifted.

    Every change of ``ignore_states`` and of the kernel's regions sets the
    event. A running maintenance also lifts at its maximum runtime.
    """
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(_maintenance_hold_left_seconds(self)):
            await self.control_hold_changed.wait()


async def control_queue(self: BetterThermostat) -> None:
    """Process control commands from the queue and coordinate TRV control.

    This async task runs continuously, processing control requests from the
    control_queue_task queue. It calculates heating power once per cycle,
    then controls all TRVs in parallel using asyncio.gather(). Cooler control
    is executed separately if a cooler entity is configured.

    The queue pauses during maintenance mode or when ignore_states is True.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance

    Returns
    -------
    None
        This function runs indefinitely in an asyncio task
    """
    failed_run: _FailedCycleRun | None = None
    try:
        while True:
            self.control_hold_changed.clear()
            if self.in_maintenance or self.ignore_states or self.startup_running:
                _end_offset_at_limit_runs(self, self.real_trvs)
                await _wait_for_hold_change(self)
                continue
            else:
                await self.control_queue_task.get()
                retried = failed_run is None or failed_run.retry.done()
                try:
                    self.ignore_states = True
                    self.context = self.command_contexts.open()
                    self.control_cycle_started_monotonic = self.clock.monotonic()
                    pause_changes_before_learners = self.learning_pause_changes

                    # One observation and decision for the whole cycle;
                    # on failure each TRV falls back to its own cycle.
                    cycle = None
                    try:
                        cycle = compute_control_cycle(self)
                    except Exception:
                        _LOGGER.exception(
                            "better_thermostat %s: ERROR computing control cycle",
                            self.device_name,
                        )

                    # Calculate heating power once per cycle
                    try:
                        await self.calculate_heating_power()
                    except Exception:
                        _LOGGER.exception(
                            "better_thermostat %s: ERROR calculating heating power",
                            self.device_name,
                        )

                    # Calculate heat loss once per cycle (idle cooling)
                    try:
                        await self.calculate_heat_loss()
                    except Exception:
                        _LOGGER.exception(
                            "better_thermostat %s: ERROR calculating heat loss",
                            self.device_name,
                        )

                    # Released devices are the user's: the cycle sends
                    # neither the cooler nor any TRV a command. Without a
                    # decision the room's own flag says the same. The
                    # room's own heating action still advances, as in a
                    # cycle that dispatches no device, and the decision
                    # counts as a completed cycle.
                    _released = (
                        cycle[1].devices_released
                        if cycle is not None
                        else self.devices_released
                    )
                    if _released:
                        advance_hvac_action(self)
                        _stamp_heartbeat(self)

                    # Handle cooler logic once per cycle, on the same
                    # observation the TRVs are controlled with. A cooler
                    # that is also a TRV still awaiting its initialisation
                    # joins the cycles only once that is done, like the
                    # heating channel.
                    _cooler_pass_completed = False
                    _cooler_trv = (
                        self.real_trvs.get(self.cooler_entity_id)
                        if self.cooler_entity_id is not None
                        else None
                    )
                    if self.cooler_entity_id is not None and not (
                        _released
                        or device_released(self, self.cooler_entity_id)
                        or (
                            _cooler_trv is not None
                            and _cooler_trv.awaiting_initialization
                        )
                    ):
                        try:
                            await control_cooler(
                                self, cycle[0] if cycle is not None else None
                            )
                        except Exception:
                            _LOGGER.exception(
                                "better_thermostat %s: ERROR controlling cooler",
                                self.device_name,
                            )
                        else:
                            _cooler_pass_completed = True

                    # Create tasks for all TRVs to run in parallel. A device
                    # that carries both roles takes one mode and one setpoint,
                    # so the heating channel stands down for the cycles the
                    # cooling channel drives it. A cooling pass that raised left
                    # no decision to read, and the permissive default is the
                    # heating channel keeping the device.
                    _shared_entity_id = dual_role_entity_id(self)
                    _cooling_owns_shared = (
                        _shared_entity_id is not None
                        and _cooler_pass_completed
                        and cooling_owns_dual_role_device(self, _shared_entity_id)
                    )
                    tasks = []
                    controlled_trvs = []
                    for trv in [] if _released else self.real_trvs.keys():
                        if device_released(self, trv):
                            # The user has this TRV: not commanded, and
                            # not missing either.
                            continue
                        if _cooling_owns_shared and trv == _shared_entity_id:
                            _LOGGER.debug(
                                "better_thermostat %s: %s is driven by the cooling "
                                "channel this cycle, leaving the heating channel out",
                                self.device_name,
                                trv,
                            )
                            continue
                        controlled_trvs.append(trv)
                        tasks.append(control_trv(self, trv, cycle=cycle))

                    _end_offset_at_limit_runs(
                        self,
                        [trv for trv in self.real_trvs if trv not in controlled_trvs],
                    )

                    if not tasks and not _released:
                        # The heating action and its hysteresis are advanced
                        # inside control_trv, so a cycle that leaves every
                        # TRV out, to the cooling channel or to the user,
                        # advances them here instead of leaving the band on
                        # the state the previous cycle left.
                        advance_hvac_action(self)
                        # Leaving the room's TRVs alone is a deliberate
                        # decision and the cycle reached it, so it counts as
                        # one: without the stamp the control watchdog would
                        # read every cooling run or release longer than its
                        # window as a hung loop.
                        _stamp_heartbeat(self)

                    # Run all TRV controls in parallel
                    results = await asyncio.gather(*tasks, return_exceptions=True)

                    # Every learner has run on this cycle; a pause or a
                    # release that ended before it is over for the next
                    # one. One that changed while the cycle ran stays
                    # held: its learners ran before the change, so the
                    # next cycle is the first to hold after it.
                    if self.learning_pause_changes == pause_changes_before_learners:
                        self.learning_held = (
                            self.learning_paused
                            or self.devices_released
                            or bool(self.released_trvs)
                            or (
                                self.kernel_state.anomaly_detection
                                and bool(
                                    anomaly_gating_codes(
                                        self.kernel_state.anomaly,
                                        self.clock.monotonic(),
                                    )
                                )
                            )
                        )

                    failures: list[tuple[str, BaseException | bool]] = [
                        (controlled_trvs[i], res)
                        for i, res in enumerate(results)
                        if isinstance(res, BaseException) or res is False
                    ]

                    # Retry the cycle if some TRVs failed; the retry
                    # coalesces with any already-pending request. The
                    # backoff sits here rather than in the failing worker:
                    # a worker holds the TRV lock and would stall the rest
                    # of the cycle with it.
                    failed_run = _pace_failed_cycle(
                        self,
                        failed_run,
                        failures,
                        controlled_trvs,
                        cycle[1] if cycle is not None else None,
                        retried,
                    )

                    announce_learned_state(self.hass, resolve_unique_id(self))
                    announce_cycle_done(self.hass, resolve_unique_id(self))

                    if not self.in_maintenance:
                        # The inbound handler stood down for the whole
                        # cycle, so a mode a device reported meanwhile
                        # never reached it. Settle the caches before the
                        # window closes, so the device's next report is
                        # read as the change it carries. A released cycle
                        # commanded nothing, and the caches keep the modes
                        # the devices report.
                        if not _released:
                            refresh_cached_trv_modes(self)
                        self.ignore_states = False
                        await read_reports_held_during_cycle(self)

                except Exception:
                    # This task runs every cycle the thermostat ever does and
                    # nothing restarts it, so a cycle that raises is logged and
                    # the loop goes on to the next request. The inbound handler
                    # stood down for the cycle; left standing down, it would
                    # also hold this loop on its idle wait.
                    _LOGGER.exception(
                        "better_thermostat %s: ERROR in control cycle", self.device_name
                    )
                    if not self.in_maintenance:
                        # Close the window the way a cycle that completes
                        # does, so what the TRVs reported meanwhile is read
                        # now rather than on their next report.
                        try:
                            refresh_cached_trv_modes(self)
                        except Exception:
                            _LOGGER.exception(
                                "better_thermostat %s: ERROR settling TRV modes",
                                self.device_name,
                            )
                        self.ignore_states = False
                        try:
                            await read_reports_held_during_cycle(self)
                        except Exception:
                            _LOGGER.exception(
                                "better_thermostat %s: ERROR reading held TRV reports",
                                self.device_name,
                            )
                finally:
                    # One acknowledgement per item taken, including one whose
                    # handling is cancelled. The queue counts an item as
                    # unfinished until it is acknowledged, and cancellation
                    # reaches this loop between the get() and the end of the
                    # work it hands out.
                    self.control_cycle_started_monotonic = None
                    # A write made between cycles answers none of them.
                    self.context = self.command_contexts.open_unrelated()
                    self.control_queue_task.task_done()
    except asyncio.CancelledError:
        _LOGGER.debug(
            "better_thermostat %s: control_queue task cancelled, cleaning up",
            self.device_name,
        )
        raise
    finally:
        if failed_run is not None:
            failed_run.retry.cancel()
        # Ensure ignore_states is reset on any exit unless maintenance wants it suppressed.
        if not self.in_maintenance:
            self.ignore_states = False


# The cooler channels that keep a failure run in the send cache.
_CoolerChannel = Literal["temperature", "hvac_mode"]


def cooler_low_bound(
    high: float, heat_target_temperature: float, lowest: float | None = None
) -> float:
    """Return the lower bound that travels with ``high`` in a range write.

    A range write needs both bounds, and Home Assistant rejects a low bound
    above the high one or outside the cooler's range. The heating target is
    the natural lower bound; it can only exceed the cooling target while the
    two are out of sync, so it is capped at the value being written. The
    heating target is held to the heaters' range, not the cooler's, so it is
    raised onto ``lowest``, the cooler's minimum, where it sits below it.
    """
    low = min(heat_target_temperature, high)
    if lowest is not None and low < lowest:
        low = min(lowest, high)
    return low


def _cooler_failure_run(
    last_sent: CoolerSendCache, channel: _CoolerChannel
) -> CoolerFailureRun | None:
    """Return a channel's current run of consecutive send failures, if any."""
    if channel == "temperature":
        return last_sent.get("temperature_failed")
    return last_sent.get("hvac_mode_failed")


def _cooler_retry_deferred(
    last_sent: CoolerSendCache,
    channel: _CoolerChannel,
    wanted: CoolerCommand,
    now_monotonic: float,
) -> bool:
    """Whether a channel's backoff still holds a command back.

    A rejected command leaves no send timestamp behind, so the resend
    throttle cannot pace it; this backoff does. The wait grows with the run
    of consecutive failures of that command, so a device that rejects every
    write — a cloud air conditioner over its rate limit, for instance — is
    not retried harder than one that merely lags.

    A command other than the rejected one is a new command rather than a
    retry, and waits the base only: it has to reach the device promptly, but
    it must not hand a channel that is failing a fresh write budget at the
    cycle rate either, which is what a desired value alternating between two
    rejected commands would otherwise do.
    """
    run = _cooler_failure_run(last_sent, channel)
    if run is None:
        return False
    if run.command != wanted:
        wait = COOLER_FAILURE_BACKOFF_BASE_S
    else:
        wait = min(
            COOLER_FAILURE_BACKOFF_BASE_S
            * COOLER_FAILURE_BACKOFF_FACTOR ** (run.count - 1),
            COOLER_FAILURE_BACKOFF_MAX_S,
        )
    return (now_monotonic - run.failed_at) < wait


def _record_cooler_failure(
    last_sent: CoolerSendCache,
    channel: _CoolerChannel,
    wanted: CoolerCommand,
    now_monotonic: float,
) -> None:
    """Extend a channel's run of consecutive failures of one command.

    A run is a run of the same command; a different one that fails starts
    its own, so the run the counter holds and the run the gate prices always
    describe the same command. The count stops at the length the backoff can
    still tell apart.
    """
    previous = _cooler_failure_run(last_sent, channel)
    failures = 0 if previous is None or previous.command != wanted else previous.count
    run = CoolerFailureRun(
        count=min(failures + 1, COOLER_FAILURE_BACKOFF_MAX_RUN),
        failed_at=now_monotonic,
        command=wanted,
    )
    if channel == "temperature":
        last_sent["temperature_failed"] = run
    else:
        last_sent["hvac_mode_failed"] = run


async def _write_cooler_mode(
    self: BetterThermostat,
    last_sent: CoolerSendCache,
    current_hvac_mode: str,
    desired_mode: HVACMode,
    now_monotonic: float,
    before_send: Callable[[], None] | None = None,
) -> bool | None:
    """Send the cooler the mode the cycle decided on, when it needs one.

    Identical resends are throttled the same way as setpoint commands, and a
    rejected command is retried on the failure backoff.

    The throttle covers the time a device takes to answer a command, during
    which it still reports the mode it had. A cooler that has reported a
    mode change of its own since the send is past that time: whatever it
    holds now, its remote, another integration or an outage put it there,
    and the command is sent again at once. That early resend is granted
    once per throttle window, so a device that keeps changing its mode
    against the command, or an integration that reports the command before
    the device takes it, still receives no more than two commands per
    interval.

    ``before_send`` runs right before the command goes out, so whatever it
    records is in place for every report that arrives while the call is
    open.

    Returns True when a command went out and the call returned, False when
    the call failed, and None when no command was sent.
    """
    _sent_mode = last_sent.get("hvac_mode", _NOTHING_SENT)
    last_mode = _sent_mode.value
    last_mode_ts = _sent_mode.sent_at
    mode_changed_since_last_send = last_mode != desired_mode
    should_send_mode = current_hvac_mode != desired_mode
    reported_at = last_sent.get("hvac_mode_reported")
    moved_since_last_send = (
        last_mode_ts is not None
        and reported_at is not None
        and reported_at >= last_mode_ts
        and not last_sent.get("hvac_mode_resent_early", False)
    )

    if (
        should_send_mode
        and not mode_changed_since_last_send
        and not moved_since_last_send
        and last_mode_ts is not None
        and (now_monotonic - last_mode_ts) < COOLER_RESEND_INTERVAL_S
    ):
        _LOGGER.debug(
            "better_thermostat %s: cooler %s suppressing identical set_hvac_mode "
            "within %ss resend interval",
            self.device_name,
            self.cooler_entity_id,
            COOLER_RESEND_INTERVAL_S,
        )
        should_send_mode = False

    # Same pacing as the setpoint channel: a rejected mode command has no
    # send timestamp, so its retry follows the failure backoff.
    if should_send_mode and _cooler_retry_deferred(
        last_sent, "hvac_mode", desired_mode, now_monotonic
    ):
        _LOGGER.debug(
            "better_thermostat %s: cooler %s deferring set_hvac_mode at "
            "failure-backoff step %s",
            self.device_name,
            self.cooler_entity_id,
            last_sent["hvac_mode_failed"].count,
        )
        should_send_mode = False

    if should_send_mode and _released_during_cycle(self, self.cooler_entity_id):
        should_send_mode = False

    if should_send_mode:
        _LOGGER.debug(
            "better_thermostat %s: TO COOLER set_hvac_mode: %s from: %s to: %s",
            self.device_name,
            self.cooler_entity_id,
            current_hvac_mode,
            desired_mode,
        )
        if before_send is not None:
            before_send()
        # Any exception from this one service call is isolated, so a failing
        # mode channel does not abort the cooler cycle and the setpoint
        # channel still gets its turn.
        try:
            async with device_call_deadline():
                with command_cancellation_as_disconnect():
                    await self.hass.services.async_call(
                        "climate",
                        "set_hvac_mode",
                        {"entity_id": self.cooler_entity_id, "hvac_mode": desired_mode},
                        blocking=True,
                        context=self.context,
                    )
        except Exception as err:  # noqa: BLE001 - a device failure arrives as any exception type
            _record_cooler_failure(last_sent, "hvac_mode", desired_mode, now_monotonic)
            _LOGGER.warning(
                "better_thermostat %s: set_hvac_mode for cooler %s failed (%s); "
                "will retry on a later cycle",
                self.device_name,
                self.cooler_entity_id,
                err,
            )
            return False
        last_sent["hvac_mode_resent_early"] = (
            not mode_changed_since_last_send
            and last_mode_ts is not None
            and (now_monotonic - last_mode_ts) < COOLER_RESEND_INTERVAL_S
        )
        last_sent["hvac_mode"] = SentCommand(desired_mode, now_monotonic)
        last_sent.pop("hvac_mode_failed", None)
        return True
    return None


async def control_cooler(
    self: BetterThermostat, snapshot: WorldSnapshot | None = None
) -> None:
    """Control the cooler entity based on current temperature and cooling setpoint.

    Activates cooling when the current temperature reaches the cooling target
    plus tolerance and is above the heating target, so a configured tolerance
    delays the switch-on instead of running the room below the cooling target.
    Deactivates cooling when the temperature falls back below the cooling
    target — or below the cooling target minus the width
    COOLER_MODE_HYSTERESIS_K borrows from underneath it whenever the tolerance
    is narrower than that minimum band — or when BT HVAC mode is OFF, or
    while a window or door contact is open. A cooler of its own receives the
    mode before the setpoint, and a cooler held OFF receives no setpoint.

    The control queue passes the cycle's snapshot in; a standalone
    invocation observes the world itself. Without a configured cooler there
    is nothing to control.
    """
    cooler_entity_id = self.cooler_entity_id
    if cooler_entity_id is None:
        return
    # Get current cooler state to avoid sending redundant commands
    cooler_state = self.hass.states.get(cooler_entity_id)
    if not state_is_live(cooler_state):
        _LOGGER.debug(
            "better_thermostat %s: cooler %s unavailable, skipping",
            self.device_name,
            self.cooler_entity_id,
        )
        return

    current_hvac_mode = cooler_state.state
    # The cooler reports its setpoint in the system unit; resolve it to the
    # Celsius Better Thermostat works in before any comparison. A range-only
    # cooler publishes it under the upper bound instead of "temperature".
    cooler_setpoint = read_setpoint_celsius(
        self, cooler_state, COOLER_SETPOINT_KEYS, "control_cooler()"
    )

    # A cooler that only advertises the range feature rejects a "temperature"
    # payload with a ServiceValidationError, so it never receives a setpoint.
    # Devices that advertise neither bit use the single-setpoint payload. A
    # cooler advertising both publishes the channel it does not drive as None,
    # so the write follows the channel the reading above came from.
    _write_range = supports_temperature_range(cooler_state) and (
        not supports_single_target_temperature(cooler_state)
        or (
            cooler_state.attributes.get("temperature") is None
            and cooler_state.attributes.get("target_temp_high") is not None
        )
    )

    last_sent = cooler_send_cache(self)
    now_monotonic = self.clock.monotonic()

    # Determine desired state based on the world snapshot of this cycle. The
    # cooler holds setpoints on its own grid only, so the command is the
    # cooling target rounded once onto that grid; every comparison below and
    # the send cache work with the value the device is actually sent.
    if snapshot is None:
        snapshot = build_snapshot(self)
    desired_temperature = on_cooler_grid(
        self, cooler_state, snapshot.cool_target_temperature
    )
    # Home Assistant refuses a setpoint outside the cooler's own range, and
    # the cooling target can leave it where a configured bound widens the
    # cooling range past the device's, so the write is held to the device.
    _cooler_min_bound = read_bound_celsius(
        self, cooler_state, ATTR_MIN_TEMP, lower=True, context="control_cooler()"
    )
    _cooler_max = read_bound_celsius(
        self, cooler_state, ATTR_MAX_TEMP, lower=False, context="control_cooler()"
    )
    if desired_temperature is not None:
        if _cooler_min_bound is not None and desired_temperature < _cooler_min_bound:
            desired_temperature = _cooler_min_bound
        if _cooler_max is not None and _cooler_max < desired_temperature:
            desired_temperature = _cooler_max

    room_temperature = snapshot.room_temperature
    cool_target_temperature = snapshot.cool_target_temperature
    heat_target_temperature = snapshot.heat_target_temperature
    tolerance = snapshot.tolerance

    if room_temperature is None or cool_target_temperature is None:
        _LOGGER.debug(
            "better_thermostat %s: cooler %s one or more required values are None "
            "(room_temperature=%s, cool_target_temperature=%s), "
            "defaulting to OFF",
            self.device_name,
            self.cooler_entity_id,
            room_temperature,
            cool_target_temperature,
        )
        desired_mode = HVACMode.OFF
    elif snapshot.hvac_mode == HVACMode.OFF:
        desired_mode = HVACMode.OFF
    elif self.contact_open:
        # An open window or door suppresses the cooler for the same reason it
        # suppresses the TRVs: the room cannot reach its target, so the unit
        # would run against an unbounded load. The kernel's window and door
        # regions own the decision, debounce included; the cooler reads their
        # combined verdict because the desired state carries no cooler intent
        # for the kernel to suppress.
        desired_mode = HVACMode.OFF
    else:
        # The tolerance delays the switch-on: cooling starts a tolerance above
        # the cooling target and holds until the room is back at the target, so
        # the room settles at or above the target rather than below it. A band
        # narrower than COOLER_MODE_HYSTERESIS_K takes the missing width from
        # below the target, because a room temperature resting on an edge would
        # otherwise flip the decision — and with it the write — on every cycle;
        # the switch-on edge never moves for that guard, which buys decision
        # stability and not a colder room. The heating target stays a hard
        # floor; relaxing it would let the cooler run into the band the heater
        # is working on.
        #
        # The latch carries the band, and it is unset only while BT has not
        # decided a cooler mode of its own — the state a restart or a
        # config-entry reload leaves behind. Seeding the hold edge from the
        # cooler's own reported mode there keeps a unit that is already running
        # inside the band running, instead of stopping it and letting the room
        # warm all the way back up to the switch-on edge. As soon as the latch
        # holds a decision it wins, because the reported mode lags a command by
        # a state update and can be changed externally, either of which would
        # drop the hold edge mid-band.
        _decided_mode = last_sent.get("hvac_mode_decided")
        _previously_cooling = (
            _decided_mode == HVACMode.COOL
            if _decided_mode is not None
            else current_hvac_mode == HVACMode.COOL
        )
        _cool_wanted = should_cool_with_tolerance(
            room_temperature,
            cool_target_temperature,
            tolerance,
            _previously_cooling,
            min_band=COOLER_MODE_HYSTERESIS_K,
        )
        if _cool_wanted and room_temperature > heat_target_temperature:
            desired_mode = HVACMode.COOL
        else:
            desired_mode = HVACMode.OFF
    # The band's state is the decision, not the send: a device that rejects
    # every command would never advance a send-stamped state, and the
    # decision would keep flipping between the two commands the device is
    # refusing. Recorded for every branch above, so a cycle that fell into a
    # guard leaves the band where that guard put it instead of on a stale
    # value. Each of those guards stops the cooler outright, so the run ends
    # there and the way back in is the switch-on edge — the same contract the
    # heating hysteresis in compute_hvac_action applies to the same three
    # guards, where a missing reading, an open contact and a mode of OFF each
    # return the band to IDLE.
    last_sent["hvac_mode_decided"] = desired_mode

    # A device that is also a controlled thermostat holds one mode and one
    # setpoint for both channels. The decision above is what hands it over: the
    # cooling channel writes it only while it wants to cool, and every other
    # cycle belongs to the heating channel, which reaches the device through
    # control_trv(). Standing down before the writes rather than sending OFF is
    # what keeps the heating channel's mode and setpoint standing; the latch
    # above is set first, so the band keeps both of its edges across the cycles
    # the cooling channel sits out.
    _shared_entity_id = dual_role_entity_id(self)
    if _shared_entity_id is not None and desired_mode != HVACMode.COOL:
        _LOGGER.debug(
            "better_thermostat %s: %s is driven by the heating channel this "
            "cycle, leaving the cooling channel out",
            self.device_name,
            _shared_entity_id,
        )
        # The heating channel overwrites the mode and the setpoint this cycle,
        # so the send cache no longer describes what the device holds. Dropping
        # the send timestamps keeps the resend throttle from suppressing the
        # first write of the next cooling period as a repeat of one the heating
        # channel has since replaced. The values stay, because they are what
        # tells a resend from a fresh command.
        _sent_temperature = last_sent.get("temperature")
        if _sent_temperature is not None and _sent_temperature.sent_at is not None:
            last_sent["temperature"] = _sent_temperature._replace(sent_at=None)
        _sent_mode = last_sent.get("hvac_mode")
        if _sent_mode is not None and _sent_mode.sent_at is not None:
            last_sent["hvac_mode"] = _sent_mode._replace(sent_at=None)
        return

    if _shared_entity_id is not None:
        # The heating channel's pending confirmations wait on a setpoint and a
        # mode this cycle supersedes, and while they are outstanding the
        # inbound handler declines every reported setpoint as unconfirmed.
        # Taking the device over releases them.
        _shared_trv = self.real_trvs[_shared_entity_id]
        _shared_trv.target_temperature_received = True
        _shared_trv.system_mode_received = True

    # A cooler of its own receives its mode before the setpoint: a unit
    # switched on receives COOL first and its cooling setpoint after, and a
    # unit held OFF receives no setpoint at all (see the temperature channel
    # below). Some integrations switch an air conditioner that is off into
    # cooling on any setpoint write, and some drop a setpoint written while
    # the unit is off, so a setpoint sent ahead of the mode would either start
    # the unit Better Thermostat is stopping or be lost on the unit it starts.
    # A device that also carries the heating role is taken over from the mode
    # the heating channel left it in, a heating mode or OFF; its setpoint
    # goes out first, so the mode report that hands it to the cooling channel
    # carries the cooling setpoint and not the heating one.
    if _shared_entity_id is None:
        await _write_cooler_mode(
            self, last_sent, current_hvac_mode, desired_mode, now_monotonic
        )

    # Decide whether a temperature command is needed. When the current
    # temperature is unknown, only send if the desired value changed since
    # the last successful command; otherwise send when it differs from the
    # reported value beyond the device tolerance.
    _sent_temperature = last_sent.get("temperature", _NOTHING_SENT)
    last_sent_setpoint = _sent_temperature.value
    last_sent_setpoint_ts = _sent_temperature.sent_at
    temperature_changed_since_last_send = last_sent_setpoint != desired_temperature
    # A quantizing device settles near the sent value on its own grid. The
    # first post-send reading close to the sent value is remembered as the
    # device's answer; while it holds and the desired value is unchanged,
    # the command counts as converged.
    settled_temperature = last_sent.get("temperature_settled")
    if not temperature_changed_since_last_send and cooler_setpoint is not None:
        settled_temperature = settle_cooler_reading(self, cooler_setpoint)
    temperature_to_send: float | None = None
    if desired_temperature is None:
        _LOGGER.debug(
            "better_thermostat %s: cooler %s desired temperature is None, "
            "skipping set_temperature",
            self.device_name,
            self.cooler_entity_id,
        )
    elif cooler_setpoint is None:
        if temperature_changed_since_last_send:
            temperature_to_send = desired_temperature
        else:
            _LOGGER.debug(
                "better_thermostat %s: cooler %s current temperature unknown and "
                "desired temperature unchanged (%s), skipping set_temperature",
                self.device_name,
                self.cooler_entity_id,
                desired_temperature,
            )
    elif not matches_any_setpoint(
        cooler_setpoint, {desired_temperature}, _reconcile_tolerance(self, cooler_state)
    ):
        temperature_to_send = desired_temperature

    # A range write carries both bounds, so a lower bound that drifted away
    # from the heating target needs a send of its own: the cooling target can
    # stay unchanged for as long as the user only moves the heating side.
    _low_bound_drifted = False
    _low_bound_changed = False
    if _write_range and desired_temperature is not None:
        _low_to_set = cooler_low_bound(
            desired_temperature,
            on_cooler_grid(self, cooler_state, heat_target_temperature),
            _cooler_min_bound,
        )
        # A lower bound BT never wrote at this value is a new payload, not a
        # resend; one it already wrote and the device ignored is a retry.
        last_low = last_sent.get("target_temp_low", _NOTHING_SENT).value
        _low_bound_changed = last_low != _low_to_set
        current_low = attr_to_celsius(
            self, cooler_state, "target_temp_low", None, "control_cooler()"
        )
        # The bound carries the same quantization latch as the temperature
        # channel: the first post-send reading close to the written bound is
        # the device's answer on its own grid, and while it holds and the
        # wanted bound is unchanged the bound counts as applied. Without it a
        # device that snaps both bounds is rewritten every resend interval
        # for as long as it is configured.
        settled_low = last_sent.get("target_temp_low_settled")
        if (
            not _low_bound_changed
            and last_low is not None
            and current_low is not None
            and settled_low is None
            and abs(current_low - last_low) <= COOLER_QUANTIZATION_TOLERANCE_K
        ):
            settled_low = current_low
            last_sent["target_temp_low_settled"] = settled_low
        _low_bound_settled = (
            not _low_bound_changed
            and settled_low is not None
            and current_low is not None
            and abs(current_low - settled_low) <= RECONCILE_TOLERANCE_K
        )
        # The device answers a written bound on its own grid, so the bound
        # carries the same per-device tolerance the TRV write-skip check uses.
        # A coarser answer than half a step is a bound the device did not
        # apply.
        if (
            current_low is not None
            and not _low_bound_settled
            and not matches_any_setpoint(
                current_low, {_low_to_set}, _reconcile_tolerance(self, cooler_state)
            )
        ):
            _LOGGER.debug(
                "better_thermostat %s: cooler %s lower bound %s differs from %s, "
                "sending both bounds",
                self.device_name,
                self.cooler_entity_id,
                current_low,
                _low_to_set,
            )
            temperature_to_send = desired_temperature
            _low_bound_drifted = True

    # Device quantization accepted: the reported value still sits on the
    # settled post-send reading, so the residual difference is the device's
    # own grid, not an unapplied command. That reading covers the upper bound
    # only, so a drifted lower bound is a deviation it cannot vouch for.
    if (
        temperature_to_send is not None
        and not _low_bound_drifted
        and not temperature_changed_since_last_send
        and settled_temperature is not None
        and cooler_setpoint is not None
        and abs(cooler_setpoint - settled_temperature) <= RECONCILE_TOLERANCE_K
    ):
        _LOGGER.debug(
            "better_thermostat %s: cooler %s settled at %s for desired %s "
            "(device quantization), skipping set_temperature",
            self.device_name,
            self.cooler_entity_id,
            settled_temperature,
            desired_temperature,
        )
        temperature_to_send = None

    # Throttle identical resends when the device's state feedback lags. The
    # cache tracks each channel on its own, so a payload carrying a lower
    # bound that was never written before is not a resend and goes out at
    # once; a bound the device merely ignored keeps its retry pacing.
    if (
        temperature_to_send is not None
        and not (_low_bound_drifted and _low_bound_changed)
        and not temperature_changed_since_last_send
        and last_sent_setpoint_ts is not None
        and (now_monotonic - last_sent_setpoint_ts) < COOLER_RESEND_INTERVAL_S
    ):
        _LOGGER.debug(
            "better_thermostat %s: cooler %s suppressing identical set_temperature "
            "within %ss resend interval",
            self.device_name,
            self.cooler_entity_id,
            COOLER_RESEND_INTERVAL_S,
        )
        temperature_to_send = None

    # A cooler held OFF receives no setpoint, whatever holds it there: Better
    # Thermostat's own OFF, a room inside the band, a missing reading or an
    # open contact. A suppressed TRV likewise receives a mode command and no
    # setpoint. The unit converges on nothing while it is off, and a setpoint
    # written now would either switch it on, where the integration starts
    # cooling on any setpoint write, overwrite whatever the user turned its
    # own dial to, or, where the device ignores setpoints while off, be
    # resent on every resend interval for as long as the unit stays off.
    # Nothing is attempted, so the failure backoff below records nothing
    # either, and the channel resumes on the cycle that switches the unit on.
    if temperature_to_send is not None and desired_mode == HVACMode.OFF:
        _LOGGER.debug(
            "better_thermostat %s: cooler %s is held off, skipping set_temperature",
            self.device_name,
            self.cooler_entity_id,
        )
        temperature_to_send = None

    # Released devices are the user's; nothing is attempted, so the failure
    # backoff below records nothing either.
    if temperature_to_send is not None and _released_during_cycle(
        self, self.cooler_entity_id
    ):
        temperature_to_send = None

    # The command the payload would carry, in °C, as the failure backoff
    # compares it: a rejected send leaves the send cache untouched, so the
    # attempted command is what tells a retry from a new command.
    _temperature_wanted = None
    if temperature_to_send is not None:
        _temperature_wanted = (
            temperature_to_send,
            cooler_low_bound(
                temperature_to_send,
                on_cooler_grid(self, cooler_state, heat_target_temperature),
                _cooler_min_bound,
            )
            if _write_range
            else None,
        )
        if _cooler_retry_deferred(
            last_sent, "temperature", _temperature_wanted, now_monotonic
        ):
            _LOGGER.debug(
                "better_thermostat %s: cooler %s deferring set_temperature at "
                "failure-backoff step %s",
                self.device_name,
                self.cooler_entity_id,
                last_sent["temperature_failed"].count,
            )
            temperature_to_send = None

    if temperature_to_send is not None:
        _LOGGER.debug(
            "better_thermostat %s: TO COOLER set_temperature: %s from: %s to: %s",
            self.device_name,
            self.cooler_entity_id,
            cooler_setpoint,
            temperature_to_send,
        )
        _temperature_to_set = temperature_to_send
        _low_to_set = _low_to_set_c = cooler_low_bound(
            temperature_to_send,
            on_cooler_grid(self, cooler_state, heat_target_temperature),
            _cooler_min_bound,
        )
        if self.hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT:
            _temperature_to_set = round(
                TemperatureConverter.convert(
                    temperature_to_send,
                    UnitOfTemperature.CELSIUS,
                    UnitOfTemperature.FAHRENHEIT,
                ),
                1,
            )
            _low_to_set = round(
                TemperatureConverter.convert(
                    _low_to_set, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT
                ),
                1,
            )
        if _write_range:
            _payload = {
                "entity_id": self.cooler_entity_id,
                "target_temp_high": _temperature_to_set,
                "target_temp_low": _low_to_set,
            }
        else:
            _payload = {
                "entity_id": self.cooler_entity_id,
                "temperature": _temperature_to_set,
            }
        # The device can report the write back while the call is still in
        # flight, so the value is recorded as sent before the call goes out.
        # A failed call must not look like a completed send, otherwise the
        # throttle would suppress the retry, so a failure puts the previous
        # entry back and records its run of failures instead, which paces the
        # retry without pretending the command arrived. Any exception from
        # this one service call is isolated (cloud integrations propagate raw
        # errors such as ConnectionError) so it does not abort the control
        # cycle. A command the device's client library cancelled counts as such
        # a failure; a cancellation of this task itself propagates.
        # The settled reading answers the recorded write, so it is dropped
        # together with it: an answer arriving in flight then settles against
        # this write rather than being measured against the previous one, and
        # a later press near this write is not taken for its answer.
        _previous_send = last_sent.get("temperature")
        _previous_settled = last_sent.pop("temperature_settled", None)
        last_sent["temperature"] = SentCommand(temperature_to_send, now_monotonic)
        try:
            async with device_call_deadline():
                with command_cancellation_as_disconnect():
                    await self.hass.services.async_call(
                        "climate",
                        "set_temperature",
                        _payload,
                        blocking=True,
                        context=self.context,
                    )
        except Exception as err:  # noqa: BLE001 - a device failure arrives as any exception type
            if _previous_send is None:
                last_sent.pop("temperature", None)
            else:
                last_sent["temperature"] = _previous_send
            if _previous_settled is None:
                last_sent.pop("temperature_settled", None)
            else:
                last_sent["temperature_settled"] = _previous_settled
            _record_cooler_failure(
                last_sent, "temperature", _temperature_wanted, now_monotonic
            )
            _LOGGER.warning(
                "better_thermostat %s: set_temperature for cooler %s failed (%s); "
                "will retry on a later cycle",
                self.device_name,
                self.cooler_entity_id,
                err,
            )
        else:
            last_sent.pop("temperature_failed", None)
            # A fresh send invalidates the lower bound's settled reading as
            # well; the device answers it anew. A single-setpoint payload
            # carries no lower bound, so it says nothing about that reading.
            if _write_range:
                last_sent["target_temp_low"] = SentCommand(_low_to_set_c, now_monotonic)
                last_sent.pop("target_temp_low_settled", None)

    if _shared_entity_id is not None:
        # The device leaves the mode the heating channel commanded, OFF
        # included, so its mode cache follows the cooling channel once the
        # device holds COOL or the command goes out: a device cached as off
        # would have a press on it read as a turn at a switched-off device. A
        # device sent COOL can still report the mode it is leaving before it
        # reports COOL; that mode is the heating channel's own command, which
        # COOL supersedes, so it is remembered as withdrawn and a report of it
        # is not read as a press back to it. Both are recorded before the
        # command goes out, so every report that arrives while the call is
        # open is read against them: a report of COOL ends the record, and a
        # press of the mode the device left after that is a press. A failed
        # command leaves the device in its old mode, so the cache and the
        # record go back to what they were, unless a report has ended the
        # record meanwhile. The device's mode is read again here: the
        # setpoint write above awaits, and a COOL reported during it needs
        # no command.
        _reported_now = self.hass.states.get(cooler_entity_id)
        if _reported_now is not None and state_is_live(_reported_now):
            current_hvac_mode = _reported_now.state
        _shared_trv = self.real_trvs[_shared_entity_id]
        _shared_trv.rested = False
        _mode_before_send = _shared_trv.last_hvac_mode
        _withdrawn_before_send = _shared_trv.withdrawn_hvac_mode
        _withdrawn_by_send: WithdrawnHvacMode | None = None

        def _record_mode_left() -> None:
            nonlocal _withdrawn_by_send
            _withdrawn_by_send = WithdrawnHvacMode(
                mode=current_hvac_mode,
                until=self.clock.monotonic() + WRITE_CONFIRM_TIMEOUT_S,
            )
            _shared_trv.last_hvac_mode = HVACMode.COOL
            _shared_trv.withdrawn_hvac_mode = _withdrawn_by_send
            _shared_trv.announce_command_moved()

        if current_hvac_mode == HVACMode.COOL:
            # A mode watchdog of the heating channel waits on a state change
            # or a newer command; the device already cooling sends neither.
            _shared_trv.last_hvac_mode = HVACMode.COOL
            _shared_trv.withdrawn_hvac_mode = None
            _shared_trv.announce_command_moved()
        _mode_written = await _write_cooler_mode(
            self,
            last_sent,
            current_hvac_mode,
            desired_mode,
            now_monotonic,
            before_send=_record_mode_left,
        )
        if (
            _mode_written is False
            and _withdrawn_by_send is not None
            and _shared_trv.withdrawn_hvac_mode is _withdrawn_by_send
        ):
            _shared_trv.last_hvac_mode = _mode_before_send
            _shared_trv.withdrawn_hvac_mode = _withdrawn_before_send


async def control_trv(
    self: BetterThermostat,
    entity_id: str | None = None,
    cycle: tuple[WorldSnapshot, DesiredState] | None = None,
) -> bool:
    """Control a single TRV by setting temperature, HVAC mode, calibration, and valve position.

    All operations are executed within self._temperature_lock to ensure atomic execution when
    multiple TRVs are controlled in parallel. Unavailable TRVs are skipped without
    executing any control operations, and so is every TRV of a room whose
    valve exercise started while the cycle was dispatching.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str, optional
        Entity ID of the TRV to control. If None or not found, returns False.
    cycle : tuple, optional
        Precomputed ``(snapshot, desired)`` control-cycle decision. If None, it is
        computed for this standalone invocation.

    Returns
    -------
    bool
        True if control succeeded or TRV was skipped (unavailable)
        False if TRV not found in real_trvs or state conversion failed
    """
    # Guard against missing or invalid entity_id
    if not entity_id or entity_id not in self.real_trvs:
        return False

    # The suppression flag is owned by the invocation that set it under the
    # lock; a caller cancelled while still waiting for the lock never set it
    # and must not clear it for a concurrent holder mid-write.
    _suppression_owned = False
    try:
        async with self._temperature_lock:
            if self.in_maintenance:
                # A valve exercise started while this TRV waited for the
                # lock. It owns the devices until it ends, its guard on the
                # TRV included, so nothing is written or touched here and
                # the cycle is asked for again afterwards.
                self._control_needed_after_maintenance = True
                return True
            self.real_trvs[entity_id].ignore_trv_states = True
            self.real_trvs[entity_id].switched_on_during_cycle = False
            _suppression_owned = True
            # The run of cycles with the offset at its limit continues only
            # if this cycle follows the offset again below.
            _offset_at_limit = self.real_trvs[entity_id].calibration_offset_at_limit
            self.real_trvs[entity_id].calibration_offset_at_limit = None
            advance_hvac_action(self)
            _trv = self.hass.states.get(entity_id)

            # The cycle decision normally arrives from control_queue; a
            # standalone invocation is its own cycle.
            if cycle is None:
                cycle = compute_control_cycle(self)
            self.dispatched_control_cycle = cycle
            snapshot, desired = cycle
            if desired.devices_released or _released_during_cycle(self, entity_id):
                # The device is the user's: not commanded, and not missing.
                # The live flag covers a release that came in after the
                # decision, while this TRV waited for the lock; nothing is
                # awaited from here to the valve write.
                return True
            report_invalid_valve_calibration(self, entity_id)
            trv_desired = desired.trvs.get(entity_id)

            # The kernel addresses only reachable TRVs (boost overrides the skip).
            if _trv is None or trv_desired is None:
                _LOGGER.debug(
                    "better_thermostat %s: TRV %s is unavailable, skipping control. "
                    "Control will resume when TRV becomes available.",
                    self.device_name,
                    entity_id,
                )
                _schedule_reachability_retry(self, entity_id)
                _stamp_heartbeat(self)
                return True

            # See get_current_set_temperatures() docstring for why we accept a
            # match on either the single-setpoint or range-low attribute.
            _current_set_temperatures = get_current_set_temperatures(
                self, _trv, "controlling()"
            )

            _remapped_states = convert_outbound_states(
                self, entity_id, self.bt_hvac_mode
            )
            if not isinstance(_remapped_states, dict):
                _LOGGER.warning(
                    "better_thermostat %s: convert_outbound_states returned %r for %s "
                    "(expected dict) — skipping control cycle",
                    self.device_name,
                    _remapped_states,
                    entity_id,
                )
                # The caller backs the retry off; sleeping here would hold
                # the lock and stall every other TRV of this cycle.
                return False

            _temperature = _remapped_states.get("temperature", None)
            _calibration = _remapped_states.get("local_temperature_calibration", None)

            _advanced = self.real_trvs[entity_id].advanced
            _calibration_mode = configured_calibration_mode(_advanced)
            _calibration_output = configured_calibration_output(_advanced)
            # Boost sends the max-temperature setpoint: it pairs with the forced
            # valve opening under a valve mode, so the TRV firmware does not fight
            # it, and it is the boost itself under a mode that only sends setpoints.
            if (
                is_boost_heating(snapshot)
                and _calibration_output == CalibrationOutput.DIRECT_VALVE_BASED
            ):
                _temperature = self.real_trvs[entity_id].max_temp

            # HOLD rung of the fail-soft ladder: no usable temperature exists,
            # so no calibration runs. The kernel's intent carries the raw
            # user target (passthrough); it is re-sent only when the device
            # diverges, and the safety hull enforces the frost floor. Mode
            # suppression (OFF / window) below stays active. An OFF intent
            # carries no target: the remap's setpoint stands, which for a
            # TRV without an OFF mode is its minimum.
            if self.kernel_state.control_mode.mode == ControlMode.HOLD:
                if trv_desired.hvac_mode != HVACMode.OFF:
                    _LOGGER.debug(
                        "better_thermostat %s: control mode HOLD - locking %s on "
                        "the last known target %s",
                        self.device_name,
                        entity_id,
                        trv_desired.setpoint,
                    )
                    _temperature = trv_desired.setpoint
                _calibration = None

            # Optional: set valve position if supported (e.g., MQTT/Z2M).
            # In HOLD a valve-only device needs an emergency opening because
            # no device thermostat can take over. Other devices retain their
            # state; OFF closure still applies to all valves.
            try:
                if (
                    self.kernel_state.control_mode.mode == ControlMode.HOLD
                    and trv_desired.hvac_mode != HvacMode.OFF
                    and not self.real_trvs[entity_id].uses_valve_only_control
                ):
                    valve_settings, _source = None, None
                else:
                    valve_settings, _source = _get_valve_control(
                        self,
                        snapshot,
                        entity_id,
                        _calibration_mode,
                        _calibration_output,
                        hvac_mode=trv_desired.hvac_mode,
                    )
                # A valve with no channel to write through is not pursued,
                # and no retry is scheduled for it, until one appears.
                if valve_settings is not None and not valve_channel_available(
                    self, entity_id
                ):
                    valve_settings = None
                if valve_settings is not None:
                    target_percent = round(valve_settings.get("valve_percent", 0))
                    target_percent = round(
                        _through_safety_hull(
                            snapshot, entity_id, valve_percent=float(target_percent)
                        ).valve_percent
                        or 0.0
                    )
                    # Closing the valve (0 %) is the overheat-safe direction
                    # and bypasses the write budget; everything else waits
                    # for the next slot and converges via the next cycle. A
                    # repeat that only an assumed state leaves unconfirmed
                    # gains no safety from going out early, so it waits too,
                    # and so does a keepalive, which repeats a closure the
                    # valve still holds. A device that forgets a valve demand
                    # it is not written again takes the repeat once its
                    # keepalive is due.
                    _repeat = _valve_repeat_readback(self, entity_id, target_percent)
                    if _repeat is ValveReadback.HOLDS:
                        # The valve holds the position wanted, so a run of
                        # refused writes is over, whether or not a keepalive
                        # goes out now. So is the outage of the channel that
                        # put the position there; the other channel's outage
                        # stays until a write of its own goes through.
                        _held_trv = self.real_trvs[entity_id]
                        _held_trv.refused_valve_writes = 0
                        if _held_trv.last_valve_method is not None:
                            _end_write_outage(
                                self,
                                entity_id,
                                VALVE_WRITE_PATHS[_held_trv.last_valve_method],
                            )
                    _safety_close = target_percent == 0 and (
                        trv_desired.suppression
                        in (Suppression.WINDOW, Suppression.DOOR)
                        or (
                            trv_desired.suppression is None
                            and trv_desired.hvac_mode == HvacMode.OFF
                        )
                    )
                    _keepalive = _repeat in (
                        ValveReadback.HOLDS,
                        ValveReadback.UNREADABLE,
                    ) and _valve_keepalive_due(
                        self, self.real_trvs[entity_id], trv_desired.hvac_mode
                    )
                    if (
                        _repeat in (ValveReadback.HOLDS, ValveReadback.UNREADABLE)
                        and not _keepalive
                    ):
                        _LOGGER.debug(
                            "better_thermostat %s: valve of %s already at %s%%, "
                            "skipping write",
                            self.device_name,
                            entity_id,
                            target_percent,
                        )
                    elif (
                        _refusal_wait := _valve_refusal_wait_remaining(
                            self, self.real_trvs[entity_id], safety_close=_safety_close
                        )
                    ) > 0:
                        _LOGGER.debug(
                            "better_thermostat %s: %s refused %d valve writes in "
                            "a row, next attempt in %.0fs",
                            self.device_name,
                            entity_id,
                            self.real_trvs[entity_id].refused_valve_writes,
                            _refusal_wait,
                        )
                        _schedule_budget_retry(self, entity_id, _refusal_wait)
                    elif _consume_budget(
                        self,
                        entity_id,
                        "valve",
                        bypass=target_percent == 0
                        and _repeat is not ValveReadback.UNCONFIRMED
                        and not _keepalive,
                    ):
                        _LOGGER.debug(
                            "better_thermostat %s: TO TRV set_valve: %s to: %s%% (source=%s%s)",
                            self.device_name,
                            entity_id,
                            target_percent,
                            _source,
                            ", keepalive" if _keepalive else "",
                        )
                        ok = await set_valve(self, entity_id, target_percent)
                        _written = self.real_trvs[entity_id]
                        if ok:
                            _written.last_valve_written_monotonic = (
                                self.clock.monotonic()
                            )
                            _written.refused_valve_writes = 0
                        else:
                            _written.refused_valve_writes += 1
                            _LOGGER.debug(
                                "better_thermostat %s: delegate.set_valve returned False (target=%s%%, entity=%s, source=%s)",
                                self.device_name,
                                target_percent,
                                entity_id,
                                _source,
                            )
                            # The budget was already consumed but the valve never
                            # moved; re-derive on the catch-up cycle so the write
                            # is not dropped permanently. A close bypasses the
                            # budget, so its retry waits only the refusal
                            # backoff instead of a HomematicIP head's interval.
                            _refusal_wait = _valve_refusal_wait_remaining(
                                self, _written, safety_close=_safety_close
                            )
                            _schedule_budget_retry(
                                self,
                                entity_id,
                                _refusal_wait
                                if target_percent == 0
                                else max(
                                    _refusal_wait,
                                    _budget_remaining(self, entity_id, "valve"),
                                ),
                            )
                    else:
                        # A deferred valve write re-derives on the catch-up
                        # cycle; without it the reconciler cannot see the
                        # miss (it compares against the last value written).
                        _schedule_budget_retry(
                            self, entity_id, _budget_remaining(self, entity_id, "valve")
                        )
                elif _calibration_output != CalibrationOutput.DIRECT_VALVE_BASED:
                    pass  # non-valve TRV: no valve control expected
            except Exception:
                _LOGGER.debug(
                    "better_thermostat %s: set_valve not applied for %s (unsupported or failed)",
                    self.device_name,
                    entity_id,
                    exc_info=True,
                )

            # Apply the kernel's intent: a suppression (open window/door, no heat
            # demand) forces a literal OFF; otherwise the mode follows the
            # device-specific remap of the BT mode. The intent carries the
            # distinction so no shell code re-derives it from the regions. A
            # device carrying both roles is switched off while the room needs
            # no heat.
            if (
                trv_desired.hvac_mode == HVACMode.OFF
                and trv_desired.suppression is not None
            ) or (
                trv_desired.hvac_mode != HVACMode.OFF
                and _heating_rests_dual_role_device(self, entity_id)
            ):
                _new_hvac_mode = HVACMode.OFF
            else:
                _new_hvac_mode = _remapped_states.get("system_mode", None)
            self.real_trvs[entity_id].rested = _new_hvac_mode == HVACMode.OFF

            if self.real_trvs[entity_id].uses_valve_only_control:
                # The valve above uses the ordinary safety hull, budget and
                # retry handling. No thermostat write or confirmation follows.
                _stamp_heartbeat(self)
                return True

            # Manage TRVs with no HVACMode.OFF
            _trv_has_no_off = _no_off_system_mode(self.real_trvs[entity_id])
            if _trv_has_no_off is True and _new_hvac_mode == HVACMode.OFF:
                _min_temp = self.real_trvs[entity_id].min_temp
                _LOGGER.debug(
                    "better_thermostat %s: sending %s°C to the TRV because this device has no system mode off and heater should be off",
                    self.device_name,
                    _min_temp,
                )
                _temperature = _min_temp

            # send new HVAC mode to TRV, if it changed. The mode is re-read
            # here: the valve writes above awaited, so the state captured at
            # the top of the cycle may already be superseded. A device that
            # dropped out in that window reports no mode at all, so there the
            # earlier reading stands in.
            _live_trv = self.hass.states.get(entity_id)
            if _live_trv is None or _live_trv.state in (
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
            ):
                _live_trv = _trv
            _reported_hvac_mode = _live_trv.state
            _mode_trv = self.real_trvs[entity_id]
            if (
                _new_hvac_mode is not None
                and _new_hvac_mode == _reported_hvac_mode
                and _mode_trv.last_hvac_mode != _new_hvac_mode
            ):
                # The device already holds the mode the room wants, so an
                # earlier command for another mode is no longer the one to
                # wait for: the mode watchdog ends on the mode the device
                # holds instead of holding the channel until its timeout.
                # An unconfirmed command stays on the wire, and a slow device
                # may still apply it, so it is remembered as withdrawn.
                if _mode_trv.system_mode_received is False:
                    _mode_trv.withdrawn_hvac_mode = (
                        WithdrawnHvacMode(
                            mode=_mode_trv.last_hvac_mode,
                            until=self.clock.monotonic() + WRITE_CONFIRM_TIMEOUT_S,
                        )
                        if _mode_trv.last_hvac_mode is not None
                        else None
                    )
                _mode_trv.last_hvac_mode = _new_hvac_mode
                _mode_trv.announce_command_moved()
            if _new_hvac_mode is not None and _new_hvac_mode == _reported_hvac_mode:
                # The device holds the mode a failed write carried, so the
                # write landed after all, or no longer matters.
                _end_write_outage(self, entity_id, "hvac_mode")
            # A device seen holding the mode last sent has taken it, also when
            # its report did not reach the inbound handler.
            if (
                _new_hvac_mode is not None
                and _new_hvac_mode == _reported_hvac_mode
                and _mode_trv.last_hvac_mode_sent == _new_hvac_mode
            ):
                _mode_trv.last_hvac_mode_sent = None
            # A device holding a mode the room now wants other than the one
            # its run of writes carried has not left that run's mode on its
            # own: the room took the mode back. The run ends, and the next
            # write of the earlier mode goes out as a new request.
            if (
                _new_hvac_mode is not None
                and _new_hvac_mode == _reported_hvac_mode
                and _mode_trv.mode_write_run_mode is not None
                and _mode_trv.mode_write_run_mode != _new_hvac_mode
            ):
                _mode_trv.mode_write_run_mode = None
                _mode_trv.mode_write_run = 0
            # An open window or door switches the device off whatever was
            # switched on it meanwhile.
            if (
                _new_hvac_mode is not None
                and _new_hvac_mode != _reported_hvac_mode
                and trv_desired.suppression is None
                and _mode_switched_during_cycle(
                    self, entity_id, _mode_trv, _reported_hvac_mode
                )
            ):
                _LOGGER.debug(
                    "better_thermostat %s: TRV %s was switched to %s during the "
                    "cycle, leaving it for the end of the cycle to read",
                    self.device_name,
                    entity_id,
                    _reported_hvac_mode,
                )
            elif (
                _new_hvac_mode is not None
                and _new_hvac_mode != _reported_hvac_mode
                and (
                    (_trv_has_no_off is True and _new_hvac_mode != HVACMode.OFF)
                    or (_trv_has_no_off is False)
                )
            ):
                # Writing again a mode the device has not been seen taking
                # waits for the channel's write budget, so a device that
                # refuses it or stays off it is not written on every cycle. A
                # different mode goes out at once, a switch to OFF included,
                # and so does a mode the device took and left again, once,
                # on a HomematicIP head only the OFF of an open window, door
                # or no call for heat while the head has not been seen taking
                # it or its report shows it able to heat: a device that keeps
                # leaving it is written it again at a slowing pace (see
                # _mode_write_wait_remaining).
                if _released_during_cycle(self, entity_id):
                    return True
                _mode_wait = _mode_write_wait_remaining(
                    self,
                    _mode_trv,
                    _new_hvac_mode,
                    suppressed=trv_desired.suppression is not None
                    and _suppression_off_keeps_normal_pace(
                        self, _mode_trv, _new_hvac_mode, _live_trv
                    ),
                )
                # The wait is the one admission decision: a write it admits
                # is counted into its run and stamps the mode channel, and
                # one it holds back leaves both as they are.
                if _mode_wait > 0:
                    _LOGGER.debug(
                        "better_thermostat %s: mode write of %s to %s waits %.0fs",
                        self.device_name,
                        _new_hvac_mode,
                        entity_id,
                        _mode_wait,
                    )
                    _schedule_budget_retry(self, entity_id, _mode_wait)
                else:
                    _count_mode_write(self, _mode_trv, _new_hvac_mode)
                    _consume_budget(self, entity_id, "mode", bypass=True)
                    _LOGGER.debug(
                        "better_thermostat %s: TO TRV set_hvac_mode: %s from: %s to: %s",
                        self.device_name,
                        entity_id,
                        _reported_hvac_mode,
                        _new_hvac_mode,
                    )
                    _commanded_before = self.real_trvs[entity_id].last_hvac_mode
                    self.real_trvs[entity_id].last_hvac_mode = _new_hvac_mode
                    self.real_trvs[entity_id].last_hvac_mode_sent = _new_hvac_mode
                    self.real_trvs[entity_id].announce_command_moved()
                    self.real_trvs[entity_id].withdrawn_hvac_mode = None
                    _switches_on = (
                        _reported_hvac_mode == HVACMode.OFF
                        and _new_hvac_mode != HVACMode.OFF
                    )
                    if _switches_on:
                        self.real_trvs[entity_id].switched_on_during_cycle = True
                        self.real_trvs[entity_id].woken_at = self.clock.monotonic()
                    elif _new_hvac_mode == HVACMode.OFF:
                        self.real_trvs[entity_id].woken_at = None
                    _mode_refused = False
                    _mode_unanswered = False
                    try:
                        _mode_refused = (
                            await write_hvac_mode(self, entity_id, _new_hvac_mode)
                            is False
                        )
                    except DeviceCallTimeoutError:
                        _mode_unanswered = True
                    if _mode_refused and not _mode_unanswered:
                        self.real_trvs[entity_id].switched_on_during_cycle = False
                        # A refused correction leaves a device woken before it on.
                        if _switches_on:
                            self.real_trvs[entity_id].woken_at = None
                    elif (
                        _switches_on and self.real_trvs[entity_id].woken_at is not None
                    ):
                        # The call can take most of the window itself.
                        self.real_trvs[entity_id].woken_at = self.clock.monotonic()
                    # A refused mode is written again by a later cycle that
                    # still finds the device in its old mode, once the mode
                    # channel's write budget lets it. Until it goes through, the
                    # device holds
                    # the mode it reports, and that is the mode last commanded as
                    # far as the mode cache and the inbound handler are concerned:
                    # the refused one would read the device's next plain report
                    # as a press back to its old mode. A write that did not answer
                    # is handled the same way, but the device may have queued it
                    # and apply it later, a sleeping node once it wakes, so it is
                    # remembered as withdrawn: landing late, it is not a press.
                    if _mode_refused or _mode_unanswered:
                        self.real_trvs[entity_id].last_hvac_mode = (
                            _commanded_before
                            if _reported_hvac_mode in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                            else _reported_hvac_mode
                        )
                        self.real_trvs[entity_id].announce_command_moved()
                    if _mode_unanswered:
                        self.real_trvs[
                            entity_id
                        ].withdrawn_hvac_mode = WithdrawnHvacMode(
                            mode=_new_hvac_mode,
                            until=self.clock.monotonic() + WRITE_CONFIRM_TIMEOUT_S,
                        )
                    if (
                        not _mode_refused
                        and not _mode_unanswered
                        and self.real_trvs[entity_id].system_mode_received is True
                    ):
                        self.real_trvs[entity_id].system_mode_received = False
                        self.task_manager.create_task(
                            check_system_mode(self, entity_id),
                            name=f"bt_check_system_mode_{entity_id}",
                        )

            # set new calibration offset
            if (
                _calibration is not None
                and _new_hvac_mode != HVACMode.OFF
                and _calibration_mode != CalibrationMode.NO_CALIBRATION
                # A disabled calibration entity is no offset channel: the
                # offset is not pursued until it is enabled again.
                and not calibration_entity_disabled(self, entity_id)
                # Nor is the offset of a model that ignores it.
                and not self.real_trvs[entity_id].calibration_offset_ignored
            ):
                _current_calibration_raw = await get_calibration_offset(self, entity_id)

                if _current_calibration_raw is None:
                    _LOGGER.error(
                        "better_thermostat %s: calibration fatal error %s",
                        self.device_name,
                        entity_id,
                    )
                    _stamp_heartbeat(self)
                    return True

                _current_calibration = convert_to_float(
                    str(_current_calibration_raw), self.device_name, "controlling()"
                )

                _calibration = float(str(_calibration))
                # Command boundary: the hull owns the device's calibration range.
                # A finite offset goes in and the hull only clamps it to range,
                # so a finite offset comes back out.
                _calibration = _through_safety_hull(
                    snapshot, entity_id, calibration_offset=_calibration
                ).calibration_offset
                if _calibration is None:
                    _LOGGER.debug(
                        "better_thermostat %s: safety hull yielded no offset for "
                        "%s, skipping calibration write this cycle",
                        self.device_name,
                        entity_id,
                    )

                trv = self.real_trvs[entity_id]
                _offset_tolerance = _calibration_match_tolerance(self, entity_id)
                # An adapter reads an offset entity that reports nothing as
                # 0.0, which is no offset the TRV holds.
                _offset_entity = trv.local_temperature_calibration_entity
                _offset_state = (
                    self.hass.states.get(_offset_entity)
                    if _offset_entity is not None
                    else None
                )
                _offset_report_live = _offset_entity is None or state_is_live(
                    _offset_state
                )

                # COMMAND: what the adapter actually put on the wire. Only
                # that value can be acknowledged; before the first write it is
                # the offset startup read off the device, or 0.0 when startup
                # read none.
                _last_sent = trv.last_calibration

                # Three-valued: an unreadable report neither confirms the
                # command nor proves it was dropped.
                _report_readable = _current_calibration is not None
                _command_diverged = (
                    _current_calibration is not None
                    and abs(_current_calibration - _last_sent) > _offset_tolerance
                )
                _command_confirmed = _report_readable and not _command_diverged

                # A device holding what it was told has acknowledged it, even
                # when the state event that would have said so was suppressed.
                if trv.calibration_received is False and _command_confirmed:
                    _LOGGER.debug(
                        "better_thermostat %s: TRV %s device confirms the last "
                        "calibration command (%s), releasing the write gate",
                        self.device_name,
                        entity_id,
                        _last_sent,
                    )
                    trv.calibration_received = True

                if _calibration is not None and trv.calibration_received is True:
                    # INTENT: the value asked for before the adapter's own
                    # clamp. A device resting at a limit it declared keeps
                    # reporting the clamped command, so comparing the
                    # intent against the command would rewrite it every
                    # cycle. Both intent values come off the same step
                    # grid, so they compare exactly; only the report lives
                    # on the device's grid and needs the tolerance.
                    _last_requested = trv.last_calibration_requested
                    if _last_requested is None:
                        _last_requested = _last_sent
                    if float(_last_requested) != _calibration or _command_diverged:
                        if _released_during_cycle(self, entity_id):
                            return True
                        # A deferred offset re-derives on the next control cycle
                        # once the slot is free again.
                        if _consume_budget(self, entity_id, "offset"):
                            _LOGGER.debug(
                                "better_thermostat %s: TO TRV set_local_temperature_calibration: %s from: %s to: %s (device reports %s)",
                                self.device_name,
                                entity_id,
                                _last_sent,
                                _calibration,
                                _current_calibration,
                            )
                            if await set_calibration_offset(
                                self, entity_id, _calibration
                            ):
                                trv.calibration_received = False
                                trv.calibration_write_generation += 1
                                trv.announce_command_moved()
                                self.task_manager.create_task(
                                    check_calibration(
                                        self,
                                        entity_id,
                                        trv.calibration_write_generation,
                                    ),
                                    name=f"bt_check_calibration_{entity_id}",
                                )
                        else:
                            _schedule_budget_retry(
                                self,
                                entity_id,
                                _budget_remaining(self, entity_id, "offset"),
                            )
                    elif _command_confirmed and _offset_entity_reports_an_offset(
                        _offset_state
                    ):
                        # The device holds the offset the room asks for, so a
                        # write that raised on its way there is over.
                        _end_write_outage(self, entity_id, "offset")

                follow_calibration_offset_at_limit(
                    self,
                    entity_id,
                    _calibration,
                    _current_calibration if _offset_report_live else None,
                    resolve_offset_bounds(snapshot.trvs.get(entity_id)),
                    effective_room_temperature(self),
                    _offset_at_limit,
                )

            # set new target temperature
            _safety_overrode_setpoint = False
            if _temperature is not None:
                _raw_temperature = float(_temperature)
                _temperature = _through_safety_hull(
                    snapshot, entity_id, setpoint=_raw_temperature
                ).setpoint
                _safety_overrode_setpoint = _temperature != _raw_temperature
            if _temperature is not None:
                # The device holds the value the delegate sends, on its own
                # step and inside its range, so that value is the one
                # compared with the device's report and recorded as sent.
                _temperature = setpoint_on_device_grid(self, entity_id, _temperature)
            # Safety-relevant writes, the frost floor and parking a device
            # for a room or a window that is off, bypass the write budget. A
            # device without an off mode is switched off by this very write.
            _safety_relevant_setpoint = _safety_overrode_setpoint or HVACMode.OFF in (
                _new_hvac_mode,
                trv_desired.hvac_mode,
            )
            # They also hold whatever was turned on the device meanwhile, but
            # for one case: a turn on a device configured to carry the room's
            # mode on its setpoint switches an off room on, so with no window
            # or door open it is a press like any other.
            _write_over_turn = _safety_relevant_setpoint and (
                _safety_overrode_setpoint
                or trv_desired.suppression is not None
                or not advanced_flag(_advanced, CONF_NO_OFF_SYSTEM_MODE)
            )
            _live_setpoint_trv = self.hass.states.get(entity_id)
            if _live_setpoint_trv is not None and not trv_report_is_unreadable(
                self, entity_id, _live_setpoint_trv
            ):
                _trv = _live_setpoint_trv
                _current_set_temperatures = get_current_set_temperatures(
                    self, _trv, "controlling()"
                )
            if _temperature is not None and (
                _new_hvac_mode != HVACMode.OFF or _trv_has_no_off
            ):
                # RAMSES set_hvac_mode(heat) is a no-op. A temperature write is
                # forced while the zone's mode still holds the OFF threshold,
                # even if the reported target temperature already matches. A
                # zone off through the system-wide HeatingOff keeps its own
                # setpoint in its mode and gets no forced write.
                _ramses_off_setpoint = (
                    ramses_cc.zone_mode_off_setpoint(_trv)
                    if self.real_trvs[entity_id].integration == "ramses_cc"
                    and _reported_hvac_mode == HVACMode.OFF
                    and trv_desired.hvac_mode == HVACMode.HEAT
                    else None
                )
                _ramses_restoring_heat = _ramses_off_setpoint is not None

                # Tolerance-based comparison: the outbound value lies on the
                # device step grid, the read-back values on the 0.01 grid, so
                # exact set membership would re-send identical setpoints.
                if not _write_over_turn and _setpoint_turned_during_cycle(
                    self, entity_id
                ):
                    _LOGGER.debug(
                        "better_thermostat %s: TRV %s was turned during the cycle, "
                        "leaving the turn for the end of the cycle to read",
                        self.device_name,
                        entity_id,
                    )
                elif (
                    not matches_any_setpoint(
                        as_published_setpoint(
                            _temperature, _trv, self.hass.config.units.temperature_unit
                        ),
                        _current_set_temperatures,
                    )
                    or _ramses_restoring_heat
                ):
                    if _released_during_cycle(self, entity_id):
                        return True
                    trv = self.real_trvs[entity_id]
                    # A zone whose mode holds the OFF threshold has not taken
                    # the writes, whatever its target temperature reports.
                    _follow_unapplied_setpoint(
                        self,
                        entity_id,
                        _trv,
                        _temperature,
                        {_ramses_off_setpoint}
                        if _ramses_off_setpoint is not None
                        else _current_set_temperatures,
                    )
                    # Everything but a safety-relevant write waits for the
                    # next slot and converges via the scheduled retry.
                    if _consume_budget(
                        self, entity_id, "setpoint", bypass=_safety_relevant_setpoint
                    ):
                        if _ramses_restoring_heat:
                            _LOGGER.debug(
                                "better_thermostat %s: Forcing RAMSES zone %s temperature write "
                                "to restore HEAT despite matching reported setpoint",
                                self.device_name,
                                entity_id,
                            )
                        if _current_set_temperatures:
                            trv.unapplied_setpoint_writes += 1
                        old = trv.commanded_setpoint
                        _LOGGER.debug(
                            "better_thermostat %s: TO TRV set_temperature: %s from: %s to: %s",
                            self.device_name,
                            entity_id,
                            old,
                            _temperature,
                        )
                        trv.commanded_setpoint = _temperature
                        trv.remember_setpoint_written(_temperature)
                        try:
                            _tvr_has_quirk = await log_quirk_write(
                                trv.write_log,
                                "temperature",
                                _temperature,
                                override_set_temperature(self, entity_id, _temperature),
                            )
                            if _tvr_has_quirk is False:
                                await set_temperature(self, entity_id, _temperature)
                        finally:
                            # The delegate records the value it sent after its
                            # own rounding and clamping, which is the one the
                            # device can echo, and records it before the call
                            # goes out. Only writes of this path are
                            # remembered: maintenance drives the device through
                            # the delegate and nothing confirms those writes.
                            trv.remember_setpoint_written(trv.commanded_setpoint)
                            # Every write is watched on its own: a watchdog
                            # still waiting on an earlier write steps aside for
                            # this one rather than holding the channel for a
                            # command the device may never report. A call that
                            # raises may still have reached the device, and the
                            # earlier watchdog has already stepped aside, so
                            # this write is watched either way.
                            trv.target_temperature_received = False
                            self.task_manager.create_task(
                                check_target_temperature(
                                    self,
                                    entity_id,
                                    trv.last_setpoint_write_id,
                                    trv.commanded_setpoint,
                                ),
                                name=f"bt_check_target_temp_{entity_id}",
                            )
                    else:
                        # A deferred setpoint re-derives on the catch-up cycle
                        # once the slot is free again. Falling through to the
                        # shared exit keeps the settle sleep outside the lock,
                        # so a deferred TRV does not serialise the others.
                        _schedule_budget_retry(
                            self,
                            entity_id,
                            _budget_remaining(self, entity_id, "setpoint"),
                        )
                else:
                    # The device already holds what the room wants, whoever
                    # put it there: a knob turned while the room was off can
                    # land on the setpoint the room asks for once it heats
                    # again. That value is BT's own from here on.
                    self.real_trvs[entity_id].remember_setpoint_held(_temperature)
                    clear_unapplied_setpoint(self, entity_id)
                    _end_write_outage(self, entity_id, "temperature")

        # Watchdog heartbeat: the control loop demonstrably ran.
        _stamp_heartbeat(self)

        # Let TRV state updates propagate before accepting new state events
        await wait_for_ha_timer(self.hass, TRV_STATE_SETTLE_S)
        return True
    finally:
        if _suppression_owned:
            self.real_trvs[entity_id].ignore_trv_states = False


def _setpoint_held_within_step(
    self: BetterThermostat,
    entity_id: str,
    state: State,
    value: float | None,
    reported: set[float],
) -> bool:
    """Whether the device reports ``value`` within one of its setpoint steps.

    A device that truncates a write onto its step, or snaps it onto a grid
    of its own, reports a value it took up to one step away from the one
    written. Such a report is the write taken, not refused.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    state : State
        The TRV's state the report was read from
    value : float | None
        The setpoint in °C, None when there is none to look for
    reported : set[float]
        The setpoints in °C the device reports

    Returns
    -------
    bool
        True when a reported setpoint lies within a step of ``value``
    """
    if value is None:
        return False
    trv = self.real_trvs[entity_id]
    step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    return matches_any_setpoint(
        as_published_setpoint(value, state, self.hass.config.units.temperature_unit),
        reported,
        tolerance=step + SETPOINT_MATCH_TOLERANCE,
    )


def _follow_unapplied_setpoint(
    self: BetterThermostat,
    entity_id: str,
    state: State,
    wanted: float,
    reported: set[float],
) -> None:
    """Follow the run of setpoint writes a device has not taken.

    Called when a control cycle finds the device off the setpoint it wants.
    A device that holds, within a step, the value wanted or the one last
    written has taken the writes so far, and the run ends. A device off both
    is still in the run, and a run that has reached its limit is reported.
    An unreadable report tells neither.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    state : State
        The TRV's state the report was read from
    wanted : float
        The setpoint in °C the cycle wants, on the device's grid
    reported : set[float]
        The setpoints in °C the device reports
    """
    if not reported:
        return
    trv = self.real_trvs[entity_id]
    if _setpoint_held_within_step(
        self, entity_id, state, wanted, reported
    ) or _setpoint_held_within_step(
        self, entity_id, state, trv.commanded_setpoint, reported
    ):
        clear_unapplied_setpoint(self, entity_id)
        return
    if trv.unapplied_setpoint_writes >= SETPOINT_UNAPPLIED_WRITES_LIMIT:
        report_unapplied_setpoint(
            self,
            entity_id,
            wanted,
            min(reported),
            _write_interval_seconds(self, trv, "setpoint"),
        )


def _setpoint_turned_during_cycle(self: BetterThermostat, entity_id: str) -> bool:
    """Return whether the TRV was turned to another setpoint during this cycle.

    The cycle decides what to write before it reaches the device, and the
    inbound handler stands down until the cycle ends, so a turn at the device
    in between is known only as a held report. A device that reported during
    the cycle and now holds a setpoint other than the one it held before, and
    one Better Thermostat did not write, holds such a turn: writing the
    decision over it would leave the end of the cycle nothing to read.

    A device under a child lock is turned back whatever it holds. A device
    that came back inside the cycle, or was switched on inside it, holds its
    own setpoint, not a turn: the inbound handler takes neither as a press.
    """
    trv = self.real_trvs[entity_id]
    unread = trv.unread_report
    if unread is None or advanced_flag(trv.advanced, CONF_CHILD_LOCK):
        return False
    if (
        trv.switched_on_during_cycle
        or unread.hvac_mode_before == HVACMode.OFF
        or (
            unread.state_before is not None
            and unread.state_before.state == HVACMode.OFF
        )
    ):
        return False
    before = read_setpoint_celsius(
        self, unread.state_before, TRV_SETPOINT_KEYS, "control_trv()"
    )
    live = self.hass.states.get(entity_id)
    reported = read_setpoint_celsius(self, live, TRV_SETPOINT_KEYS, "control_trv()")
    if before is None or reported is None or reported == before:
        return False
    return reports_written_setpoint(self, entity_id, trv, live) is False


def _mode_switched_during_cycle(
    self: BetterThermostat, entity_id: str, trv: Trv, reported_mode: str
) -> bool:
    """Return whether the TRV was switched to another mode during this cycle.

    The counterpart of :func:`_setpoint_turned_during_cycle` for the mode: the
    device reported during the cycle, and the mode it reports is neither the
    one it reported before nor the one Better Thermostat last sent it. Only a
    mode the inbound handler reads as heat or off counts: the end of the
    cycle ignores any other, so a write skipped for it would not follow.
    """
    unread = trv.unread_report
    if unread is None or advanced_flag(trv.advanced, CONF_CHILD_LOCK):
        return False
    if mode_remap(self, entity_id, reported_mode, True) not in (
        HVACMode.OFF,
        HVACMode.HEAT,
    ):
        return False
    before = unread.state_before
    if before is None or before.state in UNAVAILABLE_OR_UNKNOWN_STATES:
        return False
    if reported_mode in UNAVAILABLE_OR_UNKNOWN_STATES:
        return False
    return reported_mode not in (before.state, trv.last_hvac_mode)


def _watchdog_state_unreadable(
    state: State | None, *, state_unknown_as_available: bool
) -> bool:
    """Return whether a write watchdog should treat ``state`` as unavailable."""
    return (
        state is None
        or state.state == STATE_UNAVAILABLE
        or (state.state == STATE_UNKNOWN and not state_unknown_as_available)
    )


async def check_system_mode(self: BetterThermostat, entity_id: str) -> bool:
    """Wait for TRV to confirm HVAC mode change, timeout after 6 minutes.

    Re-reads the TRV's live entity state on every report it sends until it
    matches last_hvac_mode or timeout is reached. A match counts once no
    contradicting report arrives within the settle window, and no window
    starts once the timeout has passed. Sets
    system_mode_received flag when complete. Reading the live state directly
    avoids depending on the
    internal hvac_mode cache, which is not refreshed while state events are
    suppressed (control cycle) or when child lock is configured.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to check

    Returns
    -------
    bool
        Always returns True
    """
    _timed_out = False
    _settled = False
    _confirming = False
    trv = self.real_trvs[entity_id]
    state_unknown_as_available = trv_state_unknown_as_available(self, entity_id)

    def _mode_matches(state: State | None) -> bool:
        # A device whose quirk reads `unknown` as operating cannot report the
        # mode back: the mode it is in is not one the climate entity
        # describes. Waiting for a match it will never make would hold the
        # write open for the full confirmation budget and then warn about a
        # device that is doing exactly what it was told.
        return state is not None and (
            state.state == trv.last_hvac_mode
            or (state.state == STATE_UNKNOWN and state_unknown_as_available)
        )

    with HaDeadline(self.hass, WRITE_CONFIRM_TIMEOUT_S) as _deadline:
        while True:
            _trv_state = self.hass.states.get(entity_id)
            if _watchdog_state_unreadable(
                _trv_state, state_unknown_as_available=state_unknown_as_available
            ):
                _LOGGER.debug(
                    "better_thermostat %s: %s became unavailable during check_system_mode",
                    self.device_name,
                    entity_id,
                )
                _settled = _confirming
                break
            assert _trv_state is not None
            if _mode_matches(_trv_state):
                if _confirming:
                    # A device seen holding the mode last sent has taken it, also
                    # when its report did not reach the inbound handler.
                    if _trv_state.state == trv.last_hvac_mode_sent:
                        trv.last_hvac_mode_sent = None
                    _settled = True
                    break
                if _deadline.passed:
                    # A device that keeps leaving the mode and returning
                    # gets no settle window after the watchdog's deadline.
                    _LOGGER.warning(
                        "better_thermostat %s: TRV %s did not hold the system mode "
                        "%s for %ss within %ss of the write; the write stays "
                        "unconfirmed",
                        self.device_name,
                        entity_id,
                        trv.last_hvac_mode,
                        WRITE_CONFIRM_SETTLE_SECONDS,
                        WRITE_CONFIRM_TIMEOUT_S,
                    )
                    break
                _confirming = not await wait_for_change(
                    self.hass,
                    (entity_id,),
                    WRITE_CONFIRM_SETTLE_SECONDS,
                    accept=lambda state: not _mode_matches(state),
                )
                continue
            _was_confirming = _confirming
            _confirming = False
            if _timed_out:
                _LOGGER.warning(
                    "better_thermostat %s: TRV %s did not confirm the system mode change "
                    "after %ss (wrote=%s, last reported=%s); a control cycle that "
                    "finds it off the command writes it again",
                    self.device_name,
                    entity_id,
                    WRITE_CONFIRM_TIMEOUT_S,
                    trv.last_hvac_mode,
                    _trv_state.state,
                )
                _settled = _was_confirming
                break
            _timed_out = not await wait_for_change(
                self.hass,
                (entity_id,),
                _deadline,
                subscribe=trv.subscribe_command_moved,
            )
    if not _settled:
        await wait_for_ha_timer(self.hass, WRITE_CONFIRM_SETTLE_SECONDS)
    trv.system_mode_received = True
    return True


async def check_target_temperature(
    self: BetterThermostat, entity_id: str, write_id: int, setpoint: float | None
) -> bool:
    """Wait for TRV to confirm target temperature change, timeout after 6 minutes.

    Re-reads the TRV's temperature (and target_temp_low, when range mode is
    supported) attribute on every report and every newer setpoint write
    until either matches the awaited
    command within SETPOINT_MATCH_TOLERANCE or timeout is reached. Sets
    target_temperature_received flag when complete. The command is fixed when the
    watchdog is started: valve maintenance writes through the same delegate
    and moves ``commanded_setpoint`` on without going through the control
    path, so a maintenance value must not be able to confirm a control
    write. The id that command went out under is fixed with it, so the
    confirmation retires that write and the ones before it and leaves
    anything written while the wait ran. An unreadable setpoint ends the
    wait without confirming one. A device that goes unreadable while a match
    settles has not held the match for that window: the window starts again
    once the device can be read. No window starts once the timeout has
    passed, so a match interrupted then ends the wait unconfirmed.

    Each control write starts a watchdog of its own. Once a newer write has
    gone out, this one no longer speaks for the channel: it still records a
    report of its own command as confirmed, but otherwise ends without
    waiting for the timeout, and only the watchdog of the newest write
    releases ``target_temperature_received``.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to check
    write_id : int
        Id of the write this watchdog was started for
    setpoint : float | None
        The value that write sent, in °C

    Returns
    -------
    bool
        Always returns True
    """
    _timed_out = False
    _logged = False
    _settled = False
    _confirming = False
    trv = self.real_trvs[entity_id]
    _awaited_setpoint = setpoint
    _awaited_write_id = write_id
    state_unknown_as_available = trv_state_unknown_as_available(self, entity_id)
    _unit = self.hass.config.units.temperature_unit

    def _expected_setpoint() -> float | None:
        # A device found to hold less than its published maximum while the
        # wait ran confirms the write with the setpoint it holds instead.
        return (
            None
            if _awaited_setpoint is None
            else min(_awaited_setpoint, trv.setpoint_ceiling)
        )

    def _holds_awaited(state: State | None) -> bool:
        if state is None:
            return False
        # A RAMSES zone whose mode holds the OFF threshold has not taken a
        # heating setpoint, whatever its target temperature reports.
        if (
            trv.integration == "ramses_cc"
            and ramses_cc.zone_mode_off_setpoint(state) is not None
        ):
            return False
        return matches_any_setpoint(
            as_published_setpoint(_expected_setpoint(), state, _unit),
            get_current_set_temperatures(self, state, "check_target_temperature()"),
        )

    def _ends_settling(state: State | None) -> bool:
        # An unavailable entity can keep the setpoint it last reported, which
        # says nothing about what the device holds meanwhile.
        return _watchdog_state_unreadable(
            state, state_unknown_as_available=state_unknown_as_available
        ) or not _holds_awaited(state)

    with HaDeadline(self.hass, WRITE_CONFIRM_TIMEOUT_S) as _deadline:
        while True:
            _trv_state = self.hass.states.get(entity_id)
            if _watchdog_state_unreadable(
                _trv_state, state_unknown_as_available=state_unknown_as_available
            ):
                _LOGGER.debug(
                    "better_thermostat %s: %s became unavailable during check_target_temperature",
                    self.device_name,
                    entity_id,
                )
                _settled = _confirming
                break
            assert _trv_state is not None
            # See get_current_set_temperatures() docstring for why we accept a
            # match on either the single-setpoint or range-low attribute.
            _current_set_temperatures = get_current_set_temperatures(
                self, _trv_state, "check_target_temperature()"
            )
            if not _logged:
                _logged = True
                _LOGGER.debug(
                    "better_thermostat %s: %s / check_target_temp / _last: %s - _current: %s",
                    self.device_name,
                    entity_id,
                    _awaited_setpoint,
                    _current_set_temperatures,
                )
            # An empty set (no readable setpoint) ends the wait without a
            # confirmation, so the writes the device may still hold stay
            # remembered; a non-empty set is matched with a tolerance because
            # written and read-back setpoints lie on different float rounding
            # grids.
            if not _current_set_temperatures:
                _settled = _confirming
                break
            if _holds_awaited(_trv_state):
                if _confirming:
                    trv.remember_setpoint_confirmed(
                        _expected_setpoint(),
                        _awaited_write_id,
                        answering=_awaited_setpoint,
                        superseded_until=self.clock.monotonic()
                        + SUPERSEDED_SETPOINT_ECHO_SECONDS,
                    )
                    if trv.last_setpoint_write_id == _awaited_write_id:
                        clear_unapplied_setpoint(self, entity_id)
                    _settled = True
                    break
                if _deadline.passed:
                    # A device that keeps interrupting the match gets no
                    # settle window after the watchdog's deadline, so the
                    # write ends unconfirmed and stays remembered.
                    if trv.last_setpoint_write_id == _awaited_write_id:
                        _LOGGER.warning(
                            "better_thermostat %s: TRV %s did not hold the target "
                            "temperature %s for %ss within %ss of the write; the "
                            "write stays unconfirmed",
                            self.device_name,
                            entity_id,
                            _awaited_setpoint,
                            WRITE_CONFIRM_SETTLE_SECONDS,
                            WRITE_CONFIRM_TIMEOUT_S,
                        )
                    break
                _confirming = not await wait_for_change(
                    self.hass,
                    (entity_id,),
                    WRITE_CONFIRM_SETTLE_SECONDS,
                    accept=_ends_settling,
                )
                continue
            _was_confirming = _confirming
            _confirming = False
            if trv.last_setpoint_write_id != _awaited_write_id:
                _LOGGER.debug(
                    "better_thermostat %s: a newer setpoint write superseded the one "
                    "%s was being watched for, leaving the channel to its watchdog",
                    self.device_name,
                    entity_id,
                )
                return True
            if _timed_out:
                _LOGGER.warning(
                    "better_thermostat %s: TRV %s did not confirm the target temperature "
                    "after %ss (wrote=%s, last reported=%s); a control cycle that "
                    "finds it off the command writes it again",
                    self.device_name,
                    entity_id,
                    WRITE_CONFIRM_TIMEOUT_S,
                    _awaited_setpoint,
                    _current_set_temperatures,
                )
                # The device holds what it reports in place of the write, the
                # write as a device with a lower ceiling than it publishes took
                # it, so that value coming back is no press. The write stays the
                # command and on the wire: the device may still apply it, and the
                # next cycle still finds the device off the command. A write of
                # the published maximum held one step lower is the exception: that
                # step is the device's ceiling, and later writes go out at it. A
                # device valve maintenance drove elsewhere meanwhile reports that
                # drive, which answers no write.
                _held_setpoint = read_setpoint_celsius(
                    self, _trv_state, TRV_SETPOINT_KEYS, "check_target_temperature()"
                )
                if (
                    _held_setpoint is not None
                    and trv.commanded_setpoint == _awaited_setpoint
                    and not trv.learn_setpoint_ceiling(
                        _awaited_setpoint,
                        _held_setpoint,
                        normalize_step(
                            trv.target_temp_step or self.bt_target_temperature_step
                        ),
                    )
                ):
                    trv.remember_setpoint_confirmed(
                        _held_setpoint, trv.confirmed_write_id
                    )
                _settled = _was_confirming
                break
            _timed_out = not await wait_for_change(
                self.hass,
                (entity_id,),
                _deadline,
                subscribe=trv.subscribe_command_moved,
            )
    if not _settled:
        await wait_for_ha_timer(self.hass, WRITE_CONFIRM_SETTLE_SECONDS)

    if trv.last_setpoint_write_id == _awaited_write_id:
        trv.target_temperature_received = True
    return True


async def check_calibration(
    self: BetterThermostat, entity_id: str, generation: int = 0
) -> bool:
    """Wait for TRV to confirm a calibration offset write, timeout after 6 minutes.

    Re-reads the device's reported offset on every report of the TRV or of
    its calibration entity, and on every newer offset command, until it is
    within
    the device's own step tolerance of the value last written, or the
    timeout is reached. Sets calibration_received when complete: the
    write gate only re-asserts an offset once that flag is back, so a
    device that never acknowledges is re-asserted once per timeout
    window instead of once per control cycle.

    The reported value is deliberately not adopted as the last written
    one — that record is the integrator base the next offset is computed
    from, and taking the device's report for it would make a dropped
    write look confirmed.

    The release happens in a finally block. The mode and setpoint
    channels write regardless of their flag, but the offset write only
    goes out while calibration_received is True, so a watchdog that ended
    on an adapter error or a cancellation would silence the channel for
    the lifetime of the entity.

    Only the watchdog whose generation is still the TRV's current one
    releases the flag. A control cycle can confirm a command in-cycle and
    write a newer offset while an earlier watchdog is still winding down;
    releasing the gate from that earlier watchdog would open the channel
    for a command that is still in flight and turn one re-assert per
    confirmation window into one per write-budget slot.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to check
    generation : int, optional
        Identity of the offset command this watchdog was armed for

    Returns
    -------
    bool
        Always returns True
    """
    _timed_out = False
    trv = self.real_trvs[entity_id]
    _tolerance = _calibration_match_tolerance(self, entity_id)
    _watched = [entity_id]
    if trv.local_temperature_calibration_entity is not None:
        _watched.append(trv.local_temperature_calibration_entity)
    try:
        with HaDeadline(self.hass, WRITE_CONFIRM_TIMEOUT_S) as _deadline:
            while True:
                if trv.calibration_write_generation != generation:
                    _LOGGER.debug(
                        "better_thermostat %s: a newer calibration command superseded "
                        "the one %s was being watched for, leaving the write gate to "
                        "its watchdog",
                        self.device_name,
                        entity_id,
                    )
                    return True
                _trv_state = self.hass.states.get(entity_id)
                if _trv_state is None or _trv_state.state in (
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                ):
                    _LOGGER.debug(
                        "better_thermostat %s: %s became unavailable during check_calibration",
                        self.device_name,
                        entity_id,
                    )
                    break
                _reported = convert_to_float(
                    str(await get_calibration_offset(self, entity_id)),
                    self.device_name,
                    "check_calibration()",
                )
                if (
                    _reported is not None
                    and abs(_reported - trv.last_calibration) <= _tolerance
                ):
                    break
                if _timed_out:
                    _LOGGER.warning(
                        "better_thermostat %s: TRV %s did not confirm the calibration offset "
                        "after %ss (wrote=%s, last reported=%s); a control cycle that "
                        "finds it off the command writes it again",
                        self.device_name,
                        entity_id,
                        WRITE_CONFIRM_TIMEOUT_S,
                        trv.last_calibration,
                        _reported,
                    )
                    break
                _timed_out = not await wait_for_change(
                    self.hass,
                    _watched,
                    _deadline,
                    subscribe=trv.subscribe_command_moved,
                )
        await wait_for_ha_timer(self.hass, CALIBRATION_CONFIRM_SETTLE_SECONDS)
    finally:
        if trv.calibration_write_generation == generation:
            trv.calibration_received = True
    return True
