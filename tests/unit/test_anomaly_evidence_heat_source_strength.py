"""The tracker grades a heat gain the radiator does not explain.

A gain above the room's baseline is weak or strong. The grade tells a
sunny window from a stove without naming the source, which the observer
cannot do.
"""

from __future__ import annotations

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatSourceStrength,
)


def _record(tracker: AnomalyEvidenceTracker, disturbance: float) -> None:
    """Record one MPC v2 observer reading with the given disturbance."""
    tracker.record_mpc_v2_diagnostics(
        now_monotonic=1000.0,
        room_temperature_hat=20.0,
        radiator_temperature_hat=25.0,
        disturbance_kelvin_per_min=disturbance,
        disturbance_at_bound=False,
        normalised_innovation=0.0,
        room_time_constant_minutes=80.0,
        k_rad_room_per_min=0.005,
        k_loss_per_min=0.001,
        learning_held=True,
        room_temperature=20.0,
        contact_open=False,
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

    _record(tracker, 0.012)
    assert tracker.heat_source_strength is HeatSourceStrength.STRONG

    _record(tracker, 0.008)
    assert tracker.heat_source_strength is HeatSourceStrength.WEAK

    _record(tracker, 0.012)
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
