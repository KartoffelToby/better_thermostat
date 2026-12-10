"""Metric computations over a benchmark time-series.

All metrics work on a :class:`TimeSeries` of parallel arrays. Time-series
samples are assumed equally spaced in coarse steps; metrics that need
specific resolution document their assumptions.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import math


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
    # Whether a window was open at each sample. Empty means closed
    # throughout. While it is open Better Thermostat switches the TRV off
    # with a mode write, so those samples carry no valve write.
    window_open: Sequence[bool] = field(default=())

    def __post_init__(self) -> None:
        """Validate the parallel-array invariants every metric relies on.

        Raises
        ------
        ValueError
            If the five numeric sequences differ in length, ``window_open``
            is neither empty nor of their length, a numeric sequence
            contains non-finite values, or ``t_s`` is not strictly
            increasing.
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
            "t_s",
            "T_room",
            "T_setpoint",
            "valve_percent",
            "heat_to_room_K_per_min",
        ):
            if any(not math.isfinite(v) for v in getattr(self, name)):
                raise ValueError(f"TimeSeries.{name} must contain only finite values")
        if any(t2 <= t1 for t1, t2 in zip(self.t_s, self.t_s[1:])):
            raise ValueError("TimeSeries.t_s must be strictly increasing")


@dataclass(frozen=True)
class MetricValues:
    """Computed metrics for one (controller, scenario) run.

    The metrics span four of the five user-priority dimensions described
    in DESIGN.md §4 (the fifth — adaptation across runs — is a
    benchmark-suite-level metric, not a per-run one):

    * **Comfort**: discomfort_K_h, max_overshoot_K, settling_time_min
      (scored); max_undershoot_K, rmse_tracking_K, steady_state_error_K
      (diagnostics)
    * **Actuator longevity**: valve_cycle_count, total_valve_travel_percent;
      valve_write_count and valve_writes_per_day for radio traffic
    * **Energy**: delivered_heat_K (integral_valve_percent_minutes is
      the commanded-valve diagnostic)
    * **Resilience**: implicit in failure-mode metrics (settling=inf etc.)
    """

    max_overshoot_K: float
    max_undershoot_K: float
    settling_time_min: float  # math.inf if not settled within run
    steady_state_error_K: float
    rmse_tracking_K: float
    valve_cycle_count: int
    integral_valve_percent_minutes: float
    # Heat delivered to the room over the whole run, expressed as the
    # room-air temperature rise it would cause without losses, in K.
    delivered_heat_K: float
    # Actuator-longevity proxy: Σ|Δu_pct| across the whole run, so small
    # wiggles add up even if they never reverse direction.
    total_valve_travel_percent: float
    # Radio-traffic proxy: how often the whole-percent valve command
    # changes, i.e. how many valve writes one TRV receives. Reported, not
    # scored.
    valve_write_count: int
    valve_writes_per_day: float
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


def _compute_settling(
    series: TimeSeries,
    transient_start_s: float,
    band_K: float = COMFORT_BAND_K,
    min_dwell_s: float = 600.0,
) -> float:
    """Return settling time in minutes.

    Minutes from the transient start until ``|T - setpoint| < band_K`` stays
    true for at least ``min_dwell_s`` continuous seconds. Returns inf if the
    settling never occurs within the run.
    """
    in_band_since: float | None = None
    for t, T, sp in zip(series.t_s, series.T_room, series.T_setpoint):
        if t < transient_start_s:
            continue
        if abs(T - sp) < band_K:
            if in_band_since is None:
                in_band_since = t
            elif (t - in_band_since) >= min_dwell_s:
                return (in_band_since - transient_start_s) / 60.0
        else:
            in_band_since = None
    return math.inf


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


def _compute_valve_cycles(series: TimeSeries) -> int:
    """Count valve-direction reversals across the run."""
    cycles = 0
    last_direction = 0
    for i in range(1, len(series.valve_percent)):
        delta = series.valve_percent[i] - series.valve_percent[i - 1]
        direction = 1 if delta > 0.5 else (-1 if delta < -0.5 else 0)
        if direction != 0 and last_direction not in (0, direction):
            cycles += 1
        if direction != 0:
            last_direction = direction
    return cycles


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


