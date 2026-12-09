"""The reference bounds every candidate's comfort.

``adapters/oracle.py`` plans on the exact plant. These tests hold its model
to the simulator, the reference to the components of its runs, and the
reference to the bound it promises on a few short scenarios in the fastest
and the slowest measured room.
"""

from __future__ import annotations

from dataclasses import replace
import math

import numpy as np
import pytest

from tests.benchmark.actuator import Actuator, ActuatorParams, ActuatorProfile
from tests.benchmark.adapters.oracle import OBJECTIVES, IdealOracleAdapter
from tests.benchmark.metrics import MetricValues
from tests.benchmark.plant import (
    PROFILE_MEASURED_P50,
    PlantParams,
    PlantState,
    TwoStatePlant,
)
from tests.benchmark.runner import (
    ADAPTER_FACTORIES,
    ORACLE_RUNS,
    PLANT_PROFILES,
    _Block,
    _block_cell,
    plant_named,
    reference_metrics,
    run_reference,
    run_scenario,
    start_holding,
)
from tests.benchmark.scenarios import ALL_SCENARIOS
from tests.benchmark.scoring import beaten_components

_RC2 = replace(PROFILE_MEASURED_P50, tau_wall_min=0.0)


@pytest.mark.parametrize("plant", [PROFILE_MEASURED_P50, _RC2], ids=["rc3", "rc2"])
def test_the_plan_steps_the_plant_as_the_simulator_does(plant: PlantParams) -> None:
    """One step of the planning model matches one step of the plant."""
    scenario = ALL_SCENARIOS["S11_solar_gain_morning"]
    oracle = IdealOracleAdapter(plant_params=plant)
    run, _valve = start_holding(scenario, plant)
    oracle.observe_run(run, scenario, 30.0)
    simulated = TwoStatePlant(plant, PlantState(T_room=20.3, T_rad=41.0, T_wall=12.5))
    x = np.array([41.0, 20.3, 12.5 if plant.tau_wall_min > 0.0 else 20.3])
    u, outdoor, gain, flow_temperature = 0.37, -3.0, 0.02, 58.0
    heat = plant.gain_heater * u * (flow_temperature - x[0])
    predicted = oracle._a @ x + oracle._b * heat + oracle._disturbance(outdoor, gain)

    state = simulated.step(
        30.0, u, outdoor, Q_K_per_min=gain, flow_temperature=flow_temperature
    )

    assert predicted[0] == pytest.approx(state.T_rad, abs=1e-12)
    assert predicted[1] == pytest.approx(state.T_room, abs=1e-12)
    if plant.tau_wall_min > 0.0:
        assert predicted[2] == pytest.approx(state.T_wall, abs=1e-12)


def test_a_valve_preview_moves_nothing() -> None:
    """The oracle reads the flow a command gives without moving the valve."""
    actuator = Actuator(
        ActuatorParams(profile=ActuatorProfile.EQUAL_PERCENTAGE, hysteresis_percent=5.0)
    )
    actuator.apply(50.0)

    assert actuator.flow_for(53.0) == pytest.approx(0.5**3)
    assert actuator.flow_for(60.0) == pytest.approx(0.6**3)
    assert actuator.applied_percent == 50.0


def test_the_pipe_shows_what_is_in_transit() -> None:
    """A pipe delay holds the commands the radiator sees next, oldest first."""
    plant = replace(PROFILE_MEASURED_P50, valve_command_delay_s=120.0)
    simulated = TwoStatePlant(
        plant, PlantState(T_room=20.0, T_rad=30.0, T_wall=15.0), initial_u=0.3
    )
    assert simulated.flows_in_transit(30.0) == [0.3] * 4

    simulated.step(30.0, 0.8, 5.0)

    assert simulated.flows_in_transit(30.0) == [0.3, 0.3, 0.3, 0.8]
    assert (
        TwoStatePlant(
            PROFILE_MEASURED_P50, PlantState(T_room=20.0, T_rad=30.0)
        ).flows_in_transit(30.0)
        == []
    )


