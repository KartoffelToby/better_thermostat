"""The airing region: when an open window has done its work."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math

from hypothesis import given, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringObservation,
    AiringParams,
    AiringPhase,
    AiringReason,
    AiringRunning,
    AiringState,
    step as airing_step,
)

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
OPENED_MONOTONIC = 5_000.0
TICK_SECONDS = 60.0


def step(state: AiringState, observation: AiringObservation) -> AiringState:
    """Step the region of a room that may cool as far as it likes."""
    return airing_step(
        state, observation, AiringParams(temperature_drop_kelvin=math.inf)
    )


def _seen(
    seconds: float,
    *,
    window_open: bool | None = None,
    would_heat: bool = True,
    outdoor_temperature: float | None = None,
) -> AiringObservation:
    """Return what the thermostat sees ``seconds`` after the window opened."""
    return AiringObservation(
        now=OPENED_AT + timedelta(seconds=seconds),
        now_monotonic=OPENED_MONOTONIC + seconds,
        window_open=window_open,
        would_heat=would_heat,
        outdoor_temperature=outdoor_temperature,
    )


def _opened(outdoor_temperature: float | None = None) -> AiringState:
    """Return the region right after the window opened."""
    return step(
        AiringClosed(),
        _seen(0, window_open=True, outdoor_temperature=outdoor_temperature),
    )


def test_a_closed_window_is_no_airing():
    """An airing needs a contact that reports an open window."""
    assert step(AiringClosed(), _seen(0)).phase is AiringPhase.CLOSED
    assert step(AiringClosed(), _seen(0, window_open=False)) == AiringClosed()


def test_an_airing_starts_with_the_opening_contact():
    """The airing dates from the reading that opened the window."""
    state = _opened()

    assert isinstance(state, AiringRunning)
    assert state.phase is AiringPhase.AIRING
    assert state.started_at == OPENED_AT


def test_a_reading_without_the_contact_keeps_the_airing():
    """A temperature, a humidity or a tick says nothing about the contact."""
    assert step(_opened(), _seen(60)).phase is AiringPhase.AIRING


@pytest.mark.parametrize(
    ("outdoor_temperature", "minutes"),
    [
        (-5.0, 10),
        (0.0, 10),
        (3.0, 14),
        (7.5, 20),
        (12.0, 26),
        (15.0, 30),
        (20.0, 30),
        (None, 20),
    ],
)
def test_the_time_limit_follows_the_outdoor_temperature(outdoor_temperature, minutes):
    """Cold air exchanges faster, so the airing is over sooner in winter."""
    state = _opened(outdoor_temperature)
    for minute in range(1, minutes):
        state = step(
            state, _seen(minute * TICK_SECONDS, outdoor_temperature=outdoor_temperature)
        )
        assert state.phase is AiringPhase.AIRING, minute

    state = step(
        state, _seen(minutes * TICK_SECONDS, outdoor_temperature=outdoor_temperature)
    )

    assert state == AiringFinished(
        started_at=OPENED_AT,
        finished_at=OPENED_AT + timedelta(minutes=minutes),
        reason=AiringReason.TIME,
    )


def test_a_room_that_would_not_heat_is_never_finished():
    """Without a call for heat an open window costs no heat."""
    state = step(_opened(), _seen(24 * 3600, would_heat=False))

    assert state.phase is AiringPhase.AIRING


def test_a_limit_that_passed_counts_once_the_room_would_heat():
    """The airing dates from the opening, not from the return of the heat."""
    state = step(_opened(), _seen(3600, would_heat=False))

    state = step(state, _seen(3660))

    assert isinstance(state, AiringFinished)
    assert state.started_at == OPENED_AT


def test_closing_ends_the_airing_and_opening_starts_a_new_one():
    """Each opening is an airing of its own."""
    finished = step(_opened(), _seen(3600))
    assert finished.phase is AiringPhase.FINISHED

    closed = step(finished, _seen(3700, window_open=False))
    assert closed == AiringClosed()

    again = step(closed, _seen(3800, window_open=True))
    assert isinstance(again, AiringRunning)
    assert again.started_at == OPENED_AT + timedelta(seconds=3800)


@given(
    readings=st.lists(
        st.tuples(
            st.floats(min_value=0, max_value=7200),
            st.sampled_from([None, True]),
            st.booleans(),
            st.none() | st.floats(min_value=-30, max_value=40),
        ),
        max_size=30,
    )
)
def test_finished_lasts_until_the_window_closes(readings):
    """No reading takes a finished airing back while the window is open."""
    state = _opened()
    elapsed = 0.0
    for seconds, window_open, would_heat, outdoor_temperature in readings:
        elapsed += seconds
        before = state
        state = step(
            before,
            _seen(
                elapsed,
                window_open=window_open,
                would_heat=would_heat,
                outdoor_temperature=outdoor_temperature,
            ),
        )
        assert state.phase is not AiringPhase.CLOSED
        if before.phase is AiringPhase.FINISHED:
            assert state == before