def _compute_delivered_heat(series: TimeSeries) -> float:
    """Left-endpoint integral of heat_to_room_K_per_min over time (units: K).

    Each sample holds the rate at the start of its step, which is the rate
    the explicit-Euler plant applies for that whole step, so the sum equals
    the heat the simulator delivered.

    Parameters
    ----------
    series : TimeSeries
        Recorded run whose ``heat_to_room_K_per_min`` samples are summed.

    Returns
    -------
    float
        Heat delivered to the room over the run, as the room-air
        temperature rise it would cause without losses, in K.
    """
    if len(series.t_s) < 2:
        return 0.0
    total = 0.0
    for i in range(1, len(series.t_s)):
        dt_min = (series.t_s[i] - series.t_s[i - 1]) / 60.0
        total += series.heat_to_room_K_per_min[i - 1] * dt_min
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


def _compute_discomfort_K_h(series: TimeSeries, transient_start_s: float) -> float:
    """Return ∫max(|T − SP| − COMFORT_BAND_K, 0) dt in K·h over the transient phase.

    Parameters
    ----------
    series : TimeSeries
        Recorded run.
    transient_start_s : float
        Start of the scored phase in seconds.

    Returns
    -------
    float
        Deviation beyond the comfort band, integrated in K·h.
    """
    total = 0.0
    for i in range(1, len(series.t_s)):
        seg_end = series.t_s[i]
        if seg_end <= transient_start_s:
            continue
        seg_start = max(series.t_s[i - 1], transient_start_s)
        # Each sample is recorded before the plant advances, so it holds
        # for the interval it starts, as in the delivered-heat integral.
        beyond = abs(series.T_room[i - 1] - series.T_setpoint[i - 1]) - COMFORT_BAND_K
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


def _compute_total_valve_travel(series: TimeSeries) -> float:
    """Σ|Δu_pct| over the whole run — actuator-wear/battery proxy."""
    if len(series.valve_percent) < 2:
        return 0.0
    return sum(
        abs(series.valve_percent[i] - series.valve_percent[i - 1])
        for i in range(1, len(series.valve_percent))
    )


def _compute_valve_writes(series: TimeSeries) -> int:
    """Count the valve writes one TRV receives over the run.

    Better Thermostat writes a direct-valve command as a whole percent and
    only when it differs from the value it last sent, so a write is a
    sample whose rounded command differs from the last one sent. The first
    sample sets the reference and is not counted. Samples with an open
    window are skipped: the TRV is switched off by a mode write, and the
    valve still holds the last value sent, against which the first sample
    after the window is compared.

    Parameters
    ----------
    series : TimeSeries
        Recorded run.

    Returns
    -------
    int
        Number of valve writes.
    """
    window = series.window_open or [False] * len(series.valve_percent)
    last_sent: int | None = None
    writes = 0
    for percent, window_open in zip(series.valve_percent, window):
        if window_open:
            continue
        command = round(percent)
        if last_sent is not None and command != last_sent:
            writes += 1
        last_sent = command
    return writes


def _per_day(count: int, series: TimeSeries) -> float:
    """Scale ``count`` from the run's length to one day."""
    if len(series.t_s) < 2:
        return 0.0
    return count * 86400.0 / (series.t_s[-1] - series.t_s[0])


def compute_metrics(series: TimeSeries, transient_start_s: float) -> MetricValues:
    """Compute all defined metrics for a single time-series."""
    over, under = _compute_overshoot(series, transient_start_s)
    above_K_h, below_K_h = _compute_setpoint_imbalance_K_h(series, transient_start_s)
    writes = _compute_valve_writes(series)
    return MetricValues(
        max_overshoot_K=over,
        max_undershoot_K=under,
        settling_time_min=_compute_settling(series, transient_start_s),
        steady_state_error_K=_compute_steady_state(series, transient_start_s),
        rmse_tracking_K=_compute_rmse(series, transient_start_s),
        valve_cycle_count=_compute_valve_cycles(series),
        integral_valve_percent_minutes=_compute_integral_valve(series),
        delivered_heat_K=_compute_delivered_heat(series),
        total_valve_travel_percent=_compute_total_valve_travel(series),
        valve_write_count=writes,
        valve_writes_per_day=_per_day(writes, series),
        time_above_setpoint_K_h=above_K_h,
        time_below_setpoint_K_h=below_K_h,
        discomfort_K_h=_compute_discomfort_K_h(series, transient_start_s),
        transient_duration_h=(
            max(0.0, series.t_s[-1] - transient_start_s) / 3600.0 if series.t_s else 0.0
        ),
        valve_sweet_spot_residency_percent=_compute_valve_sweet_spot_residency(series),
    )
