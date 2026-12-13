"""Tests for metric computations on synthetic time series."""

from __future__ import annotations

from dataclasses import replace
import math

import pytest

from tests.benchmark.metrics import (
    TimeSeries,
    _compute_total_valve_travel,
    compute_metrics,
)


def _flat_series(
    value: float, setpoint: float, n: int = 100, dt_s: float = 60.0
) -> TimeSeries:
    t = [i * dt_s for i in range(n)]
    return TimeSeries(
        t_s=t,
        T_room=[value] * n,
        T_setpoint=[setpoint] * n,
        valve_percent=[0.0] * n,
        heat_to_room_K_per_min=[0.0] * n,
    )


def test_zero_error_no_overshoot():
    """A constant series at setpoint yields zero error metrics."""
    series = _flat_series(20.0, 20.0)
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.max_overshoot_K == 0.0
    assert m.max_undershoot_K == 0.0
    assert m.rmse_tracking_K == 0.0


def test_overshoot_detected():
    """A single positive spike is recorded as overshoot."""
    n = 100
    t = [i * 60.0 for i in range(n)]
    T_room = [20.0 + (0.5 if i == 50 else 0.0) for i in range(n)]
    series = TimeSeries(
        t_s=t,
        T_room=T_room,
        T_setpoint=[20.0] * n,
        valve_percent=[0.0] * n,
        heat_to_room_K_per_min=[0.0] * n,
    )
    m = compute_metrics(series, transient_start_s=0.0)
    assert abs(m.max_overshoot_K - 0.5) < 1e-9


def test_settling_time_detected():
    """Settling is the minute the room enters the band to stay."""
    n = 50
    dt_s = 60.0
    t = [i * dt_s for i in range(n)]
    T_setpoint = [21.0] * n
    T_room = [20.0 if i < 5 else 21.0 for i in range(n)]
    series = TimeSeries(
        t_s=t,
        T_room=T_room,
        T_setpoint=T_setpoint,
        valve_percent=[0.0] * n,
        heat_to_room_K_per_min=[0.0] * n,
    )
    m = compute_metrics(series, transient_start_s=0.0)
    # Enters the band at minute 5 and stays there.
    assert m.settling_time_min == 5.0
    assert m.settling_window_min == 49.0


def _settling(T_room: list[float], T_setpoint: list[float]) -> float:
    n = len(T_room)
    return compute_metrics(
        TimeSeries(
            t_s=[i * 60.0 for i in range(n)],
            T_room=T_room,
            T_setpoint=T_setpoint,
            valve_percent=[0.0] * n,
            heat_to_room_K_per_min=[0.0] * n,
        ),
        transient_start_s=0.0,
    ).settling_time_min


def test_settling_counts_the_last_entry_into_the_band():
    """A room that enters the band and leaves it again has not settled yet."""
    held_then_left = [21.0] * 10 + [20.0] * 20 + [21.0] * 30
    assert _settling(held_then_left, [21.0] * 60) == 30.0
    assert math.isinf(_settling([21.0] * 59 + [20.0], [21.0] * 60))
    assert _settling([21.1] * 60, [21.0] * 60) == 0.0


def test_settling_ends_at_the_next_setpoint_change():
    """The room has settled when it holds the band until the setpoint moves again."""
    setpoint = [21.0] * 30 + [18.0] * 30
    assert _settling([20.0] * 10 + [21.0] * 20 + [21.0] * 30, setpoint) == 10.0
    assert math.isinf(_settling([20.0] * 30 + [18.0] * 30, setpoint))


def test_settling_inf_when_never_in_band():
    """If the band is never reached the settling time is +inf."""
    n = 100
    t = [i * 60.0 for i in range(n)]
    series = TimeSeries(
        t_s=t,
        T_room=[20.0] * n,
        T_setpoint=[22.0] * n,
        valve_percent=[0.0] * n,
        heat_to_room_K_per_min=[0.0] * n,
    )
    m = compute_metrics(series, transient_start_s=0.0)
    assert math.isinf(m.settling_time_min)


