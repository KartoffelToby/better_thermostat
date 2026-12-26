"""Metric computations over a benchmark time-series.

All metrics work on a :class:`TimeSeries` of parallel arrays. Time-series
samples are assumed equally spaced in coarse steps; metrics that need
specific resolution document their assumptions.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, field
import math

from .plant import RoomLosses, heat_to_hold_warmer_K


@dataclass(frozen=True)
class TimeSeries:
    """Parallel arrays of recorded simulator state at every step."""

    t_s: Sequence[float]
    T_room: Sequence[float]
    T_setpoint: Sequence[float]
    valve_percent: Sequence[float]
    # Heat the radiators deliver to the room at each sample, in room-K/min
    # (the radiator term of dT_room/dt), so energy follows the plant and
    # not the command.
    heat_to_room_K_per_min: Sequence[float]
    anomalies: Sequence[tuple[str, ...]] = ()
    # Whether a window was open at each sample. Empty means closed
    # throughout. While it is open Better Thermostat switches the TRV off
    # with a mode write, so those samples carry no valve write.
    window_open: Sequence[bool] = field(default=())
    # Each TRV's command at each sample, where the TRVs of a group got
    # commands of their own; ``valve_percent`` then holds their mean.
    # Empty where every TRV got ``valve_percent``.
    valve_percent_per_trv: Sequence[Sequence[float]] = field(default=())
    # The position each TRV's valve holds over each sample's step, after
    # its actuator's hysteresis and quantisation: one entry per
    # TRV, a single one for a single TRV. Its changes are the motor's
    # starts. Empty where the run recorded no valve, and the command is
    # taken as the position.
    held_valve_percent_per_trv: Sequence[Sequence[float]] = field(default=())
    # What Better Thermostat sends each TRV at each sample: the whole-percent
    # valve command, or the setpoint it pushes to a TRV that regulates
    # itself; one entry per TRV, a single one where every TRV gets the
    # same command. Its changes are the radio writes. Empty where the run
    # does not model what BT sends, as for the offset modes.
    radio_command_per_trv: Sequence[Sequence[float]] = field(default=())

    def __post_init__(self) -> None:
        """Validate the parallel-array invariants every metric relies on.

        Raises
        ------
        ValueError
            If the five numeric sequences differ in length, ``window_open``
            or a per-sample sequence of their own (each TRV's command or
            held position, the radio command) is neither empty nor of
            their length, the rows of such a per-TRV sequence do not hold
            one value for each of the same valves, a numeric sequence
            contains non-finite values,
            or ``t_s`` is not strictly increasing.
        """
        lengths = {
            len(self.t_s),
            len(self.T_room),
            len(self.T_setpoint),
            len(self.valve_percent),
            len(self.heat_to_room_K_per_min),
        }
        if len(lengths) != 1:
            raise ValueError("TimeSeries fields must have the same length")
        if self.window_open and len(self.window_open) != len(self.t_s):
            raise ValueError("TimeSeries.window_open must be empty or as long as t_s")
        for name in (
            "valve_percent_per_trv",
            "held_valve_percent_per_trv",
            "radio_command_per_trv",
        ):
            values = getattr(self, name)
            if values and len(values) != len(self.t_s):
                raise ValueError(f"TimeSeries.{name} must be empty or as long as t_s")
            widths = {len(row) for row in values}
            if len(widths) > 1 or 0 in widths:
                raise ValueError(
                    f"TimeSeries.{name} rows must hold one value "
                    "for each of the same valves"
                )
        for name in (
            "t_s",
            "T_room",
            "T_setpoint",
            "valve_percent",
            "heat_to_room_K_per_min",
        ):
            if any(not math.isfinite(v) for v in getattr(self, name)):
                raise ValueError(f"TimeSeries.{name} must contain only finite values")
        if any(
            not math.isfinite(v)
            for sample in self.radio_command_per_trv
            for v in sample
        ):
            raise ValueError(
                "TimeSeries.radio_command_per_trv must contain only finite values"
            )
        if any(t2 <= t1 for t1, t2 in zip(self.t_s, self.t_s[1:])):
            raise ValueError("TimeSeries.t_s must be strictly increasing")

    def window(self, start_seconds: float, end_seconds: float) -> TimeSeries:
        """Return the samples taken from ``start_seconds`` up to ``end_seconds``.

        The start is included and the end is not, so adjacent windows
        share no sample.

        Raises
        ------
        ValueError
            If no sample falls into the window.
        """
        first = bisect_left(self.t_s, start_seconds)
        last = bisect_left(self.t_s, end_seconds)
        if first >= last:
            raise ValueError(
                f"TimeSeries holds no sample in [{start_seconds}, {end_seconds})"
            )
        return TimeSeries(
            t_s=self.t_s[first:last],
            T_room=self.T_room[first:last],
            T_setpoint=self.T_setpoint[first:last],
            valve_percent=self.valve_percent[first:last],
            heat_to_room_K_per_min=self.heat_to_room_K_per_min[first:last],
            window_open=self.window_open[first:last],
            valve_percent_per_trv=self.valve_percent_per_trv[first:last],
            held_valve_percent_per_trv=self.held_valve_percent_per_trv[first:last],
            radio_command_per_trv=self.radio_command_per_trv[first:last],
        )


@dataclass(frozen=True)
class MetricValues:
    """Computed metrics for one (controller, scenario) run.

    The metrics span four of the five user-priority dimensions described
    in DESIGN.md §4 (the fifth — adaptation across runs — is a
    benchmark-suite-level metric, not a per-run one):

    * **Comfort**: discomfort_K_h, max_overshoot_K, settling_error_K_h
      (scored, the last only where ``settling_scored``); settling_time_min,
      max_undershoot_K, rmse_tracking_K, steady_state_error_K,
      held_offset_K (diagnostics)
    * **Actuator longevity**: total_valve_travel_percent and
      motor_start_count (scored, per day of the run); valve_cycle_count,
      radio_write_count and radio_writes_per_day (diagnostics)
    * **Energy**: delivered_heat_K (integral_valve_percent_minutes is
      the commanded-valve diagnostic)
    * **Resilience**: implicit in failure-mode metrics (settling=inf etc.)
    """

    max_overshoot_K: float
    max_undershoot_K: float
    # Minutes from the start of the scored phase until the room enters the
    # band for the last time before the setpoint next changes or the run
    # ends; math.inf if it is outside the band then.
    settling_time_min: float
    steady_state_error_K: float
    rmse_tracking_K: float
    valve_cycle_count: int
    integral_valve_percent_minutes: float
    # Heat delivered to the room over the whole run, expressed as the
    # room-air temperature rise it would cause without losses, in K.
    delivered_heat_K: float
    # Heat that would warm the room 1 K above its held state and hold it
    # there over the run, the air, the loss to outdoor and the wall's
    # charge (plant.heat_to_hold_warmer_K), in the unit of delivered_heat_K:
    # the energy score's yardstick. 0 where the caller gave no room.
    heat_per_kelvin_K: float
    # Actuator-longevity proxy: Σ|Δu_pct| across the whole run, so small
    # wiggles add up even if they never reverse direction.
    total_valve_travel_percent: float
    # How often the position the valve holds changes, per TRV: the
    # motor's starts. Each start costs the motor its inrush, the gear's
    # backlash and the end-stop or position check, whatever distance it
    # then moves. Scored with the travel (scoring.actuator_score).
    motor_start_count: float
    motor_starts_per_day: float
    # How often Better Thermostat sends one TRV a changed command: the
    # whole-percent valve command, or the setpoint pushed to a TRV that
    # regulates itself. A battery TRV pays for each one in radio time.
    # NaN where the run does not model what BT sends. Reported, not
    # scored.
    radio_write_count: float
    radio_writes_per_day: float
    # Time the whole-run metrics (valve travel, delivered heat) span, from
    # the first sample to the last, in hours.
    run_duration_h: float
    # Asymmetric comfort accounting in K·h (BOPTEST tdis_tot split), useful
    # where overshoot and undershoot have different cost. Integrated over
    # the transient phase only.
    time_above_setpoint_K_h: float
    time_below_setpoint_K_h: float
    # Deviation beyond the ±COMFORT_BAND_K band, integrated over the
    # transient phase, and that phase's length.
    discomfort_K_h: float
    transient_duration_h: float
    # Fraction of run time spent with the valve at 40–60 %. Heat-pump
    # COP suffers at the extremes; the sweet spot is mid-range modulation.
    valve_sweet_spot_residency_percent: float
    # Whether the run scores settling: its scored phase opens with the
    # setpoint moving away from where the room has been held.
    settling_scored: bool
    # The span settling is measured over, from the start of the scored
    # phase to the next setpoint change or the end of the run, in minutes.
    settling_window_min: float
    # Deviation beyond the band over the settling window, each moment
    # weighted by the share of the window gone by, in K·h: what of the
    # step's error is still there late in the window. The settling
    # component of the comfort score.
    settling_error_K_h: float
    # How far the controller's day of holding left the room from the
    # setpoint, in K: the offset of its own equilibrium after a day, which
    # the run starts without. 0 where no day was held.
    held_offset_K: float


@dataclass(frozen=True)
class ValveState:
    """Where a run's valves stand after a stretch of it (:func:`valve_state`).

    A span cut out of a longer run, such as a day of service, starts its
    valve travel, motor starts, radio writes and cycles from the state the
    samples before it left.

    Attributes
    ----------
    valve_percent : float
        The last sample's command, the mean where the TRVs got their own.
    per_trv : tuple[float, ...]
        The last sample's command per TRV; one entry where they shared it.
    last_sent : tuple[float | None, ...]
        The radio command each TRV last received, which an open window at
        the last sample leaves further back; ``None`` before a TRV's
        first. Empty where the run records no radio command.
    direction : int
        The direction ``valve_percent`` last moved in: 1 up, -1 down, 0
        before its first move.
    held_per_trv : tuple[float, ...]
        The position each TRV's valve held at the last sample, from which
        the next span's motor starts are counted.
    """

    valve_percent: float
    per_trv: tuple[float, ...]
    last_sent: tuple[float | None, ...]
    direction: int
    held_per_trv: tuple[float, ...] = ()


def _compute_overshoot(
    series: TimeSeries, transient_start_s: float
) -> tuple[float, float]:
    over, under = 0.0, 0.0
    for t, T, sp in zip(series.t_s, series.T_room, series.T_setpoint):
        if t < transient_start_s:
            continue
        if T > sp + over:
            over = T - sp
        if T < sp - under:
            under = sp - T
    return over, under


#: Half-width of the band around the setpoint a user does not notice;
#: settling enters it, discomfort counts what lies beyond it.
COMFORT_BAND_K = 0.2


def _settling_window(series: TimeSeries, transient_start_s: float) -> tuple[int, int]:
    """Return the sample range settling is measured over, ``[first, end)``.

    It opens at the start of the scored phase and closes at the next change
    of the setpoint or at the end of the run.
    """
    first = bisect_left(series.t_s, transient_start_s)
    end = first
    while end < len(series.t_s) and (
        series.T_setpoint[end] == series.T_setpoint[first]
    ):
        end += 1
    return first, end


def _compute_settling(
    series: TimeSeries, transient_start_s: float, band_K: float = COMFORT_BAND_K
) -> float:
    """Return the settling time in minutes.

    Minutes from the start of the scored phase until the room enters the
    band ``|T - setpoint| < band_K`` for the last time in the settling window
    (:func:`_settling_window`), so that it stays in the band to the window's
    end. ``0`` when it never leaves the band; ``inf`` when it is outside the
    band at the window's end.
    """
    first, end = _settling_window(series, transient_start_s)
    in_band_since: float | None = None
    for i in range(first, end):
        if abs(series.T_room[i] - series.T_setpoint[i]) < band_K:
            if in_band_since is None:
                in_band_since = series.t_s[i]
        else:
            in_band_since = None
    if in_band_since is None:
        return math.inf
    return max(0.0, in_band_since - transient_start_s) / 60.0


def _compute_settling_error_K_h(
    series: TimeSeries, transient_start_s: float, band_K: float = COMFORT_BAND_K
) -> float:
    """Return the deviation beyond the band in the settling window, weighted by lateness.

    ``∫ (τ / W) · max(|T − setpoint| − band_K, 0) dt`` in K·h over the
    settling window (:func:`_settling_window`), with ``τ`` the time since
    the window opened and ``W`` its length: a deviation as the setpoint
    moves weighs nothing, one at the window's close weighs fully. Each
    sample holds for the interval it starts, as in the discomfort
    integral, and is weighted at that interval's middle. Where the window
    opens between two samples, the earlier one holds from the opening on.
    """
    first, end = _settling_window(series, transient_start_s)
    if first >= len(series.t_s):
        return 0.0
    close = series.t_s[end] if end < len(series.t_s) else series.t_s[-1]
    window_s = close - transient_start_s
    if window_s <= 0.0:
        return 0.0
    opens_between_samples = first > 0 and series.t_s[first] > transient_start_s
    held_from = first - 1 if opens_between_samples else first
    total = 0.0
    for i in range(held_from, min(end, len(series.t_s) - 1)):
        beyond = abs(series.T_room[i] - series.T_setpoint[i]) - band_K
        if beyond <= 0.0:
            continue
        seg_start = max(series.t_s[i], transient_start_s)
        seg_end = min(series.t_s[i + 1], close)
        if seg_end <= seg_start:
            continue
        lateness = ((seg_start + seg_end) / 2.0 - transient_start_s) / window_s
        total += lateness * beyond * (seg_end - seg_start) / 3600.0
    return total


def _settling_window_min(series: TimeSeries, transient_start_s: float) -> float:
    """Return the length of the settling window in minutes."""
    first, end = _settling_window(series, transient_start_s)
    if first >= len(series.t_s):
        return 0.0
    close = series.t_s[end] if end < len(series.t_s) else series.t_s[-1]
    return max(0.0, close - transient_start_s) / 60.0


def _compute_steady_state(
    series: TimeSeries, transient_start_s: float = 0.0, window_min: float = 30.0
) -> float:
    """Mean absolute tracking error over the post-transient final ``window_min`` minutes."""
    if not series.t_s:
        return 0.0
    final_t = series.t_s[-1]
    window_start = max(final_t - window_min * 60.0, transient_start_s)
    errs = [
        abs(T - sp)
        for t, T, sp in zip(series.t_s, series.T_room, series.T_setpoint)
        if t >= window_start
    ]
    if not errs:
        return 0.0
    return sum(errs) / len(errs)


def _compute_rmse(series: TimeSeries, transient_start_s: float) -> float:
    errs = [
        (T - sp) ** 2
        for t, T, sp in zip(series.t_s, series.T_room, series.T_setpoint)
        if t >= transient_start_s
    ]
    if not errs:
        return 0.0
    return math.sqrt(sum(errs) / len(errs))


def _cycles(commands: Sequence[float], direction: int = 0) -> tuple[int, int]:
    """Count the direction reversals over ``commands``; return the last direction too.

    ``direction`` is the direction the valve last moved in before them.
    """
    cycles = 0
    for i in range(1, len(commands)):
        delta = commands[i] - commands[i - 1]
        move = 1 if delta > 0.5 else (-1 if delta < -0.5 else 0)
        if move != 0 and direction not in (0, move):
            cycles += 1
        if move != 0:
            direction = move
    return cycles, direction


def _shared_commands(series: TimeSeries, before: ValveState | None) -> Sequence[float]:
    """Return the run's commands, after the last one of ``before``."""
    if before is None:
        return series.valve_percent
    return [before.valve_percent, *series.valve_percent]