def _metrics(discomfort: float, overshoot: float, settling: float, heat: float):
    return MetricValues(
        max_overshoot_K=overshoot,
        max_undershoot_K=0.0,
        settling_time_min=settling,
        steady_state_error_K=0.0,
        rmse_tracking_K=0.0,
        valve_cycle_count=0,
        integral_valve_percent_minutes=0.0,
        delivered_heat_K=heat,
        total_valve_travel_percent=heat * 10.0,
        run_duration_h=24.0,
        time_above_setpoint_K_h=0.0,
        time_below_setpoint_K_h=0.0,
        discomfort_K_h=discomfort,
        transient_duration_h=24.0,
        valve_sweet_spot_residency_percent=0.0,
    )


def test_the_reference_takes_each_component_from_its_best_run() -> None:
    """Comfort from the best run per component, travel and heat from the first."""
    tracking = _metrics(2.0, 0.4, 90.0, 30.0)
    reference = reference_metrics(
        [
            tracking,
            _metrics(0.5, 0.9, 40.0, 33.0),
            _metrics(1.5, 0.1, 80.0, 31.0),
            _metrics(3.0, 0.8, 10.0, 29.0),
        ]
    )

    assert reference.discomfort_K_h == 0.5
    assert reference.max_overshoot_K == 0.1
    assert reference.settling_time_min == 10.0
    assert reference.delivered_heat_K == tracking.delivered_heat_K
    assert reference.total_valve_travel_percent == tracking.total_valve_travel_percent


def test_a_run_ahead_beyond_its_tolerance_beats_the_reference() -> None:
    """Each component counts as beaten only beyond its tolerance."""
    reference = _metrics(1.0, 0.3, 60.0, 30.0)

    assert beaten_components(_metrics(0.95, 0.25, 59.0, 30.0), reference) == []
    assert beaten_components(_metrics(0.8, 0.1, 50.0, 30.0), reference) == [
        "discomfort",
        "overshoot",
        "settling",
    ]
    # A run that never settles counts as settling at the end of its phase.
    assert beaten_components(_metrics(1.0, 0.3, math.inf, 30.0), reference) == []


def test_every_reference_run_is_shared_across_seeds_and_sensors() -> None:
    """The reference reads the true room, so one cell serves every seed."""
    block = _Block("measured_p10", "measured_p10", True)
    args = type(
        "Args",
        (),
        {
            "plant_sweep": False,
            "sensor_overrides": {"noise_std_K": 0.2},
            "step_s": 30.0,
            "learned_sensor": True,
        },
    )()
    for label in ORACLE_RUNS.values():
        cells = {
            _block_cell(block, label, "S01_setpoint_step_small", seed, args)
            for seed in range(3)
        }
        assert len(cells) == 1
        (cell,) = cells
        assert cell.seed == 0
        assert cell.sensor_overrides == ()
        assert not cell.learned_sensor
    assert len(OBJECTIVES) == len(ORACLE_RUNS)


_CANDIDATES = ("pid", "tpi", "mpc_v2+prior480", "bangbang")

#: Short scenarios a steady-state feedback oracle loses on: a cold snap,
#: a window, sun, a valve deadband and a setpoint whipped every 8 min.
_BOUND_SCENARIOS = (
    "S07_outdoor_step_cold",
    "S09_window_open_short",
    "S11_solar_gain_morning",
    "S20_valve_deadband",
    "S36_user_override",
)


@pytest.mark.parametrize("room", ["measured_p10", "measured_p90"])
@pytest.mark.parametrize("name", _BOUND_SCENARIOS)
def test_no_candidate_beats_the_reference(name: str, room: str) -> None:
    """No candidate comes out ahead of the reference in a comfort component."""
    scenario = ALL_SCENARIOS[name]
    plant = PLANT_PROFILES[room]
    reference = run_reference(scenario, plant_params=plant)
    for controller in _CANDIDATES:
        metrics = run_scenario(
            ADAPTER_FACTORIES[controller](), scenario, plant_params=plant
        ).metrics
        assert beaten_components(metrics, reference) == [], controller


def test_the_reference_plans_a_room_the_sun_heats_past_the_flow() -> None:
    """Under a sun held for its whole horizon the radiator outruns the flow.

    The run without foresight plans with the sun of the moment held for
    days; in a room with a radiator coupled this strongly that leaves the
    planned radiator hotter than the flow, where it can take no heat.
    """
    plant = plant_named("ideal_73_bathroom787")
    run_scenario(
        IdealOracleAdapter(plant_params=plant),
        ALL_SCENARIOS["S11_solar_gain_morning"],
        plant_params=plant,
    )