def test_valve_cycle_count():
    """Direction reversals in a synthetic valve trajectory are counted correctly."""
    n = 10
    series = TimeSeries(
        t_s=[i * 60.0 for i in range(n)],
        T_room=[20.0] * n,
        T_setpoint=[20.0] * n,
        # 0 -> 50 (up) -> 50 -> 0 (down) -> 0 -> 50 (up) -> 50 -> 0 (down)
        valve_percent=[0.0, 50.0, 50.0, 0.0, 0.0, 50.0, 50.0, 0.0, 0.0, 0.0],
        heat_to_room_K_per_min=[0.0] * n,
    )
    m = compute_metrics(series, transient_start_s=0.0)
    # Direction reversals: up->down, down->up, up->down  = 3
    assert m.valve_cycle_count == 3


def test_integral_valve_percent_minutes():
    """A 60-minute window at 50 percent yields 3000 percent·min by trapezoidal integration."""
    n = 61  # samples
    series = TimeSeries(
        t_s=[i * 60.0 for i in range(n)],
        T_room=[20.0] * n,
        T_setpoint=[20.0] * n,
        valve_percent=[50.0] * n,
        heat_to_room_K_per_min=[0.0] * n,
    )
    m = compute_metrics(series, transient_start_s=0.0)
    assert abs(m.integral_valve_percent_minutes - 3000.0) < 1e-6


def test_delivered_heat_integrates_the_heat_rate():
    """A 60-minute window at 0.02 K/min delivers 1.2 K."""
    n = 61
    series = TimeSeries(
        t_s=[i * 60.0 for i in range(n)],
        T_room=[20.0] * n,
        T_setpoint=[20.0] * n,
        valve_percent=[0.0] * n,
        heat_to_room_K_per_min=[0.02] * n,
    )
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.delivered_heat_K == pytest.approx(1.2)


def test_delivered_heat_charges_each_step_its_starting_rate():
    """The rate recorded at a step's start covers that step; the last one none."""
    series = TimeSeries(
        t_s=[0.0, 60.0, 120.0],
        T_room=[20.0] * 3,
        T_setpoint=[20.0] * 3,
        valve_percent=[0.0] * 3,
        heat_to_room_K_per_min=[0.0, 1.0, 5.0],
    )
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.delivered_heat_K == pytest.approx(1.0)


def test_timeseries_rejects_mismatched_lengths():
    """Parallel arrays of different length fail at construction."""
    with pytest.raises(ValueError):
        TimeSeries(
            t_s=[0.0, 30.0],
            T_room=[20.0],
            T_setpoint=[21.0, 21.0],
            valve_percent=[0.0, 0.0],
            heat_to_room_K_per_min=[0.0, 0.0],
        )


def test_timeseries_rejects_non_monotonic_time():
    """Non-increasing timestamps fail at construction."""
    with pytest.raises(ValueError):
        TimeSeries(
            t_s=[0.0, 30.0, 30.0],
            T_room=[20.0, 20.0, 20.0],
            T_setpoint=[21.0, 21.0, 21.0],
            valve_percent=[0.0, 0.0, 0.0],
            heat_to_room_K_per_min=[0.0, 0.0, 0.0],
        )


def test_imbalance_clips_interval_straddling_transient_start():
    """Only the post-transient portion of a straddling interval is charged."""
    series = TimeSeries(
        t_s=[0.0, 3600.0],
        T_room=[22.0, 22.0],
        T_setpoint=[21.0, 21.0],
        valve_percent=[0.0, 0.0],
        heat_to_room_K_per_min=[0.0, 0.0],
    )
    m = compute_metrics(series, transient_start_s=1800.0)
    # 1 K error over the half hour after the transient start → 0.5 K·h.
    assert m.time_above_setpoint_K_h == pytest.approx(0.5)


def test_timeseries_rejects_non_finite_values():
    """NaN or infinite samples fail at construction."""
    with pytest.raises(ValueError):
        TimeSeries(
            t_s=[0.0, float("nan")],
            T_room=[20.0, 20.0],
            T_setpoint=[21.0, 21.0],
            valve_percent=[0.0, 0.0],
            heat_to_room_K_per_min=[0.0, 0.0],
        )
    with pytest.raises(ValueError):
        TimeSeries(
            t_s=[0.0, 30.0],
            T_room=[20.0, float("inf")],
            T_setpoint=[21.0, 21.0],
            valve_percent=[0.0, 0.0],
            heat_to_room_K_per_min=[0.0, 0.0],
        )


