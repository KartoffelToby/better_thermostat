"""A service day's metrics at midnight: the day's last step and the valve it starts from."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.benchmark.metrics import COMFORT_BAND_K, TimeSeries
from tests.benchmark.service_runner import STEP_SECONDS, day_metrics
from tests.benchmark.service_scenarios import SECONDS_PER_DAY

_SETPOINT = 21.0
_HOUR = 3600.0
_LAST_STEP = SECONDS_PER_DAY - STEP_SECONDS


def _service(
    days: int,
    *,
    valve: Callable[[float], float] = lambda t: 0.0,
    heat: Callable[[float], float] = lambda t: 0.0,
    room: Callable[[float], float] = lambda t: _SETPOINT,
    window: Callable[[float], bool] = lambda t: False,
    per_trv: Callable[[float], tuple[float, ...]] | None = None,
) -> TimeSeries:
    """Return ``days`` of service sampled every step, as ``simulate_service`` records it."""
    times = [
        STEP_SECONDS * i for i in range(round(days * SECONDS_PER_DAY / STEP_SECONDS))
    ]
    return TimeSeries(
        t_s=times,
        T_room=[room(t) for t in times],
        T_setpoint=[_SETPOINT] * len(times),
        valve_percent=[0.0 if window(t) else valve(t) for t in times],
        heat_to_room_K_per_min=[heat(t) for t in times],
        window_open=[window(t) for t in times],
        valve_percent_per_trv=[per_trv(t) for t in times] if per_trv else (),
    )


def _second_day(t: float) -> bool:
    return t >= SECONDS_PER_DAY


def test_a_day_is_scored_over_its_24_hours() -> None:
    """The step that starts at 23:59:30 heats the room on the day it starts in."""
    series = _service(
        2, heat=lambda t: 1.0 if _second_day(t) else 0.1, room=lambda t: _SETPOINT + 1.0
    )
    first, second = day_metrics(series, 2)

    assert first.run_duration_h == pytest.approx(24.0)
    assert first.delivered_heat_K == pytest.approx(0.1 * 24 * 60)
    assert second.delivered_heat_K == pytest.approx(1.0 * 24 * 60)
    assert first.discomfort_K_h == pytest.approx((1.0 - COMFORT_BAND_K) * 24.0)


def test_a_valve_move_at_midnight_counts_on_the_day_it_happens() -> None:
    """A day's valve travel and writes start from the command the day before ended on."""
    series = _service(
        2,
        valve=lambda t: 50.0 if _second_day(t) else 0.0,
        heat=lambda t: 0.0 if _second_day(t) else 1.0,
    )
    first, second = day_metrics(series, 2)

    assert (first.total_valve_travel_percent, first.valve_write_count) == (0.0, 0.0)
    assert (second.total_valve_travel_percent, second.valve_write_count) == (50.0, 1.0)
    # The day before lends its last command, not its heat.
    assert second.delivered_heat_K == 0.0


def test_a_reversal_at_midnight_is_a_cycle_of_the_day_it_happens() -> None:
    """A day's valve cycles start from the direction the valve last moved in."""
    series = _service(2, valve=lambda t: 10.0 if t == _LAST_STEP else 0.0)
    first, second = day_metrics(series, 2)
    assert (first.valve_cycle_count, second.valve_cycle_count) == (0, 1)


def test_each_trv_of_a_group_starts_the_day_from_its_own_command() -> None:
    """Travel and writes of a group carry over midnight per valve, as within a day."""
    series = _service(
        2,
        valve=lambda t: 25.0 if _second_day(t) else 0.0,
        per_trv=lambda t: (50.0, 0.0) if _second_day(t) else (0.0, 0.0),
    )
    second = day_metrics(series, 2)[1]
    assert (second.total_valve_travel_percent, second.valve_write_count) == (25.0, 0.5)


@pytest.mark.parametrize(("after", "writes"), [(30.0, 0.0), (40.0, 1.0)])
def test_a_window_open_over_midnight_keeps_the_command_last_sent(
    after: float, writes: float
) -> None:
    """The first write after a window is compared with the last command the TRV received.

    The window opens at 23:00 and closes at 00:30. The valve held 30 %
    before it, and a mode write, not a valve write, closed it.
    """
    series = _service(
        2,
        valve=lambda t: after if _second_day(t) else 30.0,
        window=lambda t: 23 * _HOUR <= t < 24.5 * _HOUR,
    )
    assert day_metrics(series, 2)[1].valve_write_count == writes
