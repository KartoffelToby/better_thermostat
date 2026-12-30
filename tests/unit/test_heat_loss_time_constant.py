"""The heat loss tracker learns how long the room takes to follow the outdoors.

A cooling rate alone depends on the weather: the same room falls twice as
fast when it is twice as cold outside. Divided into the difference between
room and outdoor temperature it gives a time constant that describes the
room, so the tracker learns that one from every cycle it knows the outdoor
temperature of.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from homeassistant.components.climate.const import HVACAction
import pytest

from custom_components.better_thermostat.utils.thermal_learning import HeatLossTracker

_NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def _cycle(
    tracker: HeatLossTracker,
    start_minute: float,
    *,
    outdoor: float | None,
    outdoor_at_end: float | None = None,
    rate: float = 0.01,
    minutes: int = 60,
) -> float:
    """Let the room fall from 21 °C by ``rate`` per minute, then heat again.

    ``outdoor`` is the outdoor temperature of the cycle, and
    ``outdoor_at_end`` the one it ends on where the weather changed.
    Returns the minute after the cycle.
    """
    last = outdoor if outdoor_at_end is None else outdoor_at_end
    temperature = 21.0
    for step in range(minutes + 1):
        tracker.update(
            temperature,
            HVACAction.IDLE,
            _NOW + timedelta(minutes=start_minute + step),
            outdoor_temperature=outdoor if step < minutes else last,
        )
        if step < minutes:
            temperature -= rate
    tracker.update(
        temperature,
        HVACAction.HEATING,
        _NOW + timedelta(minutes=start_minute + minutes + 1),
        outdoor_temperature=last,
    )
    return start_minute + minutes + 2


def test_a_new_tracker_has_learned_no_time_constant() -> None:
    """Without a cycle nothing is known about the room."""
    assert HeatLossTracker().cooling_time_constant_minutes is None


def test_the_first_cycle_sets_the_time_constant() -> None:
    """A room 15 K above the outdoors that falls 0.6 K an hour takes 25 hours."""
    tracker = HeatLossTracker()

    _cycle(tracker, 0.0, outdoor=5.7)

    assert tracker.cooling_time_constant_minutes == pytest.approx(1500.0)


def test_a_colder_day_with_a_faster_fall_teaches_the_same_room() -> None:
    """The rate doubles with the difference, and the time constant stays."""
    tracker = HeatLossTracker()
    minute = _cycle(tracker, 0.0, outdoor=5.7)

    _cycle(tracker, minute, outdoor=-8.7, rate=0.02)

    assert tracker.cooling_time_constant_minutes == pytest.approx(1500.0, rel=0.01)


def test_a_later_cycle_is_blended_into_the_time_constant() -> None:
    """One cycle moves the learned value by a tenth of the way."""
    tracker = HeatLossTracker()
    minute = _cycle(tracker, 0.0, outdoor=5.7)

    _cycle(tracker, minute, outdoor=10.7)

    assert tracker.cooling_time_constant_minutes == pytest.approx(1450.0)


def test_a_cycle_without_an_outdoor_temperature_teaches_the_rate_only() -> None:
    """A room without an outdoor reading keeps its rate and learns no constant."""
    tracker = HeatLossTracker()

    _cycle(tracker, 0.0, outdoor=None, rate=0.02)

    assert tracker.heat_loss_rate != 0.01
    assert tracker.cooling_time_constant_minutes is None


def test_an_outdoor_reading_lost_during_the_cycle_teaches_no_constant() -> None:
    """Half a cycle of outdoor readings does not describe the cycle."""
    tracker = HeatLossTracker()
    tracker.update(21.0, HVACAction.IDLE, _NOW, outdoor_temperature=5.7)
    tracker.update(
        20.4, HVACAction.IDLE, _NOW + timedelta(minutes=60), outdoor_temperature=None
    )
    tracker.update(
        20.4, HVACAction.HEATING, _NOW + timedelta(minutes=61), outdoor_temperature=None
    )

    assert tracker.cooling_time_constant_minutes is None


def test_mild_weather_teaches_no_constant() -> None:
    """Less than 5 K between room and outdoors is too little to divide by."""
    tracker = HeatLossTracker()

    _cycle(tracker, 0.0, outdoor=17.0)

    assert tracker.cooling_time_constant_minutes is None


def test_the_weather_of_the_whole_cycle_counts() -> None:
    """The outdoor temperature is the mean of the cycle's first and last one."""
    tracker = HeatLossTracker()

    _cycle(tracker, 0.0, outdoor=7.7, outdoor_at_end=3.7)

    assert tracker.cooling_time_constant_minutes == pytest.approx(1500.0)


@pytest.mark.parametrize(
    ("rate", "bound"), [(0.001, 2000.0), (0.5, 60.0)], ids=["slow", "fast"]
)
def test_a_cycle_teaches_no_more_than_a_room_can_be(rate: float, bound: float) -> None:
    """A sample outside the room model's time constants is taken at its bound."""
    tracker = HeatLossTracker()

    _cycle(tracker, 0.0, outdoor=5.7, rate=rate, minutes=10)

    assert tracker.cooling_time_constant_minutes == bound
