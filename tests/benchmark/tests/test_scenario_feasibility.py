"""Every scored scenario must leave the oracle headroom to hold its setpoint.

A scenario whose setpoint the plant cannot hold saturates every controller
at a fully open valve: the run then measures the plant's capacity, not the
controller, and a naive controller ties the oracle.
"""

from __future__ import annotations

import pytest

from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.runner import (
    MEASURED_ROOMS,
    PLANT_PROFILES,
    _plant_time_scale,
    flow_temperature_at,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, runs_in_every_room

# Steady-state valve opening above which the oracle has too little authority
# left to reject a disturbance.
_MAX_STEADY_STATE_VALVE_PCT = 90.0
_SAMPLE_INTERVAL_S = 300

_RUNS = [
    (name, room)
    for name, scenario in sorted(ALL_SCENARIOS.items())
    for room in (MEASURED_ROOMS if runs_in_every_room(scenario) else (None,))
]


@pytest.mark.parametrize(("name", "room"), _RUNS)
def test_oracle_can_hold_every_setpoint_of_the_scenario(
    name: str, room: str | None
) -> None:
    """The steady-state valve stays below the headroom limit at every sample.

    A scenario that runs in every room is checked in each measured room, over
    the duration the runner stretches it to there.
    """
    scenario = ALL_SCENARIOS[name]
    plant = scenario.plant if room is None else PLANT_PROFILES[room]
    oracle = IdealOracleAdapter(plant_params=plant)
    duration_s = scenario.duration_minutes * 60 * max(1.0, _plant_time_scale(plant))
    worst = max(
        (
            oracle.steady_state_valve_percent(
                scenario.setpoint_schedule(float(t)),
                scenario.outdoor_schedule(float(t)),
                flow_temperature_at(scenario, float(t)),
            ),
            t,
        )
        for t in range(0, int(duration_s) + 1, _SAMPLE_INTERVAL_S)
    )
    assert worst[0] <= _MAX_STEADY_STATE_VALVE_PCT, (
        f"{name} needs {worst[0]:.0f} % valve at t={worst[1] / 60:.0f} min"
    )
