"""A boost ends when the room has reached its target, once it was below it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.boost import (
    RunningBoost,
    is_over,
    observe,
)

START = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)
TARGET = 24.0


def _over(
    boost: RunningBoost,
    room_temperature: float | None,
    *,
    minutes: float = 10,
    duration_minutes: float = 60,
) -> bool:
    return is_over(
        boost,
        now=START + timedelta(minutes=minutes),
        duration_minutes=duration_minutes,
        room_temperature=room_temperature,
        target_temperature=TARGET,
    )


def test_a_cold_room_that_reaches_the_target_ends_the_boost():
    """The room is warm at the target itself, as it is for the heating."""
    boost = observe(RunningBoost(started_at=START), 20.5, TARGET)

    assert not _over(boost, 23.99)
    assert _over(boost, 24.0)
    assert _over(boost, 24.3)


def test_a_boost_in_a_warm_room_runs_on_time_alone():
    """Selecting Boost in a room at its target does not end it at once."""
    boost = observe(RunningBoost(started_at=START), 24.5, TARGET)

    assert not _over(boost, 24.5, minutes=59)
    assert _over(boost, 24.5, minutes=60)


def test_a_warm_room_that_cools_down_can_reach_the_target_again():
    """Once the room was below the target, warming up to it ends the boost."""
    boost = observe(RunningBoost(started_at=START), 24.5, TARGET)
    boost = observe(boost, 23.8, TARGET)

    assert not _over(boost, 23.8)
    assert _over(observe(boost, 24.0, TARGET), 24.0)


def test_an_unknown_room_temperature_ends_no_boost_before_its_time():
    """A sensor without a reading says nothing; the time still runs out."""
    cold = observe(RunningBoost(started_at=START), 20.0, TARGET)

    assert not _over(cold, None, minutes=59)
    assert _over(cold, None, minutes=60)
    unread = RunningBoost(started_at=START)
    assert observe(unread, None, TARGET) == unread


def test_a_duration_of_zero_keeps_a_boost_in_a_warm_room():
    """Without a duration only the user ends a boost, warm room or not."""
    boost = observe(RunningBoost(started_at=START), 20.0, TARGET)

    assert not _over(boost, 25.0, minutes=24 * 60, duration_minutes=0)


half_degrees = st.integers(min_value=30, max_value=54).map(lambda half: half / 2)


@settings(max_examples=300, deadline=None)
@given(
    st.lists(st.tuples(st.none() | half_degrees, half_degrees), min_size=1, max_size=40)
)
def test_no_boost_ends_for_a_room_that_was_never_below_the_target(readings):
    """Before the time is up, the end needs a colder reading first."""
    boost = RunningBoost(started_at=START)
    was_below = False
    for room_temperature, target_temperature in readings:
        boost = observe(boost, room_temperature, target_temperature)
        is_known = room_temperature is not None
        was_below = was_below or (is_known and room_temperature < target_temperature)
        over = is_over(
            boost,
            now=START + timedelta(minutes=1),
            duration_minutes=60,
            room_temperature=room_temperature,
            target_temperature=target_temperature,
        )
        assert over == (
            was_below and is_known and room_temperature >= target_temperature
        )
