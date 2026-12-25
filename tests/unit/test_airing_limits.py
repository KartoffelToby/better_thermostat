"""The two limits of the humidity rule, each from just below and just above."""

from datetime import UTC, datetime, timedelta
import math

import pytest

from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringObservation,
    AiringParams,
    AiringPhase,
    AiringReason,
    AiringState,
    step,
)

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
ROOM = 24.0
SATURATION = 216.7 * 6.112 * math.exp(17.62 * ROOM / (243.12 + ROOM)) / (273.15 + ROOM)
MILD = 15.0


def _air(course: dict[int, float], until: int) -> AiringState:
    """Return the region after an airing whose vapour changes at these minutes."""
    state: AiringState = AiringClosed()
    absolute = course[0]
    for minute in range(until + 1):
        absolute = course.get(minute, absolute)
        now = OPENED_AT + timedelta(minutes=minute)
        state = step(
            state,
            AiringObservation(
                now=now,
                now_monotonic=minute * 60.0,
                would_heat=True,
                window_open=True if minute == 0 else None,
                room_temperature=ROOM,
                relative_humidity=100.0 * absolute / SATURATION,
                humidity_reported_at=now,
                outdoor_temperature=MILD,
            ),
            AiringParams(),
        )
    return state


@pytest.mark.parametrize(("fall", "clear"), [(0.98, False), (1.02, True)])
def test_a_fall_is_clear_from_one_gram_on(fall, clear):
    """A smaller fall leaves the 30 minutes of a mild day in charge."""
    state = _air({0: 10.0, 1: 10.0 - fall}, 20)

    if clear:
        assert isinstance(state, AiringFinished)
        assert state.reason is AiringReason.HUMIDITY
    else:
        assert state.phase is AiringPhase.AIRING


@pytest.mark.parametrize(("share", "settled"), [(0.19, True), (0.21, False)])
def test_a_fall_has_settled_when_a_fifth_of_it_is_recent(share, settled):
    """Of a fall of 5 g/m³, this share happens in the last eight minutes."""
    state = _air({0: 15.0, 1: 10.0 + 5.0 * share, 9: 10.0}, 9)

    assert state.phase is (AiringPhase.FINISHED if settled else AiringPhase.AIRING)


@pytest.mark.parametrize(("until", "phase"), [(8, "airing"), (9, "finished")])
def test_a_fall_needs_eight_minutes_to_settle(until, phase):
    """A fall that ended in the first minute is judged in the ninth."""
    assert _air({0: 15.0, 1: 10.0}, until).phase == phase
