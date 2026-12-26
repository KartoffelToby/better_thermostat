"""The runner tells the anomaly detection what the thermostat would have learned.

In Home Assistant the detection reads the rate and the time constant a
``HeatLossTracker`` learned while the room was idle. A rate derived from the
simulated plant or from the controller's model would be right from the first
minute on and hide every fault in that path.
"""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.thermal_learning import HeatLossTracker

from ..adapters.tpi_adapter import TpiAdapter
from ..plant import PROFILE_MEASURED_P10, PROFILE_MEASURED_P90, PlantParams
from ..runner import run_scenario_with_series
from ..scenarios import S04_SETPOINT_DROP, S15_DAILY_CYCLE, ScenarioConfig

type Learned = tuple[float, float | None]


def _told(scenario: ScenarioConfig, plant: PlantParams) -> list[tuple[float, Learned]]:
    """Return the time of each cycle of the scored run, with the rate and the time constant told."""
    told: list[tuple[float, Learned]] = []
    observe = AnomalyEvidenceTracker.observe_snapshot

    def _spy(tracker, **readings):
        if told and readings["now_monotonic"] < told[-1][0]:
            told.clear()
        told.append(
            (
                readings["now_monotonic"],
                (
                    readings["heat_loss_rate_kelvin_per_min"],
                    readings["cooling_time_constant_minutes"],
                ),
            )
        )
        return observe(tracker, **readings)

    with patch.object(AnomalyEvidenceTracker, "observe_snapshot", _spy):
        run_scenario_with_series(
            TpiAdapter(), replace(scenario, anomaly_detection=True), plant_params=plant
        )
    return told


def test_the_detection_is_told_what_the_idle_room_taught() -> None:
    """It starts with nothing learned, and a leaky room teaches a shorter time constant."""
    leaky = _told(S15_DAILY_CYCLE, PROFILE_MEASURED_P10)
    tight = _told(S15_DAILY_CYCLE, PROFILE_MEASURED_P90)

    nothing_learned = HeatLossTracker()
    for told in (leaky, tight):
        assert told[0][1] == (nothing_learned.heat_loss_rate, None)
    leaky_rate, leaky_minutes = leaky[-1][1]
    _, tight_minutes = tight[-1][1]
    assert leaky_minutes is not None
    assert tight_minutes is not None
    assert leaky_minutes < tight_minutes
    assert leaky_rate > nothing_learned.heat_loss_rate


def test_a_restart_keeps_what_was_learned() -> None:
    """The store keeps the two learned values, so the restarted detection reads them."""
    restart_s = 20 * 3600.0
    told = _told(
        replace(S15_DAILY_CYCLE, controller_restart_t_s=restart_s), PROFILE_MEASURED_P10
    )

    before = [reading for t_s, reading in told if t_s < restart_s]
    after = [reading for t_s, reading in told if t_s >= restart_s]
    assert before[-1][1] is not None
    assert after[0] == before[-1]


@pytest.mark.parametrize("plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P90])
def test_a_room_that_never_heated_again_has_taught_nothing(plant: PlantParams) -> None:
    """The tracker reads an idle stretch once the heating ends it, as in production."""
    told = _told(replace(S04_SETPOINT_DROP, duration_minutes=60), plant)

    assert {time_constant for _, (_, time_constant) in told} == {None}
