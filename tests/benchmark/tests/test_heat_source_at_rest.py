"""The additional heat source in a closed loop: found in a room that warms, not in one that cools.

The observer's disturbance climbs for hours after the valve shut, so its
deviation alone flags a source each night. The runs here read the flag from
the real observer, the real room sensor model and the cooling rate the
runner's ``HeatLossTracker`` learns from the room.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatSourceStrength,
)

from ..adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from ..plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P90,
    PlantParams,
)
from ..runner import run_scenario
from ..scenarios import (
    S15_DAILY_CYCLE,
    S42_OPEN_INTERIOR_DOOR,
    ScenarioConfig,
    realised,
)

HOUR_S = 3600.0
DAY_S = 24 * HOUR_S
SOURCE_STARTS_S = 13 * HOUR_S


@dataclass(frozen=True)
class _ObserverStep:
    """What the heat source sensor showed after one observer step."""

    t_s: float
    strength: HeatSourceStrength
    deviation_flags: bool


def _observer_steps(scenario: ScenarioConfig) -> list[_ObserverStep]:
    """Run ``scenario`` with MPC v2 and return each observer step of the scored run."""
    steps: list[_ObserverStep] = []
    record = AnomalyEvidenceTracker.record_mpc_v2_diagnostics

    def _record(tracker, **diagnostics):
        now = diagnostics["now_monotonic"]
        deviation = (
            diagnostics["disturbance_kelvin_per_min"]
            - tracker.disturbance_baseline_kelvin_per_min
        )
        record(tracker, **diagnostics)
        if steps and now < steps[-1].t_s:
            steps.clear()
        steps.append(
            _ObserverStep(now, tracker.heat_source_strength, deviation >= 0.005)
        )

    with patch.object(AnomalyEvidenceTracker, "record_mpc_v2_diagnostics", _record):
        run_scenario(MpcV2ProductionAdapter(), scenario)
    return steps


def _days_without_a_source(plant: PlantParams) -> ScenarioConfig:
    """Return two daily cycles of S15 in ``plant``: nothing but the radiator heats."""
    return replace(
        S15_DAILY_CYCLE,
        name="days_without_a_source",
        duration_minutes=2 * 24 * 60,
        plant=plant,
        setpoint_schedule=lambda t: S15_DAILY_CYCLE.setpoint_schedule(t % DAY_S),
        outdoor_schedule=lambda t: S15_DAILY_CYCLE.outdoor_schedule(t % DAY_S),
        anomaly_detection=True,
    )


def _gain_that_warms_the_room_by(kelvin_per_hour: float) -> float:
    """Return a gain that also covers what the room's air loses at 19.5 °C."""
    plant = S42_OPEN_INTERIOR_DOOR.plant
    return kelvin_per_hour / 60.0 + (19.5 - 5.0) / plant.tau_room_min


def _source_in_a_resting_room(
    gain_kelvin_per_min: float, hours: float
) -> ScenarioConfig:
    """Return 8 hours of heating, a setback, and a source 5 hours into it."""
    ends_s = SOURCE_STARTS_S + hours * HOUR_S
    return replace(
        S42_OPEN_INTERIOR_DOOR,
        name="source_in_a_resting_room",
        duration_minutes=round(ends_s / 60.0) + 4 * 60,
        setpoint_schedule=lambda t: 21.0 if t < 8 * HOUR_S else 17.0,
        extra_disturbance_schedule=lambda t: (
            gain_kelvin_per_min if SOURCE_STARTS_S <= t < ends_s else 0.0
        ),
    )


def _switched_on(steps: Sequence[_ObserverStep]) -> int:
    """Count the times the heat source flag turned on."""
    active = [step.strength is not HeatSourceStrength.NONE for step in steps]
    return sum(now and not before for before, now in zip([False, *active], active))


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize(
    "plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PROFILE_MEASURED_P90]
)
def test_two_days_without_a_source_flag_none(plant: PlantParams, seed: int) -> None:
    """The observer reads a gain at rest each night, and the cooling room denies it."""
    steps = _observer_steps(realised(_days_without_a_source(plant), seed))

    assert any(step.deviation_flags for step in steps)
    assert {step.strength for step in steps} == {HeatSourceStrength.NONE}


@pytest.mark.parametrize("seed", range(8))
def test_a_source_of_two_kelvin_an_hour_is_found_once_within_half_an_hour(
    seed: int,
) -> None:
    """The flag turns on within 30 minutes and is gone within 90 minutes of the end."""
    source = _source_in_a_resting_room(_gain_that_warms_the_room_by(2.0), 1.0)
    steps = _observer_steps(realised(source, seed))
    found = [step.t_s for step in steps if step.strength is not HeatSourceStrength.NONE]

    assert _switched_on(steps) == 1
    assert SOURCE_STARTS_S <= found[0] <= SOURCE_STARTS_S + 30 * 60.0
    assert found[-1] <= SOURCE_STARTS_S + HOUR_S + 90 * 60.0


@pytest.mark.parametrize("gain_kelvin_per_min", [0.008, 0.0145])
@pytest.mark.parametrize("seed", range(8))
def test_a_gain_below_the_strong_threshold_is_found_once_and_stays_weak(
    seed: int, gain_kelvin_per_min: float
) -> None:
    """A gentle source shows within 100 minutes and reads weak until it ends."""
    steps = _observer_steps(
        realised(_source_in_a_resting_room(gain_kelvin_per_min, 3.0), seed)
    )
    found = [step.t_s for step in steps if step.strength is not HeatSourceStrength.NONE]

    assert _switched_on(steps) == 1
    assert SOURCE_STARTS_S <= found[0] <= SOURCE_STARTS_S + 100 * 60.0
    assert HeatSourceStrength.STRONG not in {step.strength for step in steps}
