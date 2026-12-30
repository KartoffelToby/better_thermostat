"""The slope a room is expected to cool at moves smoothly with what the room taught.

Up to 1500 minutes the time constant alone gave the slope, above that the
slower of it and the learned rate. A time constant that moved from 1499 to
1501 minutes took the expected fall from 0.0105 to 0.0025 K/min.
"""

from __future__ import annotations

from hypothesis import example, given, strategies as st
import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    compute_expected_passive_slope,
)

ROOM_TEMPERATURE = 21.0
BOUND_MINUTES = 2000.0


def _fall(
    time_constant_minutes: float, *, rate: float, outdoor_difference: float
) -> float:
    slope = compute_expected_passive_slope(
        room_temperature=ROOM_TEMPERATURE,
        outdoor_temperature=ROOM_TEMPERATURE - outdoor_difference,
        heat_loss_rate_kelvin_per_min=rate,
        cooling_time_constant_minutes=time_constant_minutes,
    )
    assert slope is not None
    return -slope


@given(
    time_constant_minutes=st.floats(min_value=480.0, max_value=BOUND_MINUTES - 1.0),
    rate=st.floats(min_value=0.001, max_value=0.05),
    outdoor_difference=st.floats(min_value=0.5, max_value=45.0),
)
@example(time_constant_minutes=1499.5, rate=0.0025, outdoor_difference=15.75)
@example(time_constant_minutes=1998.9, rate=0.001, outdoor_difference=45.0)
def test_a_minute_of_the_time_constant_moves_the_slope_by_less_than_a_percent(
    time_constant_minutes: float, rate: float, outdoor_difference: float
) -> None:
    """Over every time constant, rate and outdoor temperature a room can teach."""
    before = _fall(
        time_constant_minutes, rate=rate, outdoor_difference=outdoor_difference
    )
    after = _fall(
        time_constant_minutes + 1.0, rate=rate, outdoor_difference=outdoor_difference
    )

    assert after == pytest.approx(before, rel=0.01)


def test_at_its_bound_the_time_constant_leaves_the_slope_to_the_learned_rate() -> None:
    """It then only says that the room falls no faster than that."""
    assert _fall(BOUND_MINUTES, rate=0.0024, outdoor_difference=16.0) == pytest.approx(
        0.0024
    )
    assert _fall(BOUND_MINUTES, rate=0.01, outdoor_difference=16.0) == pytest.approx(
        0.008
    )
