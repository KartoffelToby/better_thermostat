"""When a room warms up for an expected return, and when it gives up."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.better_thermostat.core.fsm.presence import (
    PresencePhase,
    PresenceState,
    hold,
    warm_up,
)

RETURN = datetime(2026, 1, 5, 17, 0, tzinfo=UTC)
AWAY = PresenceState(phase=PresencePhase.AWAY, started_at=RETURN - timedelta(hours=9))


def _phase_at(state, minutes_before, *, lead_minutes: float | None = 160):
    return warm_up(
        state,
        now=RETURN - timedelta(minutes=minutes_before),
        expected=RETURN,
        lead=None if lead_minutes is None else timedelta(minutes=lead_minutes),
    ).phase


def test_the_warm_up_starts_as_long_before_as_it_takes():
    assert _phase_at(AWAY, 161) == PresencePhase.AWAY
    assert _phase_at(AWAY, 160) == PresencePhase.PREHEATING


@pytest.mark.parametrize("lead_minutes", [241, 600, 100_000])
def test_a_slow_room_starts_four_hours_before_at_the_earliest(lead_minutes):
    assert _phase_at(AWAY, 241, lead_minutes=lead_minutes) == PresencePhase.AWAY
    assert _phase_at(AWAY, 240, lead_minutes=lead_minutes) == PresencePhase.PREHEATING


def test_a_warm_room_gets_its_setting_at_the_expected_time():
    assert _phase_at(AWAY, 1, lead_minutes=-30) == PresencePhase.AWAY
    assert _phase_at(AWAY, 0, lead_minutes=-30) == PresencePhase.PREHEATING


def test_an_hour_after_the_expected_time_the_room_gives_up_for_good():
    warming = warm_up(AWAY, now=RETURN, expected=RETURN, lead=timedelta(0))
    assert _phase_at(warming, -59) == PresencePhase.PREHEATING

    given_up = warm_up(
        warming, now=RETURN + timedelta(minutes=60), expected=RETURN, lead=timedelta(0)
    )

    assert given_up.phase == PresencePhase.AWAY
    for minutes_before in (200, 10, 0, -30, -90):
        assert _phase_at(given_up, minutes_before) == PresencePhase.AWAY


def test_no_warm_up_starts_an_hour_after_the_expected_time():
    assert _phase_at(AWAY, -60) == PresencePhase.AWAY


def test_no_warm_up_without_a_room_temperature():
    assert _phase_at(AWAY, 10, lead_minutes=None) == PresencePhase.AWAY


def test_a_running_warm_up_outlasts_a_missing_room_temperature():
    warming = replace(AWAY, phase=PresencePhase.PREHEATING)

    assert _phase_at(warming, 10, lead_minutes=None) == PresencePhase.PREHEATING


def test_a_setting_of_the_user_is_not_warmed_up_over():
    assert _phase_at(hold(AWAY), 10) == PresencePhase.AWAY


def test_without_an_expectation_a_warm_up_ends_and_can_start_again():
    warming = replace(AWAY, phase=PresencePhase.PREHEATING)

    ended = warm_up(warming, now=RETURN, expected=None, lead=timedelta(0))

    assert ended.phase == PresencePhase.AWAY
    assert _phase_at(ended, 10) == PresencePhase.PREHEATING


def test_a_room_somebody_is_in_does_not_warm_up():
    assert _phase_at(PresenceState(), 10) == PresencePhase.PRESENT