def _compute_valve_cycles(series: TimeSeries, before: ValveState | None = None) -> int:
    """Count valve-direction reversals across the run, which follows ``before``."""
    direction = 0 if before is None else before.direction
    return _cycles(_shared_commands(series, before), direction)[0]


def _compute_integral_valve(series: TimeSeries) -> float:
    """Trapezoidal integral of valve_percent over time (units: percent·min)."""
    if len(series.t_s) < 2:
        return 0.0
    total = 0.0
    for i in range(1, len(series.t_s)):
        dt_min = (series.t_s[i] - series.t_s[i - 1]) / 60.0
        average_percent = (series.valve_percent[i] + series.valve_percent[i - 1]) / 2.0
        total += average_percent * dt_min
    return total


def _interval_ends(series: TimeSeries, end_s: float | None) -> Sequence[float]:
    """Return the end of the interval each sample starts, in seconds.

    A sample holds until the next one. The last one holds until ``end_s``;
    with ``None`` the run ends on it and it starts no interval.
    """
    ends = series.t_s[1:]
    return ends if end_s is None else [*ends, end_s]


def _compute_delivered_heat(series: TimeSeries, end_s: float | None = None) -> float:
    """Left-endpoint integral of heat_to_room_K_per_min over time (units: K).

    Each sample holds the rate at the start of its step, which is the rate
    the explicit-Euler plant applies for that whole step, so the sum equals
    the heat the simulator delivered.

    Parameters
    ----------
    series : TimeSeries
        Recorded run whose ``heat_to_room_K_per_min`` samples are summed.
    end_s : float | None
        End of the step the last sample starts (:func:`_interval_ends`).

    Returns
    -------
    float
        Heat delivered to the room over the run, as the room-air
        temperature rise it would cause without losses, in K.
    """
    total = 0.0
    for i, seg_end in enumerate(_interval_ends(series, end_s)):
        dt_min = (seg_end - series.t_s[i]) / 60.0
        total += series.heat_to_room_K_per_min[i] * dt_min
    return total


