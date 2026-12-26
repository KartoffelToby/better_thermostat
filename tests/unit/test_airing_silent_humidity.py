"""A humidity sensor counts once it has reported during the airing.

A room that cools lowers the vapour computed from a humidity that stands
still, so a silent sensor would look like a room that dries.
"""

from datetime import UTC, datetime, timedelta

from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringObservation,
    AiringParams,
    AiringReason,
    AiringState,
    step,
)

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
LONG_BEFORE = OPENED_AT - timedelta(hours=1)
FREEZING = 0.0


def _air(reported_minutes: set[int], until: int) -> AiringState:
    """Air a room at 60 % that cools by 3 K in 10 minutes and then holds."""
    state: AiringState = AiringClosed()
    reported_at = LONG_BEFORE
    for minute in range(until + 1):
        now = OPENED_AT + timedelta(minutes=minute)
        if minute in reported_minutes:
            reported_at = now
        state = step(
            state,
            AiringObservation(
                now=now,
                now_monotonic=minute * 60.0,
                would_heat=True,
                window_open=True if minute == 0 else None,
                room_temperature=round(22.0 - 0.3 * min(minute, 10), 1),
                relative_humidity=60.0,
                humidity_reported_at=reported_at,
                outdoor_temperature=FREEZING,
            ),
            AiringParams(),
        )
    return state


def test_a_silent_sensor_leaves_the_time_limit():
    """The room cools, the humidity stands still, and ten minutes are enough."""
    state = _air(set(), 10)

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TIME
    assert state.finished_at == OPENED_AT + timedelta(minutes=10)


def test_a_sensor_that_repeats_its_value_has_reported():
    """The same relative humidity in cooler air is less vapour, and that counts."""
    state = _air({3}, 30)

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.HUMIDITY
    assert state.finished_at > OPENED_AT + timedelta(minutes=10)
