"""Valve maintenance waits while Sleep keeps the valve still, for a day at most."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json

import pytest

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.maintenance import (
    MAX_WAIT_FOR_SLEEP,
    MaintenanceDue,
    MaintenanceIdle,
    evaluate_tick,
    finish_run,
    request_now,
    start_run,
)
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    state_from_dict,
)
from tests.factories import make_snapshot, make_state

NOW = datetime(2026, 1, 3, 0, 40, tzinfo=UTC)
TICK = timedelta(minutes=5)


def _tick(state, now=NOW, *, sleep_is_quiet=True, window_open=False):
    return evaluate_tick(
        state,
        now,
        window_open=window_open,
        has_enabled_trvs=True,
        sleep_is_quiet=sleep_is_quiet,
    )


def test_a_due_run_waits_an_hour_at_a_time():
    """The schedule moves on and remembers since when the run waits."""
    waiting = _tick(MaintenanceIdle(next_due=NOW))

    assert waiting == MaintenanceIdle(
        next_due=NOW + timedelta(hours=1), waits_for_sleep_since=NOW
    )


def test_a_run_that_is_not_due_waits_for_nothing():
    """Sleep moves no schedule that has not come up."""
    state = MaintenanceIdle(next_due=NOW + timedelta(days=3))

    assert _tick(state) == state


def test_the_run_starts_once_sleep_is_over():
    """The next due check after the end of Sleep arms it."""
    waiting = _tick(MaintenanceIdle(next_due=NOW))

    due = _tick(waiting, waiting.next_due, sleep_is_quiet=False)

    assert isinstance(due, MaintenanceDue)


def test_a_room_that_never_leaves_sleep_exercises_its_valve_after_a_day():
    """A valve held still for good is the one that seizes."""
    state = MaintenanceIdle(next_due=NOW)
    now = NOW
    while isinstance(state, MaintenanceIdle):
        state = _tick(state, now)
        now += TICK

    waited = now - TICK - NOW
    assert MAX_WAIT_FOR_SLEEP <= waited <= MAX_WAIT_FOR_SLEEP + timedelta(hours=1)
    assert MAX_WAIT_FOR_SLEEP == timedelta(days=1)


def test_an_open_window_still_postpones_a_run_that_has_waited_a_day():
    """The exercise opens the valve fully, whatever it waited for before."""
    state = MaintenanceIdle(next_due=NOW, waits_for_sleep_since=NOW - timedelta(days=2))

    postponed = _tick(state, window_open=True)

    assert postponed.next_due == NOW + timedelta(hours=1)


def test_a_wait_that_sleep_did_not_cause_starts_a_new_day():
    """A run a release held back all day has not waited for Sleep that long."""
    asleep = _tick(MaintenanceIdle(next_due=NOW))
    released = evaluate_tick(
        asleep,
        NOW + timedelta(hours=7),
        window_open=False,
        has_enabled_trvs=True,
        devices_released=True,
    )
    assert released == MaintenanceIdle(next_due=NOW + timedelta(hours=8))

    next_night = NOW + timedelta(hours=26)
    assert _tick(released, next_night) == MaintenanceIdle(
        next_due=next_night + timedelta(hours=1), waits_for_sleep_since=next_night
    )


def test_a_break_between_two_checks_starts_a_new_day():
    """The night after it is not the end of a day spent asleep."""
    waiting = MaintenanceIdle(
        next_due=NOW + timedelta(minutes=45),
        waits_for_sleep_since=NOW - timedelta(hours=23, minutes=15),
    )

    awake = _tick(waiting, sleep_is_quiet=False)
    assert awake == MaintenanceIdle(next_due=waiting.next_due)

    asleep = _tick(awake, NOW + TICK)
    assert _tick(asleep, waiting.next_due) == MaintenanceIdle(
        next_due=waiting.next_due + timedelta(hours=1),
        waits_for_sleep_since=waiting.next_due,
    )


def test_the_wait_ends_with_the_run():
    """The run after this one gets a day of its own."""
    state = MaintenanceIdle(next_due=NOW, waits_for_sleep_since=NOW - timedelta(days=2))

    finished = finish_run(start_run(_tick(state), 0.0), NOW + timedelta(days=7))

    assert finished == MaintenanceIdle(next_due=NOW + timedelta(days=7))


def test_a_run_an_anomaly_asks_for_waits_as_well():
    """It goes to the schedule, and its cooldown starts with the run."""
    idle = MaintenanceIdle(next_due=NOW + timedelta(days=3))

    asked = request_now(idle, NOW, 0.0, window_open=False, sleep_is_quiet=True)

    assert asked == MaintenanceIdle(next_due=NOW, anomaly_run_pending=True)
    assert isinstance(_tick(asked), MaintenanceIdle)
    assert isinstance(_tick(asked, sleep_is_quiet=False), MaintenanceDue)


@pytest.mark.parametrize("since", [None, NOW])
def test_the_wait_survives_the_export(since):
    """A maintainer reading the download sees why the run has not come."""
    state = make_state(
        maintenance=MaintenanceIdle(next_due=NOW, waits_for_sleep_since=since)
    )
    recorder = FlightRecorder()
    desired, _ = decide(make_snapshot(), state)
    recorder.record(make_snapshot(), state, desired)
    (entry,) = json.loads(json.dumps(recorder.export()))

    assert state_from_dict(entry["state"]).maintenance == state.maintenance


def test_an_export_from_before_the_wait_carries_none():
    """A download of an earlier version still loads."""
    state = make_state(maintenance=MaintenanceIdle(next_due=NOW))
    recorder = FlightRecorder()
    desired, _ = decide(make_snapshot(), state)
    recorder.record(make_snapshot(), state, desired)
    (entry,) = json.loads(json.dumps(recorder.export()))
    del entry["state"]["maintenance"]["waits_for_sleep_since"]

    assert state_from_dict(entry["state"]).maintenance == state.maintenance