def _compute_setpoint_imbalance_K_h(
    series: TimeSeries, transient_start_s: float
) -> tuple[float, float]:
    """Return (∫max(T-SP,0) dt, ∫max(SP-T,0) dt) in K·h over the transient phase."""
    if len(series.t_s) < 2:
        return 0.0, 0.0
    above_K_h = 0.0
    below_K_h = 0.0
    for i in range(1, len(series.t_s)):
        seg_end = series.t_s[i]
        if seg_end <= transient_start_s:
            continue
        # Clip the first interval so pre-transient time is not charged.
        seg_start = max(series.t_s[i - 1], transient_start_s)
        dt_h = (seg_end - seg_start) / 3600.0
        err = series.T_room[i] - series.T_setpoint[i]
        if err > 0.0:
            above_K_h += err * dt_h
        else:
            below_K_h += -err * dt_h
    return above_K_h, below_K_h


def _compute_discomfort_K_h(
    series: TimeSeries, transient_start_s: float, end_s: float | None = None
) -> float:
    """Return ∫max(|T − SP| − COMFORT_BAND_K, 0) dt in K·h over the transient phase.

    Parameters
    ----------
    series : TimeSeries
        Recorded run.
    transient_start_s : float
        Start of the scored phase in seconds.
    end_s : float | None
        End of the step the last sample starts (:func:`_interval_ends`).

    Returns
    -------
    float
        Deviation beyond the comfort band, integrated in K·h.
    """
    total = 0.0
    for i, seg_end in enumerate(_interval_ends(series, end_s)):
        if seg_end <= transient_start_s:
            continue
        seg_start = max(series.t_s[i], transient_start_s)
        # Each sample is recorded before the plant advances, so it holds
        # for the interval it starts, as in the delivered-heat integral.
        beyond = abs(series.T_room[i] - series.T_setpoint[i]) - COMFORT_BAND_K
        if beyond > 0.0:
            total += beyond * (seg_end - seg_start) / 3600.0
    return total


