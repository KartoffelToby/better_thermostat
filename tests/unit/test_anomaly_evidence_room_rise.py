"""The tracker reports how far the room stands above its average of the last hours.

The average follows the room with a time constant of six hours. It is
advanced on every committed cycle, whatever the contacts, so a room that
warms back after an open window reads as warmed up too.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.utils.anomaly_evidence import (
    DEFAULT_ROOM_AVERAGE_TAU_SECONDS,
    AnomalyEvidenceTracker,
)
from tests.factories import make_snapshot


def _observe(tracker: AnomalyEvidenceTracker, now: float, room: float):
    evidence, _ = tracker.observe_snapshot(
        now_monotonic=now,
        room_temperature=room,
        room_temperature_filtered=room,
        outdoor_temperature=5.0,
        temperature_slope_kelvin_per_min=0.0,
        heat_loss_rate_kelvin_per_min=None,
        cooling_time_constant_minutes=None,
        trv_raw_temperatures={},
    )
    return evidence


def _commit(tracker: AnomalyEvidenceTracker, now: float, room: float) -> None:
    snapshot = make_snapshot(
        now_monotonic=now, room_temperature=room, room_temperature_filtered=room
    )
    tracker.commit_cycle(snapshot, AnomalyState(), addressed_trvs=())


def test_the_average_has_a_time_constant_of_six_hours():
    """Six hours are long against a warm-up and short against a day."""
    assert DEFAULT_ROOM_AVERAGE_TAU_SECONDS == 6 * 3600.0


def test_a_tracker_that_has_committed_nothing_reports_no_rise():
    """Without a history there is no average to stand above."""
    assert _observe(AnomalyEvidenceTracker(), 0.0, 21.0).room_rise_kelvin is None


def test_a_held_room_stands_at_its_average():
    """A room held at one temperature has risen by nothing."""
    tracker = AnomalyEvidenceTracker()
    for minute in range(0, 600, 5):
        _commit(tracker, minute * 60.0, 21.0)

    assert _observe(tracker, 600 * 60.0, 21.0).room_rise_kelvin == pytest.approx(0.0)


def test_a_room_that_warmed_up_stands_above_its_average():
    """Three kelvin of warm-up within an hour leave the average far behind."""
    tracker = AnomalyEvidenceTracker()
    for minute in range(0, 600, 5):
        _commit(tracker, minute * 60.0, 18.0)
    for minute in range(600, 660, 5):
        _commit(tracker, minute * 60.0, 18.0 + 3.0 * (minute - 600) / 60.0)

    rise = _observe(tracker, 660 * 60.0, 21.0).room_rise_kelvin

    assert rise is not None
    assert 2.5 < rise < 3.0


def test_the_average_catches_up_with_a_held_room():
    """After a day at the new temperature the warm-up is over."""
    tracker = AnomalyEvidenceTracker()
    _commit(tracker, 0.0, 18.0)
    for minute in range(5, 24 * 60, 5):
        _commit(tracker, minute * 60.0, 21.0)

    rise = _observe(tracker, 24 * 3600.0, 21.0).room_rise_kelvin

    assert rise is not None
    assert rise < 0.1


def test_a_reset_forgets_the_average():
    """A tracker that starts over has no history."""
    tracker = AnomalyEvidenceTracker()
    _commit(tracker, 0.0, 18.0)
    tracker.reset()

    assert _observe(tracker, 60.0, 21.0).room_rise_kelvin is None


def test_the_raw_reading_stands_in_for_a_missing_filtered_one():
    """A snapshot without a filtered temperature advances the average on the raw one."""
    tracker = AnomalyEvidenceTracker()
    snapshot = make_snapshot(
        now_monotonic=0.0, room_temperature=18.0, room_temperature_filtered=None
    )
    tracker.commit_cycle(snapshot, AnomalyState(), addressed_trvs=())

    assert _observe(tracker, 60.0, 21.0).room_rise_kelvin == pytest.approx(3.0)


def test_a_cycle_without_a_room_reading_leaves_the_average_alone():
    """No reading moves nothing, and the average waits for the next one."""
    tracker = AnomalyEvidenceTracker()
    _commit(tracker, 0.0, 18.0)
    snapshot = make_snapshot(
        now_monotonic=3600.0, room_temperature=None, room_temperature_filtered=None
    )
    tracker.commit_cycle(snapshot, AnomalyState(), addressed_trvs=())

    assert _observe(tracker, 3660.0, 21.0).room_rise_kelvin == pytest.approx(3.0)
