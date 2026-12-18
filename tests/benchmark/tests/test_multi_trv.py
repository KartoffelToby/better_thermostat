"""Multi-TRV plant, runner and reference tests."""

from __future__ import annotations

from dataclasses import replace
import math

import numpy as np
import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import MpcV2Input
from tests.benchmark import runner
from tests.benchmark.actuator import Actuator, ActuatorParams
from tests.benchmark.adapters import mpc_v2_production_adapter
from tests.benchmark.adapters.base import BenchmarkContext, BenchmarkOutput
from tests.benchmark.adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from tests.benchmark.adapters.oracle import IdealOracleAdapter
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.multi_trv_plant import (
    TRV_LAYOUTS,
    MultiTrvPlant,
    MultiTrvPlantParams,
    MultiTrvPlantState,
    TrvGroup,
    group_holding_state,
    trv_group,
)
from tests.benchmark.multi_trv_runner import (
    TrvGroupRun,
    group_in,
    make_multi_trv_adapter,
    run_group_reference,
    run_multi_trv_scenario,
    start_group_holding,
)
from tests.benchmark.plant import PROFILE_MEASURED_P50, PlantState, TwoStatePlant
from tests.benchmark.rooms import valve_of
from tests.benchmark.runner import (
    ADAPTER_FACTORIES,
    ORACLE_RUNS,
    plant_named,
    run_reference,
    start_holding,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, S01_SETPOINT_STEP_SMALL
from tests.benchmark.scoring import beaten_components

_S01_SHORT = replace(S01_SETPOINT_STEP_SMALL, duration_minutes=180)

_SYMMETRIC = MultiTrvPlantParams(
    n_trvs=3,
    tau_room_min=480.0,
    tau_rad_min=15.0,
    gain_heaters=[2.0, 2.0, 2.0],
    coupling_rad_room=[0.4, 0.4, 0.4],
    T_water=65.0,
)

#: A training room whose linear valve sits on a steep radiator, so a few
#: percent give most of the heat and the deadband TRV's 22 % is far from
#: nothing.
_STEEP_ROOM = "ideal_62_hall705"


def _initial(n: int = 3, T0: float = 20.0) -> MultiTrvPlantState:
    return MultiTrvPlantState(T_room=T0, T_rads=[T0] * n)


def test_plant_init_validates_state_length():
    """Plant init validates state length."""
    with pytest.raises(ValueError, match="T_rads"):
        MultiTrvPlant(
            params=_SYMMETRIC,
            initial=MultiTrvPlantState(T_room=20.0, T_rads=[20.0, 20.0]),
        )


def test_plant_init_validates_gains_length():
    """Plant init validates gains length."""
    bad = MultiTrvPlantParams(n_trvs=3, gain_heaters=[2.0, 2.0])
    with pytest.raises(ValueError, match="gain_heaters"):
        MultiTrvPlant(params=bad, initial=_initial())


def test_plant_init_validates_coupling_length():
    """Plant init validates coupling length."""
    bad = MultiTrvPlantParams(n_trvs=3, coupling_rad_room=[1.0])
    with pytest.raises(ValueError, match="coupling_rad_room"):
        MultiTrvPlant(params=bad, initial=_initial())


def test_step_rejects_wrong_u_length():
    """Step rejects wrong u length."""
    plant = MultiTrvPlant(_SYMMETRIC, _initial())
    with pytest.raises(ValueError, match="u_per_trv"):
        plant.step(dt_s=30.0, u_per_trv=[0.5, 0.5], T_outdoor=5.0)


def test_step_zero_dt_is_noop():
    """Step zero dt is noop."""
    plant = MultiTrvPlant(_SYMMETRIC, _initial())
    before = list(plant.state.T_rads)
    plant.step(dt_s=0.0, u_per_trv=[1.0, 1.0, 1.0], T_outdoor=5.0)
    assert plant.state.T_rads == before


def test_full_valve_warms_room_and_radiators():
    """Full valve warms room and radiators."""
    plant = MultiTrvPlant(_SYMMETRIC, _initial(T0=20.0))
    for _ in range(120):  # 1 hour at 30 s ticks
        plant.step(dt_s=30.0, u_per_trv=[1.0, 1.0, 1.0], T_outdoor=5.0)
    assert plant.state.T_room > 20.0
    for T_rad in plant.state.T_rads:
        assert T_rad > 20.0


def test_closed_valves_drift_toward_outdoor():
    """Closed valves drift toward outdoor."""
    plant = MultiTrvPlant(_SYMMETRIC, _initial(T0=22.0))
    for _ in range(1200):  # 10 h
        plant.step(dt_s=30.0, u_per_trv=[0.0, 0.0, 0.0], T_outdoor=0.0)
    assert plant.state.T_room < 22.0


def test_valve_clamping_below_zero_and_above_one():
    """Valve clamping below zero and above one."""
    plant = MultiTrvPlant(_SYMMETRIC, _initial())
    # Out-of-range u values are clamped to [0, 1] internally.
    plant.step(dt_s=30.0, u_per_trv=[-0.5, 2.0, 0.5], T_outdoor=5.0)
    # No exception, state is sane.
    assert all(math.isfinite(T) for T in plant.state.T_rads)


def test_heat_to_room_sums_every_radiator():
    """Each radiator contributes its own coupling × excess temperature."""
    params = replace(_SYMMETRIC, coupling_rad_room=[0.5, 1.0, 1.5])
    plant = MultiTrvPlant(
        params, MultiTrvPlantState(T_room=20.0, T_rads=[30.0, 40.0, 20.0])
    )
    expected = (0.5 * 10.0 + 1.0 * 20.0) / params.tau_room_min
    assert plant.heat_to_room_K_per_min == pytest.approx(expected)


def test_one_radiator_with_a_wall_matches_the_single_trv_plant() -> None:
    """A wall layer gives the multi-TRV plant the single plant's RC3 dynamics."""
    room = PROFILE_MEASURED_P50
    multi = MultiTrvPlant(
        MultiTrvPlantParams(
            n_trvs=1,
            tau_room_min=room.tau_room_min,
            tau_rad_min=room.tau_rad_min,
            gain_heaters=[room.gain_heater],
            coupling_rad_room=[room.coupling_rad_room],
            T_water=room.T_water,
            tau_wall_min=room.tau_wall_min,
            r_room_wall=room.r_room_wall,
        ),
        MultiTrvPlantState(T_room=19.0, T_rads=[25.0], T_wall=15.0),
    )
    single = TwoStatePlant(room, PlantState(T_room=19.0, T_rad=25.0, T_wall=15.0))
    for i in range(400):
        u = (i % 7) / 7.0
        multi.step(30.0, [u], 2.0)
        single.step(30.0, u, 2.0)
    assert multi.state.T_room == pytest.approx(single.state.T_room, abs=1e-9)
    assert multi.state.T_rads[0] == pytest.approx(single.state.T_rad, abs=1e-9)
    assert multi.state.T_wall == pytest.approx(single.state.T_wall, abs=1e-9)


def test_multi_trv_params_reject_a_wall_without_coupling() -> None:
    """A wall layer needs a positive room-wall coupling."""
    with pytest.raises(ValueError):
        MultiTrvPlantParams(tau_wall_min=900.0, r_room_wall=0.0)
    with pytest.raises(ValueError):
        MultiTrvPlantParams(tau_wall_min=-1.0)


# --- Groups in the fitted rooms ---


@pytest.mark.parametrize("layout", list(TRV_LAYOUTS))
def test_a_group_splits_the_rooms_radiator(layout: str) -> None:
    """A group keeps the room, its wall and its flow, and the radiator's coupling in total."""
    room = plant_named(_STEEP_ROOM)
    group = group_in(room, layout)
    p = group.plant
    assert (p.tau_room_min, p.tau_wall_min, p.r_room_wall) == (
        room.tau_room_min,
        room.tau_wall_min,
        room.r_room_wall,
    )
    assert (p.tau_rad_min, p.T_water) == (room.tau_rad_min, room.T_water)
    assert sum(p.coupling_rad_room) == pytest.approx(room.coupling_rad_room)
    valve = valve_of(room)
    assert valve is not None
    assert all(replace(v, deadband_percent=0.0) == valve for v in group.valves)


def test_the_heterogeneous_group_has_one_trv_with_a_wide_deadband() -> None:
    """The middle TRV ignores a 10 % command that the others follow."""
    group = group_in(PROFILE_MEASURED_P50, "heterogeneous")
    assert [v.deadband_percent for v in group.valves] == [0.0, 22.0, 0.0]
    run = TrvGroupRun(
        MultiTrvPlant(group.plant, _initial(T0=20.0)),
        [Actuator(v) for v in group.valves],
    )
    for _ in range(60):
        run.apply(30.0, 10.0, 10.0, 0.0, None, True)
    rads = run.plant.state.T_rads
    assert rads[0] > rads[1] < rads[2]


def test_a_group_needs_one_valve_per_radiator() -> None:
    with pytest.raises(ValueError, match="valves"):
        TrvGroup(_SYMMETRIC, (ActuatorParams(),))


@pytest.mark.parametrize("outdoor", [-5.0, 5.0, 12.0])
@pytest.mark.parametrize("layout", list(TRV_LAYOUTS))
def test_the_holding_state_keeps_the_room_still(layout: str, outdoor: float):
    """Every TRV at its holding command keeps room, wall and radiators put."""
    group = group_in(plant_named(_STEEP_ROOM), layout)
    state, commands = group_holding_state(group, 21.0, outdoor)
    assert state.T_room == 21.0
    run = TrvGroupRun(
        MultiTrvPlant(group.plant, replace(state, T_rads=list(state.T_rads))),
        [Actuator(v) for v in group.valves],
    )
    for _ in range(240):
        run.apply(30.0, 0.0, outdoor, 0.0, None, True, valve_percent_per_trv=commands)
    assert run.plant.state.T_room == pytest.approx(21.0, abs=1e-9)
    assert run.plant.state.T_rads == pytest.approx(state.T_rads, abs=1e-9)


def test_a_deadband_trv_stays_shut_where_opening_it_overheats_the_room() -> None:
    """Where the deadband TRV's first opening gives too much, the others hold the room."""
    group = group_in(plant_named(_STEEP_ROOM), "heterogeneous")
    state, commands = group_holding_state(group, 21.0, -5.0)
    assert commands[1] == 0.0
    assert commands[0] == commands[2] > 22.0
    assert state.T_room == 21.0


def test_a_room_no_command_holds_starts_where_the_open_valves_leave_it() -> None:
    group = group_in(plant_named(_STEEP_ROOM), "symmetric")
    state, commands = group_holding_state(group, 21.0, -5.0, flow_temperature=22.0)
    assert commands == (100.0, 100.0, 100.0)
    assert state.T_room < 21.0


def test_make_multi_trv_adapter_builds_the_reference_for_the_group():
    group = group_in(PROFILE_MEASURED_P50, "asymmetric")
    for objective, label in ORACLE_RUNS.items():
        adapter = make_multi_trv_adapter(label, group)
        assert isinstance(adapter, IdealOracleAdapter)
        assert adapter.objective == objective
        assert adapter._params == group.plant


def test_make_multi_trv_adapter_for_non_plant_aware():
    """Make multi trv adapter for non plant aware."""
    adapter = make_multi_trv_adapter("pid", group_in(PROFILE_MEASURED_P50, "symmetric"))
    assert isinstance(adapter, PidAdapter)


@pytest.mark.parametrize(
    "name", ["mpc_v2", "mpc_v2+flow_temperature", "mpc_v2+large_room", "mpc_v2+reid"]
)
def test_make_multi_trv_adapter_runs_mpc_v2_as_it_ships_for_a_group(name):
    """A group's MPC v2 gets no applied valve and re-identifies nothing."""
    adapter = make_multi_trv_adapter(name, group_in(PROFILE_MEASURED_P50, "symmetric"))
    assert isinstance(adapter, MpcV2ProductionAdapter)
    assert adapter.name == name
    assert adapter._direct_valve is False
    assert adapter._valve_position_reported is False
    assert adapter._reid is False


def test_a_group_run_hands_mpc_v2_no_applied_valve(monkeypatch):
    """Through a whole group run MPC v2 sees no valve as applied, as in production."""
    seen: list[MpcV2Input] = []
    compute = mpc_v2_production_adapter.compute_mpc_v2

    def _recording(inp, params, *, state, now):
        seen.append(inp)
        return compute(inp, params, state=state, now=now)

    monkeypatch.setattr(mpc_v2_production_adapter, "compute_mpc_v2", _recording)
    group = group_in(PROFILE_MEASURED_P50, "heterogeneous")
    result = run_multi_trv_scenario(
        make_multi_trv_adapter("mpc_v2", group), _S01_SHORT, group, step_s=60.0
    )

    assert seen
    assert {inp.applied_valve_percent for inp in seen} == {None}
    assert result.metrics.total_valve_travel_percent > 0.0


def test_run_multi_trv_scenario_completes():
    group = group_in(PROFILE_MEASURED_P50, "heterogeneous")
    result = run_multi_trv_scenario(
        make_multi_trv_adapter("pid", group), _S01_SHORT, group, step_s=60.0
    )
    assert result.scenario == _S01_SHORT.name
    assert result.controller == "pid"
    assert math.isfinite(result.metrics.rmse_tracking_K)
    assert result.metrics.max_overshoot_K >= 0.0


def test_run_multi_trv_scenario_rejects_non_positive_step_s():
    """run_multi_trv_scenario rejects non positive step_s."""
    with pytest.raises(ValueError):
        run_multi_trv_scenario(
            PidAdapter(),
            S01_SETPOINT_STEP_SMALL,
            group_in(PROFILE_MEASURED_P50, "symmetric"),
            step_s=0.0,
        )


def test_a_plant_takes_one_command_per_trv() -> None:
    scenario = ALL_SCENARIOS["S07_outdoor_step_cold"]
    group_run, _command = start_group_holding(
        scenario, group_in(PROFILE_MEASURED_P50, "symmetric")
    )
    with pytest.raises(ValueError, match="commands"):
        group_run.apply(30.0, 0.0, 5.0, 0.0, None, True, valve_percent_per_trv=[1.0])
    single_run, _valve = start_holding(scenario, PROFILE_MEASURED_P50)
    with pytest.raises(ValueError, match="one valve command"):
        single_run.apply(30.0, 0.0, 5.0, 0.0, None, True, valve_percent_per_trv=[1.0])


# --- The reference on a group ---


def test_the_plan_steps_a_group_as_the_simulator_does() -> None:
    """One step of the planning model matches one step of the multi-TRV plant."""
    group = group_in(plant_named(_STEEP_ROOM), "asymmetric")
    scenario = ALL_SCENARIOS["S11_solar_gain_morning"]
    oracle = IdealOracleAdapter(plant_params=group.plant)
    run, _command = start_group_holding(scenario, group)
    oracle.observe_run(run, scenario, 30.0)
    rads = [41.0, 35.0, 28.0]
    simulated = MultiTrvPlant(
        group.plant, MultiTrvPlantState(T_room=20.3, T_rads=rads, T_wall=12.5)
    )
    x = np.array([*rads, 20.3, 12.5])
    u, outdoor, gain, flow_temperature = [0.37, 0.05, 0.9], -3.0, 0.02, 58.0
    heat = np.array(group.plant.gain_heaters) * u * (flow_temperature - x[:3])
    predicted = oracle._a @ x + oracle._b @ heat + oracle._disturbance(outdoor, gain)

    state = simulated.step(
        30.0, u, outdoor, Q_K_per_min=gain, flow_temperature=flow_temperature
    )

    assert state.T_wall is not None
    expected = [*state.T_rads, state.T_room, state.T_wall]
    np.testing.assert_allclose(predicted, expected, atol=1e-12)


def test_the_group_plan_sees_the_room_at_every_step_it_constrains() -> None:
    """The inner steps follow the plant step by step, each radiator on its own heat."""
    scenario = ALL_SCENARIOS["S21_stochastic_windows"]
    group = group_in(plant_named(_STEEP_ROOM), "asymmetric")
    oracle = IdealOracleAdapter(plant_params=group.plant, objective="overshoot")
    run, _command = start_group_holding(scenario, group)
    oracle.observe_run(run, scenario, 30.0)
    origin = 560
    timeline = oracle._timeline_through(origin + oracle._horizon + 1)
    x0 = np.array([45.0, 38.0, 30.0, 20.8, 14.0])
    outlook = oracle._clairvoyant_outlook(x0, origin, timeline)
    heat = np.random.default_rng(3).uniform(0.0, 2.0, (len(oracle._block_len), 3))
    predicted = outlook.step_free + np.einsum(
        "ihk,h->ik", outlook.step_gain, heat.ravel()
    )

    free = timeline.free_response
    x = x0
    states = []
    for j in range(len(oracle._heat_block)):
        i = origin + j
        w = free[i + 1] - oracle._a @ free[i]
        x = (
            oracle._a @ x
            + oracle._b @ heat[oracle._heat_block[j]] * timeline.heat_available[i]
            + w
        )
        states.append(x)
    expected = np.array(states)[oracle._step_ends - 1]

    np.testing.assert_allclose(predicted, expected, atol=1e-9)


@pytest.mark.slow
def test_a_group_of_one_trv_has_the_single_radiators_reference() -> None:
    """On one radiator behind one TRV the group's reference is the room's own."""
    room = PROFILE_MEASURED_P50
    group = TrvGroup(
        MultiTrvPlantParams(
            n_trvs=1,
            tau_room_min=room.tau_room_min,
            tau_rad_min=room.tau_rad_min,
            gain_heaters=[room.gain_heater],
            coupling_rad_room=[room.coupling_rad_room],
            T_water=room.T_water,
            tau_wall_min=room.tau_wall_min,
            r_room_wall=room.r_room_wall,
        ),
        (ActuatorParams(),),
    )
    scenario = ALL_SCENARIOS["S09_window_open_short"]
    single = run_reference(scenario, plant_params=room)
    grouped = run_group_reference(scenario, group)
    for name in (
        "discomfort_K_h",
        "max_overshoot_K",
        "settling_error_K_h",
        "delivered_heat_K",
        "total_valve_travel_percent",
    ):
        assert getattr(grouped, name) == pytest.approx(
            getattr(single, name), rel=1e-6, abs=1e-9
        ), name


@pytest.mark.slow
def test_the_reference_opens_a_deadband_trv_only_past_its_deadband(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The middle TRV is either shut or commanded at least to its 22 %."""
    commands: list[tuple[float, ...]] = []
    step = IdealOracleAdapter.step

    def _recording(self: IdealOracleAdapter, ctx: BenchmarkContext) -> BenchmarkOutput:
        out = step(self, ctx)
        assert out.valve_percent_per_trv is not None
        commands.append(out.valve_percent_per_trv)
        return out

    monkeypatch.setattr(IdealOracleAdapter, "step", _recording)
    group = group_in(PROFILE_MEASURED_P50, "heterogeneous")
    run_multi_trv_scenario(
        make_multi_trv_adapter(ORACLE_RUNS["discomfort"], group),
        ALL_SCENARIOS["S14_nightly_setback"],
        group,
    )
    middle = [command[1] for command in commands]
    assert all(c == 0.0 or c >= 22.0 for c in middle)
    assert 0.0 in middle
    assert max(middle) >= 22.0


_CANDIDATES = ("pid", "tpi", "mpc_v2", "bangbang", "default", "no_calibration")

#: Short scenarios with a cold snap, a window, a valve deadband and windows
#: the room cools by between two block ends of the plan.
_BOUND_SCENARIOS = (
    "S07_outdoor_step_cold",
    "S09_window_open_short",
    "S20_valve_deadband",
    "S21_stochastic_windows",
)


@pytest.mark.slow
@pytest.mark.parametrize("room", ["measured_p50", _STEEP_ROOM])
@pytest.mark.parametrize("layout", list(TRV_LAYOUTS))
@pytest.mark.parametrize("name", _BOUND_SCENARIOS)
def test_no_candidate_beats_the_group_reference(
    name: str, layout: str, room: str
) -> None:
    """No candidate comes out ahead of the group's reference in a comfort component."""
    scenario = ALL_SCENARIOS[name]
    group = group_in(plant_named(room), layout)
    reference = run_group_reference(scenario, group)
    for controller in _CANDIDATES:
        assert controller in ADAPTER_FACTORIES
        metrics = run_multi_trv_scenario(
            make_multi_trv_adapter(controller, group), scenario, group
        ).metrics
        assert beaten_components(metrics, reference) == [], controller


def test_trv_group_rejects_an_unknown_layout() -> None:
    with pytest.raises(KeyError):
        trv_group(PROFILE_MEASURED_P50, ActuatorParams(), "radial")


def test_only_the_trvs_whose_deadband_overheats_the_room_stay_shut() -> None:
    """With deadbands on every TRV, the lower ones still hold the room."""
    room = plant_named(_STEEP_ROOM)
    valve = valve_of(room)
    assert valve is not None
    group = group_in(room, "heterogeneous", replace(valve, deadband_percent=5.0))
    assert [v.deadband_percent for v in group.valves] == [5.0, 22.0, 5.0]

    state, commands = group_holding_state(group, 21.0, -5.0)

    assert commands[1] == 0.0
    assert commands[0] == commands[2] > 5.0
    assert state.T_room == 21.0


def test_a_layout_cell_keeps_the_scenarios_valve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S19's sticky valve reaches every TRV of the group, the layout's deadband on top."""
    from tests.benchmark import multi_trv_runner, runner

    seen: list[TrvGroup] = []

    def _capture(
        _adapter: object, _scenario: object, group: TrvGroup, **_kwargs: object
    ) -> None:
        seen.append(group)

    monkeypatch.setattr(multi_trv_runner, "run_multi_trv_scenario", _capture)
    runner._run_cell(
        runner._Cell(
            controller="pid",
            scenario="S19_valve_stiction",
            plant="measured_p50",
            realisation=0,
            overlay=False,
            sensor_overrides=(),
            step_s=30.0,
            learned_sensor=False,
            layout="heterogeneous",
        )
    )

    (group,) = seen
    stiction = ALL_SCENARIOS["S19_valve_stiction"].actuator_params
    assert stiction is not None
    assert [v.hysteresis_percent for v in group.valves] == [5.0, 5.0, 5.0]
    assert [v.deadband_percent for v in group.valves] == [0.0, 22.0, 0.0]
    assert all(v.profile == stiction.profile for v in group.valves)


def test_a_multi_trv_block_skips_the_rows_that_run_a_group_as_another_row():
    """``mpc_v2+reid`` runs a group as ``mpc_v2`` does, so a group block leaves it out."""
    controllers = ["mpc_v2", "mpc_v2+reid", "pid"]
    room = runner._Block("room", "room", ("S01",))
    group = runner._Block("room symmetric", "room", ("S01",), layout="symmetric")

    assert runner._block_controllers(room, controllers) == controllers
    assert runner._block_controllers(group, controllers) == ["mpc_v2", "pid"]