def _compute_valve_sweet_spot_residency(
    series: TimeSeries, low_percent: float = 40.0, high_percent: float = 60.0
) -> float:
    """Fraction of run time the commanded valve sits inside [low, high] %."""
    if not series.valve_percent:
        return 0.0
    inside = sum(1 for v in series.valve_percent if low_percent <= v <= high_percent)
    return 100.0 * inside / len(series.valve_percent)


def _travel(commands: Sequence[float]) -> float:
    """Return Σ|Δu_pct| over a sequence of commands."""
    return sum(abs(commands[i] - commands[i - 1]) for i in range(1, len(commands)))


def _commands_per_trv(
    series: TimeSeries, before: ValveState | None = None
) -> list[tuple[float, ...]]:
    """Return each TRV's commands over the run, after its last one of ``before``.

    The shared commands where the TRVs got no commands of their own.
    """
    if series.valve_percent_per_trv:
        per_trv = list(zip(*series.valve_percent_per_trv, strict=True))
    else:
        per_trv = [tuple(series.valve_percent)]
    if before is None:
        return per_trv
    return [
        (last, *commands)
        for last, commands in zip(before.per_trv, per_trv, strict=True)
    ]


def _compute_total_valve_travel(
    series: TimeSeries, before: ValveState | None = None
) -> float:
    """Σ|Δu_pct| over the whole run — actuator-wear/battery proxy.

    Where the TRVs of a group got commands of their own, the mean of each
    TRV's travel, so that valves moving against each other are counted.
    With ``before``, each valve starts from its last command there.
    """
    per_trv = _commands_per_trv(series, before)
    return sum(_travel(commands) for commands in per_trv) / len(per_trv)


