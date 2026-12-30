"""The reference heats while the supply is warm, before a step that turns it cold.

The simulator gives each step the supply at its start
(``runner._drive_adapter``, ``plant.TwoStatePlant.step``). With 30 s steps
and a supply of 45 °C that falls to 15 °C at 120 s, the four steps of the
plan's first block still take heat; from 120 s on the radiator, by then
warmer than the supply, takes none and keeps what it holds.
"""

from __future__ import annotations

import numpy as np

from tests.benchmark import schedules
from tests.benchmark.adapters.base import BenchmarkContext
from tests.benchmark.adapters.oracle import IdealOracleAdapter
from tests.benchmark.plant import PlantParams
from tests.benchmark.runner import start_holding
from tests.benchmark.scenarios import ScenarioConfig

_ROOM = PlantParams()
_STEP_S = 30.0
_COLD_FROM_S = 120.0
#: A room at rest at 20 °C, two kelvin below its setpoint.
_SCENARIO = ScenarioConfig(
    name="supply_cold_after_two_minutes",
    description="Supply 45 °C for the plan's first block, 15 °C after it",
    duration_minutes=60,
    plant=_ROOM,
    setpoint_schedule=schedules.constant(22.0),
    outdoor_schedule=schedules.constant(20.0),
    initial_room_temperature=20.0,
    flow_temperature_schedule=schedules.step(_COLD_FROM_S, 45.0, 15.0),
)


def test_the_reference_heats_until_the_supply_turns_cold() -> None:
    """A cold supply stops the heat input from its own step on and leaves earlier blocks free."""
    oracle = IdealOracleAdapter(plant_params=_ROOM, objective="discomfort")
    run, _valve = start_holding(_SCENARIO, _ROOM)
    assert (run.T_room, run.T_rad) == (20.0, 20.0)
    oracle.observe_run(run, _SCENARIO, _STEP_S)
    flow_temperature = _SCENARIO.flow_temperature_schedule
    assert flow_temperature is not None

    commands: list[float] = []
    for step in range(5):
        t = step * _STEP_S
        out = oracle.step(
            BenchmarkContext(
                t=t,
                dt=_STEP_S,
                target_temperature=22.0,
                room_temperature=run.T_room,
                raw_room_temperature=run.T_room,
                trv_temperature=None,
                outdoor_temperature=20.0,
            )
        )
        assert out.valve_percent is not None
        commands.append(out.valve_percent)
        run.apply(_STEP_S, out.valve_percent, 20.0, 0.0, flow_temperature(t), True)

    plan = oracle._plan
    assert plan is not None
    # The solver leaves a block it holds at zero within its tolerance of it.
    assert plan.heat[0, 0] > 1.0
    assert np.abs(plan.heat[1:]).max() < 1e-9
    assert min(commands[:4]) > 1.0
    assert commands[4] == 0.0
    assert run.T_rad > 21.0