def test_discomfort_counts_only_the_deviation_beyond_the_band():
    """0.5 K off the setpoint for an hour is 0.3 K·h beyond the 0.2 K band."""
    series = _flat_series(21.5, 21.0, n=61)
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.discomfort_K_h == pytest.approx(0.3)
    assert m.transient_duration_h == pytest.approx(1.0)


@pytest.mark.parametrize("value", [21.15, 20.85])
def test_discomfort_is_zero_inside_the_band(value: float):
    m = compute_metrics(_flat_series(value, 21.0, n=61), transient_start_s=0.0)
    assert m.discomfort_K_h == 0.0


def test_discomfort_counts_both_directions():
    above = compute_metrics(_flat_series(21.5, 21.0, n=61), transient_start_s=0.0)
    below = compute_metrics(_flat_series(20.5, 21.0, n=61), transient_start_s=0.0)
    assert below.discomfort_K_h == pytest.approx(above.discomfort_K_h)


def test_discomfort_starts_at_the_transient():
    m = compute_metrics(_flat_series(21.5, 21.0, n=61), transient_start_s=1800.0)
    assert m.discomfort_K_h == pytest.approx(0.15)
    assert m.transient_duration_h == pytest.approx(0.5)


def test_discomfort_charges_each_interval_its_starting_sample():
    """A step recorded at the end of an interval is not charged to it."""
    series = TimeSeries(
        t_s=[0.0, 3600.0, 7200.0],
        T_room=[21.0, 21.5, 21.5],
        T_setpoint=[21.0, 21.0, 21.0],
        valve_percent=[0.0, 0.0, 0.0],
        heat_to_room_K_per_min=[0.0, 0.0, 0.0],
    )
    m = compute_metrics(series, transient_start_s=0.0)
    # In band for the first hour, 0.3 K beyond it for the second.
    assert m.discomfort_K_h == pytest.approx(0.3)


def _settling_error(
    T_room: list[float], T_setpoint: list[float] | None = None
) -> float:
    """Return the lateness-weighted deviation of a run sampled every minute."""
    n = len(T_room)
    return compute_metrics(
        TimeSeries(
            t_s=[i * 60.0 for i in range(n)],
            T_room=T_room,
            T_setpoint=T_setpoint if T_setpoint is not None else [21.0] * n,
            valve_percent=[0.0] * n,
            heat_to_room_K_per_min=[0.0] * n,
        ),
        transient_start_s=0.0,
    ).settling_error_K_h


def test_settling_error_weighs_a_deviation_by_how_late_it_lies():
    """0.3 K beyond the band throughout a 2 h window weighs half its K·h."""
    assert _settling_error([21.5] * 121) == pytest.approx(0.3 * 2.0 / 2.0)
    assert _settling_error([21.0] * 121) == 0.0


def test_settling_error_is_continuous_across_the_band_edge():
    """A lasting offset costs in proportion to how far beyond the band it stays."""
    errors = [
        _settling_error([21.0 - below_K] * 121)
        for below_K in (0.19, 0.2, 0.21, 0.25, 0.3, 0.4)
    ]
    assert errors == pytest.approx([0.0, 0.0, 0.01, 0.05, 0.1, 0.2])


def test_settling_error_grows_with_every_deviation():
    """A run further from the setpoint at some moment scores more."""
    base = [20.0] * 30 + [20.9] * 91
    worse_early = [19.5] * 30 + [20.9] * 91
    worse_late = [20.0] * 30 + [20.9] * 80 + [20.6] * 11
    assert _settling_error(worse_early) > _settling_error(base)
    assert _settling_error(worse_late) > _settling_error(base)


def test_touching_the_band_briefly_gains_only_the_touch():
    """A brief visit to the band saves only the deviation of the visit itself."""
    outside = [20.5] * 121
    touched = [20.5] * 60 + [21.0] * 2 + [20.5] * 59
    saved = _settling_error(outside) - _settling_error(touched)
    # Two minutes at 0.3 K beyond the band, half way through the window.
    assert saved == pytest.approx(0.3 * 2.0 / 60.0 * 0.5, rel=0.05)


