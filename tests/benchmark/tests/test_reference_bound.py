"""The reference bounds every candidate's comfort.

``adapters/oracle.py`` plans on the exact plant. These tests hold its model
to the simulator, the reference to the components of its runs, and the
reference to the bound it promises on a few short scenarios in the fastest
and the slowest measured room.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from tests.benchmark.actuator import (
    Actuator,
    ActuatorParams,
    ActuatorProfile,
    least_opening,
)
from tests.benchmark.adapters import oracle as oracle_module
from tests.benchmark.adapters.base import BenchmarkContext
from tests.benchmark.adapters.oracle import OBJECTIVES, IdealOracleAdapter, Objective
from tests.benchmark.edge_cases import EdgeCase
from tests.benchmark.metrics import MetricValues
from tests.benchmark.plant import (
    PROFILE_MEASURED_P50,
    PlantParams,
    PlantState,
    TwoStatePlant,
)
from tests.benchmark.rooms import FITTED_ROOMS, TRAIN, headroom, rooms_of
from tests.benchmark.runner import (
    ADAPTER_FACTORIES,
    ORACLE,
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
    predicted = (
        oracle._a @ x + oracle._b[:, 0] * heat + oracle._disturbance(outdoor, gain)
    )

    state = simulated.step(
        30.0, u, outdoor, Q_K_per_min=gain, flow_temperature=flow_temperature
    )

    assert predicted[0] == pytest.approx(state.T_rad, abs=1e-12)
    assert predicted[1] == pytest.approx(state.T_room, abs=1e-12)
    if plant.tau_wall_min > 0.0:
        assert predicted[2] == pytest.approx(state.T_wall, abs=1e-12)


@pytest.mark.parametrize("objective", ["tracking", "overshoot"])
def test_the_plan_sees_the_room_at_every_step_it_constrains(
    objective: Objective,
) -> None:
    """The inner steps' state follows the plant step by step, windows included."""
    scenario = ALL_SCENARIOS["S21_stochastic_windows"]
    plant = PROFILE_MEASURED_P50
    oracle = IdealOracleAdapter(plant_params=plant, objective=objective)
    run, _valve = start_holding(scenario, plant)
    oracle.observe_run(run, scenario, 30.0)
    origin = 560
    timeline = oracle._timeline_through(origin + oracle._horizon + 1)
    x0 = np.array([45.0, 20.8, 14.0])
    outlook = (
        oracle._held_outlook(x0, origin, origin, timeline)
        if objective == "tracking"
        else oracle._clairvoyant_outlook(x0, origin, timeline)
    )
    heat = np.random.default_rng(3).uniform(0.0, 2.0, len(oracle._block_len))
    predicted = outlook.step_free + np.einsum("ibk,b->ik", outlook.step_gain, heat)

    free = timeline.free_response
    held = oracle._disturbance(
        float(timeline.outdoor[origin]), float(timeline.gain[origin])
    )
    x = x0
    states = []
    for j in range(len(oracle._heat_block)):
        i = origin + j
        if objective == "tracking":
            available = float(
                timeline.delivered[origin] and not timeline.window_open[origin]
            )
            w = held
        else:
            available = timeline.heat_available[i]
            w = free[i + 1] - oracle._a @ free[i]
        x = (
            oracle._a @ x
            + oracle._b[:, 0] * heat[oracle._heat_block[j]] * available
            + w
        )
        states.append(x)
    expected = np.array(states)[oracle._step_ends - 1]

    assert len(predicted) > 100
    np.testing.assert_allclose(predicted, expected, atol=1e-9)
    if objective == "overshoot":
        # The window that opens inside a ten-minute block lies among the steps.
        assert outlook.step_scored.all()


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


