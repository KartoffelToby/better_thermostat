"""The flight recorder carries the heating reference of the observer reading.

A diagnostics download shows why the sustained loss detector read a room
that heats as it did: against which reference, at which opening, learned
or not.
"""

from __future__ import annotations

from collections.abc import Mapping

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    snapshot_from_dict,
)
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    ObserverReading,
    ThermalEvidence,
)
from tests.factories import make_snapshot, make_state

REFERENCE = HeatingReference(
    disturbance_kelvin_per_min=-0.0215,
    heating_shortfall_kelvin_per_min=-0.03,
    commanded_valve_percent=80.0,
    learned=True,
)


def _recorded_observer(reference: HeatingReference | None) -> Mapping[str, object]:
    """Record one decision with ``reference`` and return the exported observer."""
    snapshot = make_snapshot(
        thermal_evidence=ThermalEvidence(
            observer=ObserverReading(
                age_seconds=60.0,
                normalised_innovation=0.0,
                disturbance_kelvin_per_min=-0.04,
                disturbance_at_bound=False,
                room_time_constant_minutes=480.0,
                disturbance_baseline_kelvin_per_min=0.0025,
                heating_reference=reference,
            ),
            cooling_window_slope_kelvin_per_min=0.0004,
        )
    )
    state = make_state()
    desired, _ = decide(snapshot, state)
    recorder = FlightRecorder()
    recorder.record(snapshot, state, desired)
    exported = recorder.export()[0]["snapshot"]
    assert isinstance(exported, dict)
    assert snapshot_from_dict(exported) == snapshot
    evidence = exported["thermal_evidence"]
    assert isinstance(evidence, dict)
    assert evidence["cooling_window_slope_kelvin_per_min"] == 0.0004
    observer = evidence["observer"]
    assert isinstance(observer, dict)
    return observer


def test_the_export_carries_the_heating_reference_and_replay_returns_it() -> None:
    """The reference, its shortfall, its opening and its state survive the export."""
    observer = _recorded_observer(REFERENCE)

    assert observer["heating_reference"] == {
        "disturbance_kelvin_per_min": -0.0215,
        "heating_shortfall_kelvin_per_min": -0.03,
        "commanded_valve_percent": 80.0,
        "learned": True,
    }


def test_a_reading_without_a_heating_reference_replays_without_one() -> None:
    """A reading from before the reference existed replays as one without it."""
    observer = _recorded_observer(None)

    assert observer["heating_reference"] is None
