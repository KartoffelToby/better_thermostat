"""An unmonitored open window is found in every measured room, and only a window is.

The detector reads the room's fall against its passive rate, which the
runner takes from a ``HeatLossTracker`` as the thermostat does. A leaky, a
median and a tight room each draw their own sensor noise.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.desired import AnomalyCode

from ..adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from ..plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P90,
    PlantParams,
)
from ..runner import run_scenario_with_series
from ..scenarios import S10_WINDOW_OPEN_LONG, S15_DAILY_CYCLE, ScenarioConfig, realised

DAY_S = 24 * 3600.0
WINDOW_OPENS_S = 3600.0
FOUND_WITHIN_S = 360.0

rooms = pytest.mark.parametrize(
    "plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PROFILE_MEASURED_P90]
)
draws = pytest.mark.parametrize("seed", range(4))


def _rapid_loss_times(
    scenario: ScenarioConfig, plant: PlantParams, seed: int
) -> list[float]:
    """Run ``scenario`` with MPC v2 and return the times a rapid loss shows."""
    monitored = replace(scenario, anomaly_detection=True)
    _, series = run_scenario_with_series(
        MpcV2ProductionAdapter(), realised(monitored, seed), plant_params=plant
    )
    return [
        t_s
        for t_s, codes in zip(series.t_s, series.anomalies, strict=True)
        if AnomalyCode.UNEXPECTED_RAPID_LOSS.value in codes
    ]


@rooms
@draws
def test_an_unmonitored_window_is_found_within_six_minutes(
    plant: PlantParams, seed: int
) -> None:
    """The window opens after an hour; no contact tells the thermostat."""
    found = _rapid_loss_times(
        replace(S10_WINDOW_OPEN_LONG, controller_sees_window=False), plant, seed
    )

    assert WINDOW_OPENS_S < found[0] <= WINDOW_OPENS_S + FOUND_WITHIN_S


@rooms
@draws
def test_two_days_without_a_window_give_no_rapid_loss(
    plant: PlantParams, seed: int
) -> None:
    """The rate is a default on the first evening and learned on the second."""
    days = replace(
        S15_DAILY_CYCLE,
        name="days_without_a_window",
        duration_minutes=2 * 24 * 60,
        setpoint_schedule=lambda t: S15_DAILY_CYCLE.setpoint_schedule(t % DAY_S),
        outdoor_schedule=lambda t: S15_DAILY_CYCLE.outdoor_schedule(t % DAY_S),
    )

    assert _rapid_loss_times(days, plant, seed) == []