def _metrics(
    discomfort: float,
    overshoot: float,
    settling: float,
    heat: float,
    settling_error: float = 0.0,
):
    return MetricValues(
        max_overshoot_K=overshoot,
        max_undershoot_K=0.0,
        settling_time_min=settling,
        steady_state_error_K=0.0,
        rmse_tracking_K=0.0,
        valve_cycle_count=0,
        integral_valve_percent_minutes=0.0,
        delivered_heat_K=heat,
        heat_per_kelvin_K=heat / 20.0,
        total_valve_travel_percent=heat * 10.0,
        motor_start_count=0.0,
        motor_starts_per_day=0.0,
        radio_write_count=0,
        radio_writes_per_day=0.0,
        run_duration_h=24.0,
        time_above_setpoint_K_h=0.0,
        time_below_setpoint_K_h=0.0,
        discomfort_K_h=discomfort,
        transient_duration_h=24.0,
        valve_sweet_spot_residency_percent=0.0,
        settling_scored=True,
        settling_window_min=24.0 * 60.0,
        settling_error_K_h=settling_error,
        held_offset_K=0.0,
    )


def test_the_reference_takes_each_component_from_its_best_run() -> None:
    """Comfort from the best run per component, travel and heat from the first."""
    tracking = _metrics(2.0, 0.4, 90.0, 30.0, settling_error=0.9)
    reference = reference_metrics(
        [
            tracking,
            _metrics(0.5, 0.9, 40.0, 33.0, settling_error=0.4),
            _metrics(1.5, 0.1, 80.0, 31.0, settling_error=0.8),
            _metrics(3.0, 0.8, 10.0, 29.0, settling_error=0.1),
        ]
    )

    assert reference.discomfort_K_h == 0.5
    assert reference.max_overshoot_K == 0.1
    assert reference.settling_time_min == 10.0
    assert reference.settling_error_K_h == 0.1
    assert reference.delivered_heat_K == tracking.delivered_heat_K
    assert reference.total_valve_travel_percent == tracking.total_valve_travel_percent


def test_a_run_ahead_beyond_its_tolerance_beats_the_reference() -> None:
    """Each component counts as beaten only beyond its tolerance."""
    # Settling is averaged under its lateness weight over half the 24 h
    # window: 12 h.
    reference = _metrics(1.0, 0.3, 60.0, 30.0, settling_error=0.6)

    assert (
        beaten_components(
            _metrics(0.95, 0.25, 59.0, 30.0, settling_error=0.55), reference
        )
        == []
    )
    assert beaten_components(
        _metrics(0.8, 0.1, 50.0, 30.0, settling_error=0.5), reference
    ) == ["discomfort", "overshoot", "settling"]
    # Settling earlier by the clock beats nothing where the room is as far
    # out late in the window.
    assert (
        beaten_components(_metrics(1.0, 0.3, 10.0, 30.0, settling_error=0.6), reference)
        == []
    )


def _args(rooms: str = "train"):
    return type(
        "Args",
        (),
        {
            "plant_sweep": False,
            "sensor_overrides": {"noise_std_K": 0.2},
            "step_s": 30.0,
            "learned_sensor": True,
            "rooms": rooms,
            "edge_case": EdgeCase(),
        },
    )()


def test_every_reference_run_is_shared_across_seeds_and_sensors() -> None:
    """The reference reads the true room, so one cell serves every seed."""
    block = _Block("measured_p10", "measured_p10", ("S01_setpoint_step_small",))
    for label in ORACLE_RUNS.values():
        cells = {
            _block_cell(block, label, "S01_setpoint_step_small", seed, _args())
            for seed in range(3)
        }
        assert len(cells) == 1
        (cell,) = cells
        assert cell.realisation == 0
        assert cell.sensor_overrides == ()
        assert not cell.learned_sensor
    assert len(OBJECTIVES) == len(ORACLE_RUNS)


def test_a_reference_run_follows_the_random_events_of_each_seed() -> None:
    """Where a seed draws other windows, the reference runs that seed's windows."""
    name = "S21_stochastic_windows"
    block = _Block("measured_p10", "measured_p10", (name,))
    cells = {_block_cell(block, ORACLE, name, seed, _args()) for seed in range(3)}
    assert {cell.realisation for cell in cells} == {0, 1, 2}


_CANDIDATES = (
    "pid",
    "tpi",
    "mpc_v2",
    "bangbang",
    "linear_p",
    "default",
    "no_calibration",
)

