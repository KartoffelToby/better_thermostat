"""The vapour of the last complete pair holds while a report is on its way."""

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringObservation,
    AiringParams,
    AiringReason,
    AiringRunning,
    AiringState,
    step,
)

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
FREEZING = 0.0


def _tick(
    state: AiringState, minute: int, humidity: float | None, *, complete: bool = True
) -> AiringState:
    now = OPENED_AT + timedelta(minutes=minute)
    return step(
        state,
        AiringObservation(
            now=now,
            now_monotonic=minute * 60.0,
            would_heat=True,
            window_open=True if minute == 0 else None,
            room_temperature=20.0,
            relative_humidity=humidity,
            humidity_reported_at=now,
            outdoor_temperature=FREEZING,
            humidity_pair_is_complete=complete,
        ),
        AiringParams(),
    )


@pytest.mark.parametrize("mixed", [30.0, 90.0], ids=["dip", "peak"])
def test_a_mixed_pair_leaves_no_trace(mixed):
    before = _tick(AiringClosed(), 0, 60.0)

    assert _tick(before, 1, mixed, complete=False) == _tick(before, 1, 60.0)


def test_a_room_that_dried_is_finished_although_a_report_stays_away():
    """Eight minutes without a further fall count, whatever is on its way."""
    state = _tick(_tick(AiringClosed(), 0, 80.0), 1, 40.0)
    for minute in range(2, 9):
        state = _tick(state, minute, 90.0, complete=False)
    assert isinstance(state, AiringRunning)

    state = _tick(state, 9, 90.0, complete=False)

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.HUMIDITY


def test_without_any_complete_pair_the_time_decides():
    state = _tick(AiringClosed(), 0, None)
    for minute in range(1, 11):
        state = _tick(state, minute, 90.0 - 5 * minute, complete=False)

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TIME
