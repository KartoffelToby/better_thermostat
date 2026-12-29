"""The quiet valve region says when the valve is set again while Sleep heats."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm.quiet_valve import (
    SETTING_INTERVAL_SECONDS,
    QuietValve,
    ValveCorrection,
    step,
)

START = datetime(2026, 1, 2, 23, 0, tzinfo=UTC)
TARGET = 18.0
HOUR = SETTING_INTERVAL_SECONDS


def _step(
    state: QuietValve | None,
    *,
    room: float | None = TARGET,
    at: float = 0.0,
    target: float = TARGET,
    tolerance: float = 1.0,
    sleep_heats: bool = True,
) -> QuietValve | None:
    return step(
        state,
        sleep_heats=sleep_heats,
        tolerance_kelvin=tolerance,
        room_temperature=room,
        target_temperature=target,
        now=START + timedelta(seconds=at),
        now_monotonic=at,
    )


def _started(room: float | None = TARGET) -> QuietValve:
    state = _step(None, room=room)
    assert state is not None
    return state


def test_the_first_cycle_of_sleep_sets_the_valve_once():
    """The start takes the calibration's answer, whichever way it moves the valve."""
    started = _started()

    assert started.set_at == START
    assert started.correction is None
    assert _step(started, at=7 * HOUR) == started


@pytest.mark.parametrize("room", [17.0, 17.4, 18.0, 18.6, 19.0])
def test_a_room_within_the_tolerance_leaves_the_valve_alone(room):
    """The edge of the tolerance still belongs to it."""
    started = _started()

    assert _step(started, room=room, at=5 * HOUR) == started


@pytest.mark.parametrize(
    ("room", "correction"),
    [(16.99, ValveCorrection.OPEN), (19.01, ValveCorrection.CLOSE)],
)
def test_a_room_outside_the_tolerance_sets_the_valve_again(room, correction):
    """The setting says which way the valve may move."""
    again = _step(_started(), room=room, at=HOUR)

    assert again is not None
    assert again.correction is correction
    assert again.set_at == START + timedelta(hours=1)


def test_the_valve_is_set_at_most_once_an_hour():
    """A room that stays outside the tolerance waits for its hour to pass."""
    started = _started(room=21.0)

    assert _step(started, room=21.0, at=HOUR - 1) == started
    second = _step(started, room=21.0, at=HOUR)
    assert second != started
    assert _step(second, room=21.0, at=2 * HOUR - 1) == second


def test_a_new_target_sets_the_valve_at_once():
    """The target is the user's word, so it waits for no hour."""
    again = _step(_started(), target=19.5, at=60.0)

    assert again is not None
    assert again.target_temperature == 19.5
    assert again.correction is None


@pytest.mark.parametrize(
    ("room", "correction"),
    [(None, None), (15.0, None), (19.0, None), (19.01, ValveCorrection.SHUT)],
)
def test_a_night_that_starts_too_warm_starts_with_a_shut_valve(room, correction):
    """The room has to cool first, whatever the calibration plans for later."""
    assert _started(room).correction is correction


def test_a_lower_target_shuts_the_valve_of_a_room_that_is_now_too_warm():
    """The same holds for a target the user lowers during the night."""
    again = _step(_started(), target=16.0, at=60.0)

    assert again is not None
    assert again.correction is ValveCorrection.SHUT


def test_a_shut_valve_is_set_again_once_the_room_is_too_cold():
    """Until then every hour asks for a valve that is no further open."""
    shut = _started(21.0)

    later = _step(shut, room=20.0, at=HOUR)
    assert later is not None
    assert later.correction is ValveCorrection.CLOSE
    assert _step(later, room=17.5, at=3 * HOUR) == later
    opened = _step(later, room=16.9, at=4 * HOUR)
    assert opened is not None
    assert opened.correction is ValveCorrection.OPEN


def test_a_room_without_a_reading_sets_nothing():
    """Nothing says the room left the tolerance."""
    started = _started()

    assert _step(started, room=None, at=5 * HOUR) == started


@pytest.mark.parametrize("ended", [{"sleep_heats": False}, {"tolerance": 0.0}])
def test_the_quiet_ends_with_sleep_and_with_the_tolerance(ended):
    """Heating that resumes later starts with a new setting."""
    started = _started()

    assert _step(started, at=60.0, **ended) is None
    assert _step(None, at=120.0) != started


def test_a_tolerance_of_a_tenth_is_not_lost_to_float_noise():
    """20.3 minus 20.0 is a hair above 0.3."""
    started = _step(None, room=20.0, target=20.0, tolerance=0.3)

    assert _step(started, room=20.3, target=20.0, tolerance=0.3, at=HOUR) == started


@settings(max_examples=200)
@given(
    rooms=st.lists(
        st.none() | st.floats(min_value=5.0, max_value=30.0), min_size=1, max_size=120
    ),
    tolerance=st.floats(min_value=0.1, max_value=3.0),
)
def test_a_night_without_a_new_target_makes_one_setting_an_hour_at_most(
    rooms, tolerance
):
    """Whatever the room does, two settings are at least an hour apart."""
    state = None
    set_at = []
    for minute, room in enumerate(rooms):
        at = minute * 300.0
        previous, state = state, _step(state, room=room, at=at, tolerance=tolerance)
        if state != previous:
            set_at.append(at)

    assert set_at[0] == 0.0
    assert all(b - a >= HOUR for a, b in zip(set_at, set_at[1:], strict=False))