#: Short scenarios a steady-state feedback oracle loses on: a cold snap,
#: a window, sun, a valve deadband, a setpoint whipped every 8 min, and
#: three windows the room cools by between two block ends of the plan.
_BOUND_SCENARIOS = (
    "S07_outdoor_step_cold",
    "S09_window_open_short",
    "S11_solar_gain_morning",
    "S20_valve_deadband",
    "S21_stochastic_windows",
    "S36_user_override",
)


#: Training rooms whose radiator the named profiles do not have: the one
#: with the least headroom, which cannot hold 21 °C in the cold; the linear
#: valve on the highest heater gain, where a few percent give most of the
#: heat; and the lowest flow temperature.
_RADIATOR_ROOMS = tuple(
    room.name
    for room in (
        min(rooms_of(TRAIN), key=headroom),
        max(
            (room for room in rooms_of(TRAIN) if room.valve is ActuatorProfile.LINEAR),
            key=lambda room: room.plant.gain_heater,
        ),
        min(rooms_of(TRAIN), key=lambda room: room.plant.T_water),
    )
)


def test_the_radiator_rooms_are_the_hard_ones() -> None:
    low, steep, cool = (
        next(room for room in FITTED_ROOMS if room.name == name)
        for name in _RADIATOR_ROOMS
    )
    assert headroom(low) < 1.0
    assert steep.plant.gain_heater > 10.0
    assert cool.plant.T_water < 45.0


@pytest.mark.slow
@pytest.mark.parametrize("room", ["measured_p10", "measured_p90", *_RADIATOR_ROOMS])
@pytest.mark.parametrize("name", _BOUND_SCENARIOS)
def test_no_candidate_beats_the_reference(name: str, room: str) -> None:
    """No candidate comes out ahead of the reference in a comfort component."""
    scenario = ALL_SCENARIOS[name]
    plant = plant_named(room)
    reference = run_reference(scenario, plant_params=plant)
    for controller in _CANDIDATES:
        metrics = run_scenario(
            ADAPTER_FACTORIES[controller](), scenario, plant_params=plant
        ).metrics
        assert beaten_components(metrics, reference) == [], controller


