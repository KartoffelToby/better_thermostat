"""The tracker grades a heat gain the radiator does not explain.

A gain above the room's baseline that the room confirms, read with the
radiator at rest, is weak or strong. The grade tells a
sunny window from a stove without naming the source, which the observer
cannot do.
"""

from __future__ import annotations

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatSourceStrength,
)
from tests.factories import record_at_rest


def _record(
    tracker: AnomalyEvidenceTracker, disturbance: float, *, day: int = 1
) -> None:
    """Hold the disturbance with the radiator at rest for the ``day``-th time.

    Each call covers the eight hours after the one before, so the smoothed
    deviation settles on the disturbance.
    """
    record_at_rest(
        tracker, disturbance, until_monotonic=day * 8 * 3600.0, room_follows=True
    )


def test_a_room_at_its_baseline_has_no_heat_source() -> None:
    """Without a gain there is nothing to grade."""
    tracker = AnomalyEvidenceTracker()
    _record(tracker, 0.0)

    assert tracker.heat_source_strength is HeatSourceStrength.NONE


def test_a_gain_beyond_the_source_threshold_is_a_weak_source() -> None:
    """The gain that raises the heat source is a weak one."""
    tracker = AnomalyEvidenceTracker()
    _record(tracker, 0.006)

    assert tracker.heat_source_strength is HeatSourceStrength.WEAK


def test_a_gain_beyond_the_strong_threshold_is_a_strong_source() -> None:
    """A gain of about one kelvin per hour is a strong source."""
    tracker = AnomalyEvidenceTracker()
    _record(tracker, 0.016)

    assert tracker.heat_source_strength is HeatSourceStrength.STRONG


def test_a_strong_source_weakens_only_below_its_quieter_threshold() -> None:
    """The band between the strong thresholds holds the last grade."""
    tracker = AnomalyEvidenceTracker()
    _record(tracker, 0.016)

    _record(tracker, 0.012, day=2)
    assert tracker.heat_source_strength is HeatSourceStrength.STRONG

    _record(tracker, 0.008, day=3)
    assert tracker.heat_source_strength is HeatSourceStrength.WEAK

    _record(tracker, 0.012, day=4)
    assert tracker.heat_source_strength is HeatSourceStrength.WEAK


def test_a_loss_is_no_heat_source() -> None:
    """Heat that leaves the room is not graded as a source."""
    tracker = AnomalyEvidenceTracker()
    _record(tracker, -0.016)

    assert tracker.heat_source_strength is HeatSourceStrength.NONE


def test_a_reset_drops_the_strength() -> None:
    """A reset leaves no source behind."""
    tracker = AnomalyEvidenceTracker()
    _record(tracker, 0.016)

    tracker.reset()

    assert tracker.heat_source_strength is HeatSourceStrength.NONE
