"""The held-room signature of a sustained heat loss needs an open valve.

A room that does not fall while its disturbance stands below the learned
heating reference is a loss the heating makes up for only while the valve
is open in effect. With the valve shut nothing heats the room, so a held
room says nothing about a loss the heating covers. The review of ticket 08
found that the open-valve condition could be dropped without a test
noticing.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    ObserverReading,
    ThermalEvidence,
    TrvReported,
)
from tests.factories import make_snapshot

CYCLE_SECONDS = 300.0
TRV = "climate.trv1"
TARGET = 20.5
REFERENCE_KELVIN_PER_MIN = 0.0025
DISTURBANCE_KELVIN_PER_MIN = -0.006


def _held_room(now: float, valve_percent_in_effect: float):
    """Return a snapshot of a room held at its target, its loss below the threshold.

    The disturbance stands 0.0085 K/min below the learned reference, past
    the loss threshold of 0.007. The room neither falls nor cools faster
    than expected over the cooling window. Its TRV reads a hot radiator, so
    the valve alone decides.
    """
    return make_snapshot(
        now_monotonic=now,
        heat_target_temperature=TARGET,
        room_temperature=TARGET,
        room_temperature_filtered=TARGET,
        temperature_slope=0.0,
        trvs={TRV: TrvReported(entity_id=TRV, raw_temperature=TARGET + 10.0)},
        thermal_evidence=ThermalEvidence(
            expected_passive_slope_kelvin_per_min=-0.0023,
            observer=ObserverReading(
                age_seconds=60.0,
                normalised_innovation=0.0,
                disturbance_kelvin_per_min=DISTURBANCE_KELVIN_PER_MIN,
                disturbance_at_bound=False,
                room_time_constant_minutes=900.0,
                disturbance_baseline_kelvin_per_min=REFERENCE_KELVIN_PER_MIN,
                heating_reference=HeatingReference(
                    disturbance_kelvin_per_min=REFERENCE_KELVIN_PER_MIN,
                    heating_shortfall_kelvin_per_min=-0.03,
                    commanded_valve_percent=valve_percent_in_effect,
                    learned=True,
                ),
            ),
            room_rise_kelvin=0.0,
            cooling_residual_kelvin_per_min=0.0,
            cooling_window_slope_kelvin_per_min=0.0,
        ),
    )


def _phases(valve_percent_in_effect: float) -> list[an.FaultPhase]:
    """Step the anomaly region through an hour of the held room."""
    state = an.AnomalyState()
    phases = []
    for index in range(1, 13):
        state = an.step(
            state,
            _held_room(index * CYCLE_SECONDS, valve_percent_in_effect),
            control_mode=ControlMode.OPTIMAL,
            heating_blocked_by=None,
            contact_open=False,
            addressed_trvs=(TRV,),
        )
        phases.append(state.parasitic_loss.phase)
    return phases


def test_a_held_room_with_its_valve_shut_starts_no_sustained_loss() -> None:
    """The reference is learned and the shift is below the threshold; the valve is shut."""
    assert set(_phases(0.0)) == {an.FaultPhase.CLEAR}


@pytest.mark.parametrize("valve_percent_in_effect", [5.0, 30.0, 100.0])
def test_the_same_room_with_its_valve_open_finds_the_loss(
    valve_percent_in_effect: float,
) -> None:
    """With the valve open in effect the same room is a loss the heating makes up for."""
    assert _phases(valve_percent_in_effect)[-1] is an.FaultPhase.ACTIVE
