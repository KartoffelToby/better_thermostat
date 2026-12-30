"""The slope a room is expected to cool at is the slope it really cools at.

The anomaly detectors read a room against its own passive cooling. That
expectation rests on what ``HeatLossTracker`` learned from the room, so each
room here is cooled in front of a real tracker before its slope is asked for.
A room is a single mass that follows the outdoor temperature with one time
constant: its true slope is known at every moment.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math

from homeassistant.components.climate.const import HVACAction
from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.thermal_learning import HeatLossTracker

START = datetime(2026, 1, 1, tzinfo=UTC)
ROOM_TEMPERATURE = 21.0
CYCLES_OF_A_MONTH = 45
OUTDOOR_DIFFERENCES_KELVIN = (5.0, 15.0, 25.0)
SLOWEST_LEARNABLE_FALL_KELVIN_PER_MIN = 0.0013


def _learned_from(
    time_constant_minutes: float,
    outdoor_difference_kelvin: float,
    *,
    cycles: int = CYCLES_OF_A_MONTH,
    outdoor_known: bool = True,
) -> HeatLossTracker:
    """Return a tracker that watched the room cool for ``cycles`` idle hours."""
    tracker = HeatLossTracker()
    outdoor = ROOM_TEMPERATURE - outdoor_difference_kelvin
    reported_outdoor = outdoor if outdoor_known else None
    now = START
    for _ in range(cycles):
        for minute in range(0, 61, 5):
            tracker.update(
                outdoor
                + outdoor_difference_kelvin * math.exp(-minute / time_constant_minutes),
                HVACAction.IDLE,
                now + timedelta(minutes=minute),
                outdoor_temperature=reported_outdoor,
            )
        now += timedelta(hours=2)
        tracker.update(
            ROOM_TEMPERATURE,
            HVACAction.HEATING,
            now,
            outdoor_temperature=reported_outdoor,
        )
    return tracker


def _expected_passive_slope(
    learned: HeatLossTracker, outdoor_temperature: float | None
) -> float | None:
    """Return the slope the evidence tracker expects of the room at 21 °C."""
    evidence, _ = AnomalyEvidenceTracker().observe_snapshot(
        now_monotonic=0.0,
        room_temperature=ROOM_TEMPERATURE,
        room_temperature_filtered=ROOM_TEMPERATURE,
        outdoor_temperature=outdoor_temperature,
        temperature_slope_kelvin_per_min=0.0,
        heat_loss_rate_kelvin_per_min=learned.heat_loss_rate,
        cooling_time_constant_minutes=learned.cooling_time_constant_minutes,
        trv_raw_temperatures={},
    )
    return evidence.expected_passive_slope_kelvin_per_min


@pytest.mark.parametrize("outdoor_difference", OUTDOOR_DIFFERENCES_KELVIN)
@settings(max_examples=60, deadline=None)
@given(time_constant_minutes=st.floats(min_value=520.0, max_value=19_000.0))
def test_the_expected_slope_is_the_slope_the_room_cools_at(
    outdoor_difference: float, time_constant_minutes: float
) -> None:
    """Within 25 % in any room whose fall the tracker can learn, leaky or tight."""
    time_constant_minutes = min(
        time_constant_minutes,
        outdoor_difference / SLOWEST_LEARNABLE_FALL_KELVIN_PER_MIN,
    )
    learned = _learned_from(time_constant_minutes, outdoor_difference)

    expected = _expected_passive_slope(learned, ROOM_TEMPERATURE - outdoor_difference)

    assert expected == pytest.approx(
        -outdoor_difference / time_constant_minutes, rel=0.25
    )


@pytest.mark.parametrize("outdoor_difference", OUTDOOR_DIFFERENCES_KELVIN)
@settings(max_examples=60, deadline=None)
@given(time_constant_minutes=st.floats(min_value=520.0, max_value=1450.0))
def test_one_idle_hour_teaches_the_slope_at_every_outdoor_temperature(
    outdoor_difference: float, time_constant_minutes: float
) -> None:
    """A room watched at 15 K once is expected right at 5 and at 25 K.

    The learned rate starts at a default and needs weeks to leave it; the
    time constant takes its first sample as it is.
    """
    learned = _learned_from(time_constant_minutes, 15.0, cycles=1)

    expected = _expected_passive_slope(learned, ROOM_TEMPERATURE - outdoor_difference)

    assert expected == pytest.approx(
        -outdoor_difference / time_constant_minutes, rel=0.25
    )


def test_a_tight_room_cools_slower_than_its_bounded_time_constant_says() -> None:
    """The time constant stops at 2000 minutes; a room of 8000 minutes falls a quarter as fast."""
    learned = _learned_from(8000.0, 16.0)
    assert learned.cooling_time_constant_minutes == pytest.approx(2000.0)

    assert _expected_passive_slope(learned, 5.0) == pytest.approx(-0.002, rel=0.25)


def test_two_sensor_steps_right_after_the_heating_leave_a_tight_room_tight() -> None:
    """A tenth of a kelvin in five minutes is a sensor step, not a leaky room.

    Two of them pull the time constant below its bound. The expected slope
    stays within half the loss threshold of the room's own.
    """
    learned = _learned_from(8000.0, 16.0)
    for cycle in range(2):
        idle_from = START + timedelta(days=30, hours=cycle)
        for minute, room_temperature, action in (
            (0, 21.0, HVACAction.IDLE),
            (5, 20.9, HVACAction.IDLE),
            (6, 20.9, HVACAction.HEATING),
        ):
            learned.update(
                room_temperature,
                action,
                idle_from + timedelta(minutes=minute),
                outdoor_temperature=5.0,
            )
    assert learned.cooling_time_constant_minutes is not None
    assert learned.cooling_time_constant_minutes < 1900.0

    assert _expected_passive_slope(learned, 5.0) == pytest.approx(-0.002, abs=0.0035)


def test_the_learned_rate_stands_alone_without_an_outdoor_temperature() -> None:
    """No outdoor temperature, no time constant: the room falls as it fell before."""
    learned = _learned_from(1500.0, 15.0, outdoor_known=False)
    assert learned.cooling_time_constant_minutes is None

    assert _expected_passive_slope(learned, None) == pytest.approx(-0.01, rel=0.05)


def test_a_room_no_warmer_than_outdoors_is_expected_to_hold() -> None:
    """Nothing draws heat out of it, whatever was learned on colder days."""
    learned = _learned_from(900.0, 15.0)

    assert _expected_passive_slope(learned, ROOM_TEMPERATURE + 4.0) == 0.0
    learned.cooling_time_constant_minutes = None
    assert _expected_passive_slope(learned, ROOM_TEMPERATURE + 4.0) == 0.0
