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
        # BT sends each TRV its whole-percent command; the window samples
        # are skipped, whatever they hold.
        radio_command_per_trv=[
            tuple(float(round(v)) for v in (per_trv(t) if per_trv else (valve(t),)))
            for t in times
        ],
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
    """A day's valve travel, motor starts and writes start from where the day before ended."""
    series = _service(
        2,
        valve=lambda t: 50.0 if _second_day(t) else 0.0,
        heat=lambda t: 0.0 if _second_day(t) else 1.0,
    )
    first, second = day_metrics(series, 2)

    assert (first.total_valve_travel_percent, first.radio_write_count) == (0.0, 0.0)
    assert (second.total_valve_travel_percent, second.radio_write_count) == (50.0, 1.0)
    assert (first.motor_start_count, second.motor_start_count) == (0.0, 1.0)
    # The day before lends its last command, not its heat.
    assert second.delivered_heat_K == 0.0


def test_a_reversal_at_midnight_is_a_cycle_of_the_day_it_happens() -> None:
    """A day's valve cycles start from the direction the valve last moved in."""
    series = _service(2, valve=lambda t: 10.0 if t == _LAST_STEP else 0.0)
    first, second = day_metrics(series, 2)
    assert (first.valve_cycle_count, second.valve_cycle_count) == (0, 1)


def test_each_trv_of_a_group_starts_the_day_from_its_own_command() -> None:
    """Travel, motor starts and writes of a group carry over midnight per valve."""
    series = _service(
        2,
        valve=lambda t: 25.0 if _second_day(t) else 0.0,
        per_trv=lambda t: (50.0, 0.0) if _second_day(t) else (0.0, 0.0),
    )
    second = day_metrics(series, 2)[1]
    assert (second.total_valve_travel_percent, second.radio_write_count) == (25.0, 0.5)
    assert second.motor_start_count == 0.5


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
    assert day_metrics(series, 2)[1].radio_write_count == writes


def test_a_held_position_carries_over_midnight() -> None:
    """A valve that its actuator held still at midnight starts no motor on the new day."""
    times = [STEP_SECONDS * i for i in range(round(2 * SECONDS_PER_DAY / STEP_SECONDS))]
    # The command moves at midnight, but the actuator keeps the valve at 30 %.
    series = TimeSeries(
        t_s=times,
        T_room=[_SETPOINT] * len(times),
        T_setpoint=[_SETPOINT] * len(times),
        valve_percent=[32.0 if _second_day(t) else 30.0 for t in times],
        heat_to_room_K_per_min=[0.0] * len(times),
        held_valve_percent_per_trv=[(30.0,)] * len(times),
    )
    first, second = day_metrics(series, 2)
    assert (first.motor_start_count, second.motor_start_count) == (0.0, 0.0)
    assert second.total_valve_travel_percent == 2.0


def test_a_setpoint_sent_at_midnight_counts_on_the_day_it_is_sent() -> None:
    """A TRV behind a setpoint receives the new one on the day it changes."""
    times = [STEP_SECONDS * i for i in range(round(2 * SECONDS_PER_DAY / STEP_SECONDS))]
    series = TimeSeries(
        t_s=times,
        T_room=[_SETPOINT] * len(times),
        T_setpoint=[_SETPOINT] * len(times),
        valve_percent=[0.0] * len(times),
        heat_to_room_K_per_min=[0.0] * len(times),
        radio_command_per_trv=[(21.5,) if _second_day(t) else (21.0,) for t in times],
    )
    first, second = day_metrics(series, 2)
    assert (first.radio_write_count, second.radio_write_count) == (0.0, 1.0)