def _writes(
    commands: Sequence[float], window: Sequence[bool], last_sent: float | None = None
) -> tuple[int, float | None]:
    """Count the samples whose command differs from the last one sent.

    ``last_sent`` is the command sent last before them. Returns the count
    and the command sent last after them.
    """
    writes = 0
    for command, window_open in zip(commands, window, strict=True):
        if window_open:
            continue
        if last_sent is not None and command != last_sent:
            writes += 1
        last_sent = command
    return writes, last_sent


def _writes_per_trv(
    series: TimeSeries, before: ValveState | None
) -> list[tuple[int, float | None]]:
    """Return :func:`_writes` of each TRV's radio commands, which follow ``before``.

    Empty where the run records no radio command.
    """
    if not series.radio_command_per_trv:
        return []
    window = series.window_open or [False] * len(series.radio_command_per_trv)
    per_trv = list(zip(*series.radio_command_per_trv, strict=True))
    sent: Sequence[float | None] = (
        [None] * len(per_trv)
        if before is None or not before.last_sent
        else before.last_sent
    )
    return [
        _writes(commands, window, last_sent)
        for commands, last_sent in zip(per_trv, sent, strict=True)
    ]


def _compute_radio_writes(
    series: TimeSeries, before: ValveState | None = None
) -> float:
    """Count the commands Better Thermostat sends one TRV over the run.

    BT sends a TRV a command only when it differs from the one it last sent
    that TRV, so a write is a sample whose radio command differs from the
    last one sent. Without ``before`` the first sample sets the reference
    and is not counted; with it the reference is the command last sent
    there, and the first sample counts. Samples with an open window are
    skipped: the TRV is switched off by a mode write whatever the
    controller does, and the first command after the window is compared
    with the one sent before it. Where the TRVs of a group get commands of
    their own, each TRV's writes are counted and averaged.

    Parameters
    ----------
    series : TimeSeries
        Recorded run.
    before : ValveState | None
        Where the valves stood before the run.

    Returns
    -------
    float
        Number of commands per TRV; NaN where the run does not record
        what BT sends.
    """
    per_trv = _writes_per_trv(series, before)
    if not per_trv:
        return math.nan
    return sum(writes for writes, _ in per_trv) / len(per_trv)


