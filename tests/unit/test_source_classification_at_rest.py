"""The source flags read the room only while the radiator is at rest.

The radiator heats the room for a while after its valve closed, and a coarse
room sensor steps every few tens of minutes. The heat source, the strong heat
source and the loss flag therefore read a smoothed deviation, and they change
only once the commanded group valve opening has stayed at 0 % for 90 minutes.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatSourceStrength,
    SourceReading,
)
from tests.factories import OBSERVER_STEP_SECONDS, record_at_rest, record_observer_step

MINUTE = 60.0
HOUR = 3600.0


def _run(
    tracker: AnomalyEvidenceTracker,
    *,
    after_monotonic: float,
    minutes: float,
    disturbance: float,
    valve_percent: float | None,
) -> float:
    """Record control cycles after ``after_monotonic`` and return the last time."""
    now = after_monotonic
    for _ in range(round(minutes * MINUTE / OBSERVER_STEP_SECONDS)):
        now += OBSERVER_STEP_SECONDS
        record_observer_step(
            tracker,
            now_monotonic=now,
            disturbance_kelvin_per_min=disturbance,
            commanded_valve_percent=valve_percent,
            room_follows=True,
        )
    return now


def _strong_source_room() -> tuple[AnomalyEvidenceTracker, float]:
    """Return a tracker that settled on a strong heat source at rest."""
    tracker = AnomalyEvidenceTracker()
    now = record_at_rest(tracker, 0.030, until_monotonic=8 * HOUR, room_follows=True)
    assert tracker.heat_source_strength is HeatSourceStrength.STRONG
    assert tracker.cool_source_active is False
    return tracker, now


def test_the_flags_hold_while_the_valve_is_open() -> None:
    """The radiator's own heat or a cold radiator does not rewrite the room."""
    tracker, now = _strong_source_room()

    now = _run(
        tracker, after_monotonic=now, minutes=180, disturbance=-0.030, valve_percent=40
    )

    assert tracker.heat_source_strength is HeatSourceStrength.STRONG
    assert tracker.cool_source_active is False
    assert tracker.source_reading is SourceReading.HELD


def test_the_flags_hold_while_the_radiator_cools_down() -> None:
    """For 90 minutes after the valve closed the radiator still heats the room."""
    tracker, now = _strong_source_room()
    now = _run(
        tracker, after_monotonic=now, minutes=60, disturbance=-0.030, valve_percent=40
    )

    now = _run(
        tracker, after_monotonic=now, minutes=85, disturbance=-0.030, valve_percent=0
    )

    assert tracker.heat_source_strength is HeatSourceStrength.STRONG
    assert tracker.cool_source_active is False
    assert tracker.source_reading is SourceReading.HELD


def test_the_flags_follow_the_room_once_the_radiator_is_at_rest() -> None:
    """After the cool-down the lasting loss is read and the gain is gone."""
    tracker, now = _strong_source_room()
    now = _run(
        tracker, after_monotonic=now, minutes=60, disturbance=-0.030, valve_percent=40
    )

    now = _run(
        tracker,
        after_monotonic=now,
        minutes=90 + 180,
        disturbance=-0.030,
        valve_percent=0,
    )

    assert tracker.heat_source_strength is HeatSourceStrength.NONE
    assert tracker.cool_source_active is True
    assert tracker.source_reading is SourceReading.LIVE


def test_a_short_opening_restarts_the_cool_down() -> None:
    """One step with the valve open heats the radiator again."""
    tracker, now = _strong_source_room()
    now = _run(
        tracker, after_monotonic=now, minutes=60, disturbance=-0.030, valve_percent=40
    )
    now = _run(
        tracker, after_monotonic=now, minutes=60, disturbance=-0.030, valve_percent=0
    )
    now = _run(
        tracker, after_monotonic=now, minutes=5, disturbance=-0.030, valve_percent=10
    )

    now = _run(
        tracker, after_monotonic=now, minutes=85, disturbance=-0.030, valve_percent=0
    )

    assert tracker.heat_source_strength is HeatSourceStrength.STRONG
    assert tracker.cool_source_active is False
    assert tracker.source_reading is SourceReading.HELD


def _quiet_room_at_rest() -> tuple[AnomalyEvidenceTracker, float]:
    """Return a tracker whose radiator is at rest in a room without a source."""
    tracker = AnomalyEvidenceTracker()
    now = record_at_rest(
        tracker, 0.0, until_monotonic=2 * HOUR, hours=2.0, room_follows=True
    )
    assert tracker.source_reading is SourceReading.LIVE
    return tracker, now


@pytest.mark.parametrize(
    ("deviation", "strength"),
    [(0.010, HeatSourceStrength.WEAK), (0.030, HeatSourceStrength.STRONG)],
)
def test_a_lasting_gain_at_rest_grades_the_heat_source(
    deviation: float, strength: HeatSourceStrength
) -> None:
    """A gain that lasts three hours is a source; its end is the end of it."""
    tracker, now = _quiet_room_at_rest()

    now = _run(
        tracker,
        after_monotonic=now,
        minutes=180,
        disturbance=deviation,
        valve_percent=0,
    )
    assert tracker.heat_source_strength is strength
    assert tracker.cool_source_active is False

    _run(tracker, after_monotonic=now, minutes=240, disturbance=0.0, valve_percent=0)
    assert tracker.heat_source_strength is HeatSourceStrength.NONE


def test_a_lasting_loss_at_rest_raises_the_loss_flag() -> None:
    """A loss that lasts three hours is an additional loss; its end clears it."""
    tracker, now = _quiet_room_at_rest()

    now = _run(
        tracker, after_monotonic=now, minutes=180, disturbance=-0.010, valve_percent=0
    )
    assert tracker.cool_source_active is True
    assert tracker.heat_source_strength is HeatSourceStrength.NONE

    _run(tracker, after_monotonic=now, minutes=240, disturbance=0.0, valve_percent=0)
    assert tracker.cool_source_active is False


def test_a_step_without_a_known_valve_opening_is_not_at_rest() -> None:
    """Without the opening nothing says the radiator has stopped heating."""
    tracker, now = _quiet_room_at_rest()

    _run(
        tracker, after_monotonic=now, minutes=180, disturbance=0.030, valve_percent=None
    )

    assert tracker.source_reading is SourceReading.HELD
    assert tracker.heat_source_strength is HeatSourceStrength.NONE


def test_a_reset_clears_the_flags_the_smoothing_and_the_rest() -> None:
    """After a reset the tracker starts from a room it knows nothing about."""
    tracker, now = _strong_source_room()

    tracker.reset()
    assert tracker.heat_source_strength is HeatSourceStrength.NONE
    assert tracker.source_reading is SourceReading.HELD

    now = _run(
        tracker, after_monotonic=now, minutes=85, disturbance=0.0, valve_percent=0
    )
    assert tracker.source_reading is SourceReading.HELD

    _run(tracker, after_monotonic=now, minutes=10, disturbance=0.0, valve_percent=0)
    assert tracker.source_reading is SourceReading.LIVE
    assert tracker.heat_source_strength is HeatSourceStrength.NONE