@pytest.mark.slow
@pytest.mark.parametrize("room", ["measured_p10", "measured_p50"])
def test_the_reference_heats_ahead_of_the_scored_phase(
    room: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clairvoyant, the reference warms the room before its scored phase opens.

    Before the scored phase its runs weigh comfort only to break ties, so
    they heat ahead of S25's step to the demand-response pre-heat; runs
    that weighed that time as much as the scored phase would hold back.
    """
    scenario = ALL_SCENARIOS["S25_demand_response"]
    plant = PLANT_PROFILES[room]
    reference = run_reference(scenario, plant_params=plant)
    monkeypatch.setattr(oracle_module, "W_BEFORE_SCORED", 1.0)
    held_back = run_reference(scenario, plant_params=plant)
    assert reference.discomfort_K_h < 0.8 * held_back.discomfort_K_h


@pytest.mark.slow
def test_the_reference_plans_a_room_the_sun_heats_past_the_flow() -> None:
    """Under a sun held for its whole horizon the radiator outruns the flow.

    The run without foresight plans with the sun of the moment held for
    days; in a room with a radiator coupled this strongly that leaves the
    planned radiator hotter than the flow, where it can take no heat.
    """
    (room,) = (room for room in FITTED_ROOMS if room.name == "ideal_73_bathroom787")
    plant = room.plant
    run_scenario(
        IdealOracleAdapter(plant_params=plant),
        ALL_SCENARIOS["S11_solar_gain_morning"],
        plant_params=plant,
    )


def test_the_settling_window_closes_on_the_runs_sample_grid() -> None:
    """The plan's settling window ends at the first sample the metric sees move."""
    scenario = ALL_SCENARIOS["S14_nightly_setback"]

    # At 35 s the first sample after the 10 h setback is 1029 * 35 s.
    assert oracle_module._settling_end(scenario, 35.0) == 36015.0
    assert oracle_module._settling_end(scenario, 30.0) == 36000.0


def test_the_plan_scores_nothing_after_the_run_ends() -> None:
    """A setpoint that moves only after the last sample changes no scored state."""
    scenario = ALL_SCENARIOS["S01_setpoint_step_small"]
    end_s = scenario.duration_minutes * 60.0
    first = scenario.setpoint_schedule
    moved = replace(
        scenario, setpoint_schedule=lambda t: first(t) if t <= end_s else first(t) + 3.0
    )
    plant = PROFILE_MEASURED_P50
    outlooks = []
    for run_scenario_config in (scenario, moved):
        oracle = IdealOracleAdapter(plant_params=plant, objective="discomfort")
        run, _valve = start_holding(run_scenario_config, plant)
        oracle.observe_run(run, run_scenario_config, 30.0)
        origin = round((end_s - 3600.0) / 30.0)
        timeline = oracle._timeline_through(origin + oracle._horizon + 1)
        assert not timeline.scored[timeline.t_s > end_s].any()
        assert timeline.scored[timeline.t_s == end_s].all()
        outlooks.append(
            oracle._clairvoyant_outlook(np.array([40.0, 21.0, 14.0]), origin, timeline)
        )
    plain, changed = outlooks
    np.testing.assert_array_equal(plain.scored, changed.scored)
    np.testing.assert_array_equal(plain.step_scored, changed.step_scored)
    assert not (plain.setpoint == changed.setpoint).all()


@pytest.mark.parametrize(
    ("quantize", "command", "flow"), [(0.0, 22.0, 0.22), (10.0, 30.0, 0.3)]
)
def test_the_least_opening_is_one_the_valve_takes(
    quantize: float, command: float, flow: float
) -> None:
    """A quantised valve opens at the first position at or above its deadband."""
    actuator = Actuator(
        ActuatorParams(deadband_percent=22.0, quantize_percent=quantize)
    )

    least = least_opening(actuator)

    assert least == pytest.approx((command, flow))
    assert actuator.flow_for(least[0]) == pytest.approx(flow)


def test_the_least_opening_steps_past_a_product_rounded_below_the_deadband() -> None:
    """Three steps of 0.3 % give 0.8999… %, below a 0.9 % deadband; the next step opens."""
    actuator = Actuator(ActuatorParams(deadband_percent=0.9, quantize_percent=0.3))

    command, flow = least_opening(actuator)

    assert flow > 0.0
    assert actuator.flow_for(command) == flow


def test_the_reference_closes_a_valve_whose_radiator_is_above_the_flow() -> None:
    """A radiator hotter than the flow takes no heat; an open valve would cool it."""
    scenario = ALL_SCENARIOS["S01_setpoint_step_small"]
    plant = PROFILE_MEASURED_P50
    oracle = IdealOracleAdapter(plant_params=plant)
    run, _valve = start_holding(scenario, plant)
    oracle.observe_run(run, scenario, 30.0)
    state = run.plant.state
    run.plant.state = replace(state, T_rad=plant.T_water + 5.0)

    out = oracle.step(
        BenchmarkContext(
            t=0.0,
            dt=30.0,
            target_temperature=scenario.setpoint_schedule(0.0),
            room_temperature=state.T_room,
            raw_room_temperature=state.T_room,
            trv_temperature=None,
            outdoor_temperature=scenario.outdoor_schedule(0.0),
        )
    )

    assert out.valve_percent == 0.0


def test_the_settling_run_weighs_the_states_after_the_run_as_the_unscored_ones() -> (
    None
):
    """Past the last sample a state breaks ties, as before the scored phase, and no less."""
    scenario = ALL_SCENARIOS["S01_setpoint_step_small"]
    plant = PROFILE_MEASURED_P50
    oracle = IdealOracleAdapter(plant_params=plant, objective="settling")
    run, _valve = start_holding(scenario, plant)
    oracle.observe_run(run, scenario, 30.0)
    end_s = scenario.duration_minutes * 60.0
    t = np.array([0.0, end_s + 3600.0])

    weights = oracle._band_weights(t, np.ones(2), np.array([False, False]))

    np.testing.assert_allclose(weights, oracle_module.W_BEFORE_SCORED)