#: The grid a TRV's motor positions its valve on, in percent: the whole
#: percent Better Thermostat writes and a TRV reports. A move within one
#: step of it is not a start.
MOTOR_STEP_PERCENT = 1.0


def _starts(positions: Sequence[float]) -> int:
    """Count the samples whose held position, on the motor's grid, differs from the one before."""
    steps = [round(p / MOTOR_STEP_PERCENT) for p in positions]
    return sum(1 for i in range(1, len(steps)) if steps[i] != steps[i - 1])


def _held_per_trv(series: TimeSeries) -> list[tuple[float, ...]]:
    """Return the position each TRV's valve holds over the run.

    Where the run recorded no held position, each TRV's command stands for
    it.
    """
    if series.held_valve_percent_per_trv:
        return list(zip(*series.held_valve_percent_per_trv, strict=True))
    return _commands_per_trv(series)


def _compute_motor_starts(
    series: TimeSeries, before: ValveState | None = None
) -> float:
    """Count the motor starts of one TRV over the run.

    A start is a change of the position the valve holds
    (``held_valve_percent_per_trv``) on the motor's whole-percent grid
    (:data:`MOTOR_STEP_PERCENT`), counted for every mode alike: a command
    the actuator's hysteresis or quantisation swallows starts nothing, a
    drift within one percent starts nothing, and a close for an open window
    starts the motor as any other move. The flow deadband acts on the
    position the valve takes after hysteresis and quantisation: a position
    below it passes no water, but the motor still moves there, so it counts
    as a start. Without ``before`` the first sample sets the reference and
    is not counted; with it each valve
    starts from the position it held there. Each TRV of a group is counted
    on its own and the counts averaged. Where the run recorded no held
    position, each TRV's command is taken as its position.

    Parameters
    ----------
    series : TimeSeries
        Recorded run.
    before : ValveState | None
        Where the valves stood before the run.

    Returns
    -------
    float
        Number of motor starts per TRV.
    """
    per_trv = _held_per_trv(series)
    if not per_trv:
        return 0.0
    if before is not None and before.held_per_trv:
        per_trv = [
            (last, *positions)
            for last, positions in zip(before.held_per_trv, per_trv, strict=True)
        ]
    return sum(_starts(positions) for positions in per_trv) / len(per_trv)


