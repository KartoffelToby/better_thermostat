"""
PID controller for Better Thermostat calibration.

Goals:
- Provide a classic PID controller with fixed gains for temperature control.
- Compute valve opening percentage based on temperature error and trends.

Notes
-----
- This module only computes recommendations; writing to the device stays in adapters/controlling.
- Per-room state (EMA, hysteresis, rate limit) is owned by the caller and passed
  in explicitly; the ``StateManager`` is the single source of truth.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import logging
import math
from time import monotonic
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypedDict

from ...core.calibrator import CalibratorHealth
from ...core.watchdog import CONTROL_TICK_S
from ..helpers import regulation_target
from .state_key import StateKey, bucket_tag_of

if TYPE_CHECKING:
    from ...climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# Upper bound for one integration step. Control cycles nominally run every
# few minutes; 600 s covers two 5-minute cycles, so a single missed cycle
# still integrates fully while a stale ``pid_last_time`` (calibrator
# switched away and back hours later) cannot wind the integrator up in one
# giant step.
MAX_DT_S = 600.0

# The interval ``PIDParams.d_smoothing_alpha`` is defined over: a new
# reading gets that weight after one recompute tick. Over a shorter or
# longer interval the weight follows the same first-order filter, so the
# smoothed measurement moves at the same rate per second however closely
# the control cycles follow one another.
D_SMOOTHING_INTERVAL_S = CONTROL_TICK_S


class PIDDebugInfo(TypedDict, total=False):
    """Debug information from PID controller."""

    mode: str
    error: str
    dt_s: float | None
    e_K: float | None
    p: float | None
    i: float | None
    d: float | None
    u: float | None
    kp: float | None
    ki: float | None
    kd: float | None
    anti_windup_blocked: bool
    held_by_delta: bool
    slope_in: float | None
    slope_ema: float | None
    meas_current_used: float | None
    meas_external_raw: float | None
    meas_trv_C: float | None
    meas_smooth_C: float | None
    d_meas_per_s: float | None
    hold_time_rem: int


# --- PID State -----------------------------------------------


@dataclass
class PIDState:
    """State of the PID controller of one TRV.

    The loop entry of a TRV, keyed by :func:`build_pid_loop_key`, carries
    the integral, the measurement chain, the timestamps and the last output
    across target changes, together with the gains set by hand. A gain not
    set by hand is ``None`` and the default applies.

    A store written by an older release may also hold bucket entries, one
    per 0.5 °C target (``{loop key}:t<bucket>``), with the gains its
    auto-tuning learned there and an ``auto_tune`` flag.
    :func:`pid_loop_state` reads them once to carry the gains set by hand
    over, and the caller then drops them.
    """

    # PID-State
    pid_integral: float = 0.0
    pid_last_meas: float | None = None
    pid_last_error: float | None = None
    pid_last_time: float = 0.0
    pid_kp: float | None = None
    pid_ki: float | None = None
    pid_kd: float | None = None
    # The auto-tuning flag an older release stored. Its bucket entries are
    # read for it (see :func:`pid_loop_state`); a loop entry this release
    # writes carries it off, so an older release keeps the gains set by hand.
    auto_tune: bool | None = None
    # Written every cycle and stored, so the stored format other releases
    # read keeps its key; no calculation reads it.
    last_error_sign: int | None = None
    previous_abs_error: float | None = None
    last_abs_error: float | None = None
    # Smoothing
    ema_slope: float | None = None
    # Slew-rate limiter
    last_percent: float = 0.0
    # Hold-time
    last_output_change_ts: float = 0.0
    last_target_temperature: float | None = None


# --- PID Parameters -----------------------------------------------

DEFAULT_PID_KP = 60.0
DEFAULT_PID_KI = 0.01
# Kd is in %·s/K and acts on the smoothed room temperature, so its
# derivative time is Td = Kd / Kp = 33 s at the defaults. Against a 300 s
# control cycle and a room that moves about 1 K/h, the D term adds well
# under 1 % of opening, and the controller behaves as a PI controller.
# PI is the usual choice for room temperature control. A D term that acted
# would need Td of several minutes (Kd above 10 000 at Kp 60); then every
# 0.1 K step of the room sensor would kick the valve by several percent.
# The default keeps D small on purpose; Kd stays settable for a room that
# wants damping.
DEFAULT_PID_KD = 2000.0
# Smallest change of opening, in percentage points, that is sent to the TRV.
# Every write is a radio message and, on a battery TRV, a motor start; in the
# benchmark's measured rooms 3 points halve the writes against 1 point while
# the comfort score stays within 0.002. Fully closed and the maximum opening
# are not held by the delta; a new target and a change past
# big_change_threshold_percent pass the hold time as well.
DEFAULT_PID_MIN_WRITE_DELTA_PERCENT = 3.0

type PidGain = Literal["kp", "ki", "kd"]
# The range a gain may hold, set by hand through its number or loaded from the
# store. A gain outside it is a poisoned state and goes back to its default.
PID_GAIN_LIMITS: Final[Mapping[PidGain, tuple[float, float]]] = MappingProxyType(
    {"kp": (0.0, 1000.0), "ki": (0.0, 100.0), "kd": (0.0, 10000.0)}
)


def pid_gain(state: PIDState, gain: PidGain) -> float | None:
    """Return the value of one PID gain set by hand.

    Parameters
    ----------
    state : PIDState
        the PID state holding the gain
    gain : PidGain
        which gain to read

    Returns
    -------
    float | None
        the gain, or None while the configured default applies
    """
    if gain == "kp":
        return state.pid_kp
    if gain == "ki":
        return state.pid_ki
    return state.pid_kd


def set_pid_gain(state: PIDState, gain: PidGain, value: float | None) -> None:
    """Set one PID gain; None hands it back to the configured default.

    Parameters
    ----------
    state : PIDState
        the PID state holding the gain
    gain : PidGain
        which gain to set
    value : float | None
        the new gain
    """
    if gain == "kp":
        state.pid_kp = value
    elif gain == "ki":
        state.pid_ki = value
    else:
        state.pid_kd = value


@dataclass
class PIDParams:
    """Configuration parameters for the PID computation.

    Contains all tuning options used by the PID controller.
    """

    # PID-Parameter
    kp: float = DEFAULT_PID_KP
    ki: float = DEFAULT_PID_KI
    kd: float = DEFAULT_PID_KD
    # Integrator clamp (anti-windup) in percentage points
    i_min: float = -100.0
    i_max: float = 100.0
    # Derivative on measurement
    d_on_measurement: bool = True
    # Weight of a new reading in the D channel's smoothed measurement after
    # D_SMOOTHING_INTERVAL_S; shorter intervals give it proportionally less.
    d_smoothing_alpha: float = 0.5
    # Hold-time
    min_hold_time_s: float = 300.0
    big_change_threshold_percent: float = 33.0
    # Send-on-delta: once the hold time has passed, a new opening is sent
    # only when it differs from the one last sent by at least this many
    # percentage points. The integral keeps integrating while a change is
    # held, so a lasting error still reaches the delta.
    min_write_delta_percent: float = DEFAULT_PID_MIN_WRITE_DELTA_PERCENT


# --- Helper Functions -----------------------------------------------


def _held_by_delta(
    params: PIDParams,
    state: PIDState,
    percent: float,
    max_opening: float,
    *,
    forced: bool,
) -> bool:
    """Return whether a new opening stays unsent because its change is small.

    The opening last sent is kept when the new one differs from it by at
    least one whole percent but less than ``min_write_delta_percent``. A
    forced change, the first cycle, a move to fully closed or to the
    maximum opening, and an opening last sent above the maximum opening are
    sent.
    """
    if forced or state.last_output_change_ts == 0:
        return False
    if round(state.last_percent) > round(max_opening):
        return False
    candidate = round(max(0.0, min(100.0, percent)))
    change = abs(candidate - round(state.last_percent))
    if change < 1 or change >= params.min_write_delta_percent:
        return False
    return 0 < candidate < round(max_opening)


def _r(value: float | None, decimals: int = 2) -> float | None:
    """Round to decimals if not None."""
    return round(value, decimals) if value is not None else None


def _cycle_interval_s(state: PIDState, now: float) -> float:
    """Return the seconds since the previous cycle, bounded to [1, MAX_DT_S].

    A stale ``pid_last_time`` (calibrator switched away and back hours
    later) would otherwise produce a huge interval and wind the integrator
    up in one step.
    """
    return min(max(_elapsed_s(state, now), 1.0), MAX_DT_S)


def _elapsed_s(state: PIDState, now: float) -> float:
    """Return the seconds since the previous cycle, zero without one.

    Unlike :func:`_cycle_interval_s` the interval is not raised to a
    second: the smoothing of the D channel advances by the time that
    actually passed, so cycles a fraction of a second apart move it by
    that fraction.
    """
    if state.pid_last_time <= 0:
        return 0.0
    return max(0.0, now - state.pid_last_time)


def _smoothed_measurement(
    params: PIDParams, state: PIDState, reading: float, dt: float
) -> float:
    """Blend a reading into the D channel's smoothed measurement.

    The weight of the reading grows with the time since the previous
    cycle: ``d_smoothing_alpha`` after :data:`D_SMOOTHING_INTERVAL_S`, less
    after a shorter interval. Two cycles a second apart therefore move the
    smoothed value by a second's worth, and the derivative computed from it
    stays bounded however small ``dt`` gets. Without a previous measurement
    or its timestamp the reading is taken as it is.
    """
    previous = state.pid_last_meas
    if previous is None or state.pid_last_time <= 0:
        return reading
    alpha = max(0.0, min(1.0, params.d_smoothing_alpha))
    weight = 1.0 - (1.0 - alpha) ** (dt / D_SMOOTHING_INTERVAL_S)
    return (1.0 - weight) * previous + weight * reading


# --- PID Computation -----------------------------------------------


def _forget_stamps_from_a_previous_uptime(state: PIDState, now: float) -> None:
    """Drop the stored stamps when they lie ahead of this cycle's clock.

    The stamps are read from the monotonic clock, which counts from the
    host's boot and survives a restart of Home Assistant alone. After a
    host reboot the stored stamps lie ahead of it, and every interval
    measured against them comes out negative: the hold time would not
    elapse until the new uptime passes the old one.
    How long the host was down is unknown, so the stamps and the
    measurements they belong to restart as on a first cycle, the error
    and its sign from the last cycle among them. The integral
    and the gains are kept.
    """
    latest = max(state.pid_last_time, state.last_output_change_ts)
    if latest <= now:
        return
    state.pid_last_time = 0.0
    state.last_output_change_ts = 0.0
    state.pid_last_meas = None
    state.pid_last_error = None
    state.last_abs_error = None
    state.previous_abs_error = None
    state.last_error_sign = None


def observe_standby(
    params: PIDParams,
    state: PIDState,
    inp_room_temperature: float,
    now: float,
    inp_room_temperature_filtered: float | None = None,
) -> PIDState:
    """Track the measurement chain while actuation is suppressed.

    Bumpless transfer: during window-open or OFF the controller emits
    nothing, but ``pid_last_meas`` (the D-channel's smoothed measurement)
    and ``pid_last_time`` keep following the room. The first cycle after
    control resumes then sees a fresh measurement and a small ``dt`` —
    no derivative kick and no one-step integral jump computed from an
    hours-old timestamp. The integral itself stays frozen.
    """
    room_temperature = inp_room_temperature
    if inp_room_temperature_filtered is not None:
        room_temperature = inp_room_temperature_filtered

    _forget_stamps_from_a_previous_uptime(state, now)
    if params.d_on_measurement:
        state.pid_last_meas = _smoothed_measurement(
            params, state, room_temperature, _elapsed_s(state, now)
        )
    else:
        state.pid_last_meas = room_temperature
    state.pid_last_time = now
    return state


def compute_pid(
    params: PIDParams,
    inp_target_temperature: float,
    inp_room_temperature: float,
    inp_trv_temperature: float | None,
    inp_temperature_slope_K_per_min: float | None,
    key: str,
    inp_room_temperature_filtered: float | None = None,
    max_opening_percent: float = 100.0,
    *,
    state: PIDState,
    now: float | None = None,
    learning_paused: bool = False,
) -> tuple[float, PIDDebugInfo, PIDState]:
    """Compute PID-based valve opening percentage.

    Parameters
    ----------
    params:
        PID tuning parameters.
    inp_target_temperature:
        Target temperature.
    inp_room_temperature:
        Current external temperature.
    inp_trv_temperature:
        TRV internal temperature.
    inp_temperature_slope_K_per_min:
        Temperature slope.
    key:
        Unique key for state storage.
    inp_room_temperature_filtered:
        Optional EMA-filtered external temperature for learning.
    max_opening_percent:
        Maximum valve opening percentage; 100 leaves the valve uncapped.
    state:
        Mutable controller state, owned by the caller (typically read from
        and written back to the ``StateManager``).  It is mutated in place
        and returned.
    now:
        Monotonic timestamp of this cycle; defaults to ``time.monotonic()``.
        Callers with an injected clock pass their own reading so the
        controller shares the entity's time source.
    learning_paused:
        Whether learning is paused. The integral is held as it is, neither
        growing nor relieved, because the error of a paused room is not the
        valve's doing. P and D keep acting.

    Returns
    -------
    tuple[float, PIDDebugInfo, PIDState]
        ``(percent_open, debug_info, updated_state)``.

    The integration step ``dt`` derived from ``now - pid_last_time`` is
    clamped to :data:`MAX_DT_S` so a stale timestamp cannot produce one
    oversized integral step.
    """
    if now is None:
        now = monotonic()

    st = state
    _forget_stamps_from_a_previous_uptime(st, now)

    max_opening = max(0.0, min(100.0, float(max_opening_percent)))

    _LOGGER.debug(
        "better_thermostat PID: input for %s: target=%.1f current=%.1f trv=%.1f slope=%.3f kp=%.1f ki=%.3f kd=%.1f",
        key,
        inp_target_temperature,
        inp_room_temperature,
        inp_trv_temperature or 0.0,
        inp_temperature_slope_K_per_min or 0.0,
        st.pid_kp or 0.0,
        st.pid_ki or 0.0,
        st.pid_kd or 0.0,
    )

    # Determine effective current temperature (prefer EMA)
    room_temperature = inp_room_temperature
    if inp_room_temperature_filtered is not None:
        room_temperature = inp_room_temperature_filtered

    # Delta T
    delta_kelvin = inp_target_temperature - room_temperature
    e = delta_kelvin

    # Update previous_abs_error before setting current
    st.previous_abs_error = st.last_abs_error
    st.last_abs_error = abs(delta_kelvin)

    dt = _cycle_interval_s(st, now)

    # Initialize the learned gains once from the passed-in params
    kp = params.kp if st.pid_kp is None else st.pid_kp
    ki = params.ki if st.pid_ki is None else st.pid_ki
    kd = params.kd if st.pid_kd is None else st.pid_kd
    st.pid_kp, st.pid_ki, st.pid_kd = kp, ki, kd

    # Remove duplicate integrator update - only use conditional anti-windup below

    # Derivative
    d_term = 0.0
    meas_now: float | None = None
    smoothed: float | None = None
    d_meas: float | None = None

    if params.d_on_measurement:
        # Use effective current temperature (EMA) for derivative
        meas_now = room_temperature
        smoothed = _smoothed_measurement(params, st, meas_now, _elapsed_s(st, now))
        prev = st.pid_last_meas
        if prev is not None and st.pid_last_time > 0:
            d_meas = (smoothed - prev) / dt
            d_term = -kd * d_meas
        # The smoothed measurement is stored after the u calculation below
    # Derivative on error: use the previous cycle's stored error so a setpoint
    # change produces a derivative kick. This is what distinguishes the mode
    # from derivative-on-measurement above, where the setpoint term cancels.
    elif st.pid_last_error is not None:
        d_err = (e - st.pid_last_error) / dt
        d_term = kd * d_err

    # Update the slope EMA in PID mode too (for logging/diagnostics)
    s_in = inp_temperature_slope_K_per_min
    if s_in is not None:
        if st.ema_slope is None:
            st.ema_slope = s_in
        else:
            st.ema_slope = 0.6 * st.ema_slope + 0.4 * s_in

    # Proportional term
    p_term = kp * e

    # Conditional anti-windup: only integrate when not saturated
    aw_blocked = False
    i_prev = st.pid_integral
    # Proposed integrator update (tentative)
    i_prop = i_prev + ki * e * dt
    # Clamp
    i_prop = max(params.i_min, min(params.i_max, i_prop))
    # Tentative control output before checking saturation
    u_prop = p_term + i_prop + d_term
    # Saturated control output
    u_sat = max(0.0, min(max_opening, u_prop))
    # A paused loop holds its integral. Otherwise, if saturated and the
    # error would worsen saturation, block integration.
    if learning_paused:
        i_term = i_prev
    elif (u_prop > u_sat and e > 0) or (u_prop < u_sat and e < 0):
        i_term = i_prev
        aw_blocked = True
    else:
        i_term = i_prop

    # Final control output. Crossing the target leaves the integral to the
    # integration: in steady state it carries the heat the room needs to hold
    # its target.
    u = p_term + i_term + d_term  # PID
    # Commit the integrator state when integration was not anti-windup blocked.
    if not aw_blocked:
        st.pid_integral = i_term

    # --- Slew-Rate & Hold-Time Logic ---
    # 1. Calculate raw desired change (unlimited)
    percent_unlimited = max(0.0, min(max_opening, u))
    raw_change = percent_unlimited - st.last_percent

    # 2. Check for Big Change (Bypass filters)
    is_big_change = abs(raw_change) >= params.big_change_threshold_percent

    # 3. Check Target Change
    target_changed = False
    if (
        st.last_target_temperature is not None
        and abs(inp_target_temperature - st.last_target_temperature) > 0.05
    ):
        target_changed = True
    st.last_target_temperature = inp_target_temperature

    # 4. Hold-Time Check
    time_since_change = now - st.last_output_change_ts
    blocked_by_hold = False

    if (
        not target_changed
        and not is_big_change
        and time_since_change < params.min_hold_time_s
        and st.last_output_change_ts > 0
    ):
        blocked_by_hold = True

    # 5. Send-on-delta
    held_by_delta = not blocked_by_hold and _held_by_delta(
        params,
        st,
        percent_unlimited,
        max_opening,
        forced=target_changed or is_big_change,
    )

    percent: float
    if blocked_by_hold or held_by_delta:
        percent = st.last_percent
    else:
        # No slew rate - apply calculated value directly
        percent = percent_unlimited
        # The hold time counts from the last whole-percent change sent.
        if round(percent) != round(st.last_percent) or st.last_output_change_ts == 0:
            st.last_output_change_ts = now

    # Clamp final result
    percent = max(0.0, min(100.0, percent))
    # Round to nearest integer to avoid micro-updates that trigger TRV logic
    percent = round(percent)

    # Update last_percent
    st.last_percent = percent

    # Update PID state (store the measurement for the D term)
    if smoothed is not None:
        st.pid_last_meas = smoothed
    else:
        st.pid_last_meas = room_temperature
    # Refresh the last error together with pid_last_time on every cycle,
    # regardless of the derivative mode. Otherwise a switch back to
    # derivative-on-error would pair a stale error with a fresh timestamp and
    # compute a spurious derivative spike.
    st.pid_last_error = e
    st.pid_last_time = now

    # Remember the error sign for the next cycle
    st.last_error_sign = 1 if e > 0 else (-1 if e < 0 else 0)

    # Store debug values
    try:
        # Basic debug info (also for graphs)
        pid_dbg: PIDDebugInfo = {
            "mode": "pid",
            "dt_s": _r(dt, 2),
            "e_K": _r(e, 2),
            "p": _r(p_term, 2),
            "i": _r(i_term, 2),
            "d": _r(d_term, 2),
            "u": _r(u, 2),
            "kp": st.pid_kp,
            "ki": st.pid_ki,
            "kd": st.pid_kd,
            # Anti-windup indicator
            "anti_windup_blocked": aw_blocked,
            "held_by_delta": held_by_delta,
            # Slope (input and EMA)
            "slope_in": _r(inp_temperature_slope_K_per_min, 3),
            "slope_ema": _r(st.ema_slope, 3),
            # Measurements
            "meas_current_used": _r(room_temperature, 2),
            "meas_external_raw": _r(inp_room_temperature, 2),
            "meas_trv_C": _r(inp_trv_temperature, 2),
            "meas_smooth_C": _r(smoothed, 2),
            "d_meas_per_s": _r(d_meas, 4),
            "hold_time_rem": (
                int(max(0, params.min_hold_time_s - (now - st.last_output_change_ts)))
                if st.last_output_change_ts > 0
                else 0
            ),
        }
    except TypeError, ValueError, OverflowError:
        pid_dbg = {"mode": "pid", "error": "debug_failed"}

    _LOGGER.debug(
        "better_thermostat PID: output for %s: percent=%.1f%%, p_term=%.2f, i_term=%.2f, d_term=%.2f, integral=%.2f",
        key,
        percent,
        p_term,
        i_term,
        d_term,
        st.pid_integral,
    )

    return percent, pid_dbg, st


def sanitize_pid_state(
    state: PIDState, params: PIDParams
) -> tuple[PIDState, CalibratorHealth]:
    """Self-heal a (possibly poisoned) PID state before computing.

    Non-finite values are dropped back to defaults, runaway gains return
    to the configured defaults, and a wound-up integrator is reset. The
    returned health grade reports the worst pathology found.
    """
    health = CalibratorHealth.HEALTHY

    def _finite(value: float | None) -> bool:
        return value is None or math.isfinite(value)

    if not _finite(state.pid_integral):
        state.pid_integral = 0.0
        health = CalibratorHealth.NON_FINITE
    if not _finite(state.pid_last_meas):
        state.pid_last_meas = None
        health = CalibratorHealth.NON_FINITE
    if not _finite(state.pid_last_error):
        state.pid_last_error = None
        health = CalibratorHealth.NON_FINITE
    for name in PID_GAIN_LIMITS:
        if not _finite(pid_gain(state, name)):
            set_pid_gain(state, name, None)
            health = CalibratorHealth.NON_FINITE

    runaway = any(
        (gain := pid_gain(state, name)) is not None and not low <= gain <= high
        for name, (low, high) in PID_GAIN_LIMITS.items()
    )
    if runaway:
        state.pid_kp = None
        state.pid_ki = None
        state.pid_kd = None
        if health == CalibratorHealth.HEALTHY:
            health = CalibratorHealth.RUNAWAY_GAINS

    windup = not params.i_min <= state.pid_integral <= params.i_max
    if windup:
        state.pid_integral = 0.0
        if health == CalibratorHealth.HEALTHY:
            health = CalibratorHealth.WINDUP_SUSPECT

    return state, health


# --- Key Builder Helper -----------------------------------------------


class _HasUniqueId(Protocol):
    """Structural type for objects keyed by a Home Assistant ``unique_id``."""

    @property
    def unique_id(self) -> str | None: ...


def resolve_unique_id(obj: _HasUniqueId) -> str:
    """Return the id used to key per-entity persistent state.

    An entity without a unique id keys its state under ``"bt"``, so every
    site keys state the same way.
    """
    return obj.unique_id or "bt"


def build_pid_loop_key(self: _HasUniqueId, entity_id: str) -> str:
    """Build the key of a TRV's PID loop entry: ``{unique_id}:{entity_id}``.

    It carries no target, so the entry follows the TRV across target
    changes. The bucket keys of :func:`build_pid_key` extend it to
    ``{unique_id}:{entity_id}:t<bucket>``. Both formats are the keys of
    the stored entries, so a change to either orphans what is stored.
    """
    return str(StateKey(resolve_unique_id(self), entity_id))


def build_bucket_key(bt: BetterThermostat, segment: str) -> str:
    """Build the key of a learned state for the current target bucket.

    Format: ``{unique_id}:{segment}:t<bucket>``, where the bucket is the
    heating target rounded to 0.5 °C, or ``tunknown`` while the target is
    not finite. The MPC, TPI and PID bucket keys are all built here.

    Parameters
    ----------
    bt : BetterThermostat
        The thermostat whose unique id and heating target key the state.
    segment : str
        A thermostat's entity id, or the group segment.

    Returns
    -------
    str
        The stored form of the key.
    """
    return str(
        StateKey(resolve_unique_id(bt), segment, bucket_tag_of(regulation_target(bt)))
    )


def build_pid_key(self: BetterThermostat, entity_id: str) -> str:
    """Build consistent PID state key across all modules.

    Format: {unique_id}:{entity_id}:t{target_temp:.1f}
    where target_temp is rounded to 0.5°C buckets.

    Args:
        self: BetterThermostat instance with unique_id and heat_target_temperature
        entity_id: TRV entity ID

    Returns
    -------
        PID key string
    """
    return build_bucket_key(self, entity_id)


# --- Loop entry -----------------------------------------------

_DEFAULT_PID_GAINS: dict[PidGain, float] = {
    "kp": DEFAULT_PID_KP,
    "ki": DEFAULT_PID_KI,
    "kd": DEFAULT_PID_KD,
}


def pid_bucket_prefix(loop_key: str) -> str:
    """Return the key prefix of a TRV's bucket entries from an older release."""
    return f"{loop_key}:"


def pid_loop_state(
    states: Mapping[str, PIDState], loop_key: str, bucket_key: str | None = None
) -> PIDState:
    """Return the loop entry stored under ``loop_key``, or a new one.

    A store without a loop entry for the TRV may still hold bucket entries
    that each carried a full controller state. The new loop entry then
    continues from the bucket that ran last, so the first cycle keeps its
    integral and output. That is the bucket of the current target
    (``bucket_key``) when it has run: the target is restored with the
    thermostat, so it is the one the controller ran at before. Otherwise
    it is the bucket with the latest ``pid_last_time``, a reading of the
    monotonic clock that a host reboot restarts, so the order is a best
    guess there.

    Gains carry over only where they were set by hand: a bucket whose
    ``auto_tune`` flag is off, picked by the same rule. The gains auto-tuning learned are dropped, and the
    defaults apply. The caller stores the returned entry.
    """
    held = states.get(loop_key)
    if held is not None:
        return held
    prefix = pid_bucket_prefix(loop_key)
    buckets = {key: state for key, state in states.items() if key.startswith(prefix)}
    if not buckets:
        return PIDState()

    def ran_last(candidates: dict[str, PIDState]) -> PIDState:
        current = candidates.get(bucket_key) if bucket_key is not None else None
        if current is not None and current.pid_last_time > 0:
            return current
        return max(candidates.values(), key=lambda state: state.pid_last_time)

    latest = ran_last(buckets)
    set_by_hand = {
        key: state for key, state in buckets.items() if state.auto_tune is False
    }
    if not set_by_hand:
        return replace(latest, pid_kp=None, pid_ki=None, pid_kd=None, auto_tune=False)
    fixed = ran_last(set_by_hand)
    return replace(
        latest,
        pid_kp=fixed.pid_kp,
        pid_ki=fixed.pid_ki,
        pid_kd=fixed.pid_kd,
        auto_tune=False,
    )


def pid_gain_in_use(loop: PIDState | None, gain: PidGain) -> float:
    """Return the gain the controller uses: the one set by hand, else the default."""
    manual = pid_gain(loop, gain) if loop is not None else None
    return manual if manual is not None else _DEFAULT_PID_GAINS[gain]


def pid_cycle_params(loop: PIDState) -> PIDParams:
    """Return the parameters one cycle runs with: the gains in use."""
    return PIDParams(
        kp=pid_gain_in_use(loop, "kp"),
        ki=pid_gain_in_use(loop, "ki"),
        kd=pid_gain_in_use(loop, "kd"),
    )


def pid_cycle_state(loop: PIDState, params: PIDParams) -> PIDState:
    """Return the state one cycle runs on: the loop entry with the gains in use."""
    return replace(loop, pid_kp=params.kp, pid_ki=params.ki, pid_kd=params.kd)


def settle_pid_cycle(loop: PIDState, cycle: PIDState) -> PIDState:
    """Return the new loop entry: everything the cycle moved, with the gains set by hand kept.

    A gain the cycle ran with at its default stays unset, so a later change
    of the default reaches the TRV.
    """
    return replace(
        cycle,
        pid_kp=loop.pid_kp,
        pid_ki=loop.pid_ki,
        pid_kd=loop.pid_kd,
        auto_tune=False,
    )
