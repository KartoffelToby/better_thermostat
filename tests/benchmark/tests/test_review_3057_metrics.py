"""Metrics at the edges of a series: per-TRV rows, a start between samples, an end after the last."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from tests.benchmark.metrics import COMFORT_BAND_K, TimeSeries, compute_metrics
from tests.benchmark.plant import PROFILE_MEASURED_P50, heat_to_hold_warmer_K

_SETPOINT = 21.0
_BEYOND_K = 1.0 - COMFORT_BAND_K


def _series(
    room: Sequence[float],
    *,
    valve: Sequence[float] | None = None,
    heat: Sequence[float] | None = None,
    per_trv: Sequence[Sequence[float]] = (),
) -> TimeSeries:
    """Return a series sampled every 30 s against a 21 °C setpoint."""
    count = len(room)
    return TimeSeries(
        t_s=[30.0 * i for i in range(count)],
        T_room=room,
        T_setpoint=[_SETPOINT] * count,
        valve_percent=valve or [0.0] * count,
        heat_to_room_K_per_min=heat or [0.0] * count,
        valve_percent_per_trv=per_trv,
    )


@pytest.mark.parametrize(
    "rows", [((), ()), ((10.0, 20.0), (10.0,))], ids=["no-valve", "ragged"]
)
def test_per_trv_rows_hold_one_command_for_each_valve(
    rows: Sequence[Sequence[float]],
) -> None:
    """Each sample of a group names a command for the same, nonempty set of valves."""
    with pytest.raises(ValueError, match="valve_percent_per_trv"):
        _series([21.0, 21.0], per_trv=rows)


def test_a_run_of_shared_commands_carries_no_per_trv_rows() -> None:
    """A run in which the TRVs got one command leaves the per-TRV column empty."""
    assert compute_metrics(_series([21.0, 21.0]), 0.0).total_valve_travel_percent == 0.0


def test_settling_counts_the_sample_that_holds_as_the_scored_phase_opens() -> None:
    """A phase that opens between two samples is scored from its start, on the sample before."""
    metrics = compute_metrics(_series([22.0, 21.0, 21.0]), 15.0)
    # 15 s to 30 s of a 45 s window, weighted at its middle.
    lateness = (22.5 - 15.0) / 45.0
    assert metrics.settling_error_K_h == pytest.approx(
        lateness * _BEYOND_K * 15.0 / 3600.0
    )


def test_settling_starts_at_a_sample_the_scored_phase_opens_on() -> None:
    """The sample before a phase that opens on the grid belongs to the time before it."""
    metrics = compute_metrics(_series([22.0, 22.0, 21.0]), 30.0)
    assert metrics.settling_error_K_h == pytest.approx(0.5 * _BEYOND_K * 30.0 / 3600.0)


def test_the_last_sample_holds_up_to_the_end_of_the_span() -> None:
    """A span cut out of a longer run is scored to its end, not to its last sample."""
    series = _series([21.0, 22.0], valve=[0.0, 40.0], heat=[0.0, 0.2])
    metrics = compute_metrics(series, 0.0, losses=PROFILE_MEASURED_P50, end_s=60.0)

    assert metrics.delivered_heat_K == pytest.approx(0.1)
    assert metrics.discomfort_K_h == pytest.approx(_BEYOND_K * 30.0 / 3600.0)
    assert metrics.run_duration_h == pytest.approx(60.0 / 3600.0)
    assert metrics.transient_duration_h == pytest.approx(60.0 / 3600.0)
    assert metrics.heat_per_kelvin_K == heat_to_hold_warmer_K(PROFILE_MEASURED_P50, 1.0)
    assert metrics.valve_writes_per_day == pytest.approx(1.0 * 86400.0 / 60.0)


def test_a_span_ends_at_or_after_its_last_sample() -> None:
    """The end of a span cannot cut off a sample the span holds."""
    with pytest.raises(ValueError, match="end_s"):
        compute_metrics(_series([21.0, 21.0]), 0.0, end_s=29.0)