def valve_state(series: TimeSeries, before: ValveState | None = None) -> ValveState:
    """Return where the valves stand after ``series``, which follows ``before`` in its run."""
    direction = 0 if before is None else before.direction
    return ValveState(
        valve_percent=series.valve_percent[-1],
        per_trv=tuple(commands[-1] for commands in _commands_per_trv(series)),
        last_sent=tuple(sent for _, sent in _writes_per_trv(series, before)),
        direction=_cycles(_shared_commands(series, before), direction)[1],
        held_per_trv=tuple(positions[-1] for positions in _held_per_trv(series)),
    )


def _per_day(count: float, duration_s: float) -> float:
    """Scale ``count`` from the run's length to one day; NaN stays NaN."""
    if math.isnan(count):
        return math.nan
    if duration_s <= 0.0:
        return 0.0
    return count * 86400.0 / duration_s


def compute_metrics(
    series: TimeSeries,
    transient_start_s: float,
    scores_settling: bool = True,
    losses: RoomLosses | None = None,
    *,
    end_s: float | None = None,
    before: ValveState | None = None,
) -> MetricValues:
    """Compute all defined metrics for a single time-series.

    ``scores_settling`` says whether the run's scored phase opens with a
    move of the setpoint, so that its settling is scored. ``losses`` is the
    room the run heated; the energy score's yardstick
    (:func:`plant.heat_to_hold_warmer_K`) needs it.

    ``end_s`` and ``before`` score a span cut out of a longer run, such as
    a day of service. ``end_s`` is the end of the step the span's last
    sample starts: delivered heat and discomfort count that step, and the
    durations run to it. ``before`` is where the valves stood when the
    span opened (:func:`valve_state`): valve travel, writes and cycles
    start from it, and nothing else reads it.

    Raises
    ------
    ValueError
        If ``end_s`` lies before the last sample.
    """
    if end_s is not None and series.t_s and end_s < series.t_s[-1]:
        raise ValueError(
            f"end_s must not lie before the last sample, got {end_s} < {series.t_s[-1]}"
        )
    end = (series.t_s[-1] if end_s is None else end_s) if series.t_s else 0.0
    duration_s = end - series.t_s[0] if series.t_s else 0.0
    over, under = _compute_overshoot(series, transient_start_s)
    above_K_h, below_K_h = _compute_setpoint_imbalance_K_h(series, transient_start_s)
    starts = _compute_motor_starts(series, before)
    writes = _compute_radio_writes(series, before)
    return MetricValues(
        max_overshoot_K=over,
        max_undershoot_K=under,
        settling_time_min=_compute_settling(series, transient_start_s),
        steady_state_error_K=_compute_steady_state(series, transient_start_s),
        rmse_tracking_K=_compute_rmse(series, transient_start_s),
        valve_cycle_count=_compute_valve_cycles(series, before),
        integral_valve_percent_minutes=_compute_integral_valve(series),
        delivered_heat_K=_compute_delivered_heat(series, end_s),
        heat_per_kelvin_K=(
            heat_to_hold_warmer_K(losses, duration_s / 60.0)
            if series.t_s and losses is not None
            else 0.0
        ),
        total_valve_travel_percent=_compute_total_valve_travel(series, before),
        motor_start_count=starts,
        motor_starts_per_day=_per_day(starts, duration_s),
        radio_write_count=writes,
        radio_writes_per_day=_per_day(writes, duration_s),
        run_duration_h=duration_s / 3600.0,
        time_above_setpoint_K_h=above_K_h,
        time_below_setpoint_K_h=below_K_h,
        discomfort_K_h=_compute_discomfort_K_h(series, transient_start_s, end_s),
        transient_duration_h=(
            max(0.0, end - transient_start_s) / 3600.0 if series.t_s else 0.0
        ),
        valve_sweet_spot_residency_percent=_compute_valve_sweet_spot_residency(series),
        settling_scored=scores_settling,
        settling_window_min=_settling_window_min(series, transient_start_s),
        settling_error_K_h=_compute_settling_error_K_h(series, transient_start_s),
        held_offset_K=0.0,
    )