def test_leaving_the_band_later_costs_more_than_early():
    """The same excursion costs more the later in the window it lies."""
    early = [21.0] * 10 + [20.5] * 20 + [21.0] * 91
    late = [21.0] * 91 + [20.5] * 20 + [21.0] * 10
    assert _settling_error(late) > 3.0 * _settling_error(early) > 0.0


def test_settling_error_ends_at_the_next_setpoint_change():
    """A deviation after the setpoint moves again belongs to the next step."""
    setpoint = [21.0] * 60 + [18.0] * 61
    held = [21.0] * 60 + [21.0] * 61
    assert _settling_error(held, setpoint) == 0.0


def _valve_series(
    valves: list[float], window: list[bool] | None = None, dt_s: float = 60.0
) -> TimeSeries:
    n = len(valves)
    return TimeSeries(
        t_s=[i * dt_s for i in range(n)],
        T_room=[20.0] * n,
        T_setpoint=[20.0] * n,
        valve_percent=valves,
        heat_to_room_K_per_min=[0.0] * n,
        window_open=window if window is not None else (),
    )


def test_valve_writes_count_each_change_of_the_whole_percent_command():
    """A write is a change of the rounded command; a held value sends nothing."""
    m = compute_metrics(
        _valve_series([40.0, 40.0, 41.0, 41.2, 43.0, 43.0, 40.0]), transient_start_s=0.0
    )
    assert m.valve_write_count == 3


def test_valve_writes_ignore_moves_below_half_a_percent():
    """Changes that round onto the sent percent are not written."""
    m = compute_metrics(_valve_series([40.0, 40.3, 39.6, 40.4]), transient_start_s=0.0)
    assert m.valve_write_count == 0


def test_valve_writes_skip_the_window_and_compare_against_the_value_before_it():
    """An open window is a mode write; the valve keeps the value sent before it."""
    window = [False, False, True, True, False, False]
    same = compute_metrics(
        _valve_series([30.0, 30.0, 0.0, 0.0, 30.0, 30.0], window), transient_start_s=0.0
    )
    moved = compute_metrics(
        _valve_series([30.0, 30.0, 0.0, 0.0, 35.0, 35.0], window), transient_start_s=0.0
    )
    assert same.valve_write_count == 0
    assert moved.valve_write_count == 1


def test_valve_writes_count_each_trv_of_a_group_on_its_own():
    """Commands that swap between TRVs leave the mean alone but are written."""
    series = _valve_series([30.0, 30.0, 30.0])
    series = replace(
        series,
        valve_percent_per_trv=[
            (20.0, 40.0, 30.0),
            (40.0, 20.0, 30.0),
            (40.0, 20.0, 30.0),
        ],
    )
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.valve_write_count == pytest.approx(2 / 3)


def test_valve_writes_per_day_scale_the_count_to_the_run_length():
    """Six writes over a 12 h run are twelve writes per day."""
    valves = [float(10 * (i % 2)) for i in range(7)]
    m = compute_metrics(_valve_series(valves, dt_s=7200.0), transient_start_s=0.0)
    assert m.valve_write_count == 6
    assert m.valve_writes_per_day == pytest.approx(12.0)


def test_window_flags_must_match_the_series_length():
    with pytest.raises(ValueError, match="window_open"):
        _valve_series([0.0, 1.0, 2.0], window=[False, True])


def test_a_window_slice_keeps_its_window_flags():
    """A day cut out of a service run keeps the flags of its own samples."""
    series = _valve_series(
        [30.0, 30.0, 0.0, 0.0, 35.0, 35.0], [False, False, True, True, False, False]
    )
    assert list(series.window(120.0, 300.0).window_open) == [True, True, False]


def test_valve_travel_counts_each_trv_of_a_group() -> None:
    """Two TRVs swapping 20 % and 40 % travel 20 points each, their mean not at all."""
    series = TimeSeries(
        t_s=[0.0, 30.0],
        T_room=[21.0, 21.0],
        T_setpoint=[21.0, 21.0],
        valve_percent=[30.0, 30.0],
        heat_to_room_K_per_min=[0.0, 0.0],
        valve_percent_per_trv=[(20.0, 40.0), (40.0, 20.0)],
    )

    assert _compute_total_valve_travel(series) == pytest.approx(20.0)
    assert _compute_total_valve_travel(series.window(0.0, 60.0)) == pytest.approx(20.0)
