"""Multi-TRV plant and runner tests."""

from __future__ import annotations

from dataclasses import replace
import math

import pytest

from tests.benchmark import multi_trv_runner
from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.multi_trv_plant import (
    PROFILE_MULTI_ASYMMETRIC,
    PROFILE_MULTI_HETEROGENEOUS,
    PROFILE_MULTI_SYMMETRIC,
    MultiTrvPlant,
    MultiTrvPlantParams,
    MultiTrvPlantState,
)
from tests.benchmark.multi_trv_runner import (
    _equivalent_single_plant,
    make_multi_trv_adapter,
    run_multi_trv_scenario,
)
from tests.benchmark.plant import PROFILE_MEASURED_P50, PlantState, TwoStatePlant
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL


def _initial(n: int = 3, T0: float = 20.0) -> MultiTrvPlantState:
    return MultiTrvPlantState(T_room=T0, T_rads=[T0] * n)


def test_plant_init_validates_state_length():
    """Plant init validates state length."""
    with pytest.raises(ValueError, match="T_rads"):
        MultiTrvPlant(
            params=PROFILE_MULTI_SYMMETRIC,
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
    plant = MultiTrvPlant(PROFILE_MULTI_SYMMETRIC, _initial())
    with pytest.raises(ValueError, match="u_per_trv"):
        plant.step(dt_s=30.0, u_per_trv=[0.5, 0.5], T_outdoor=5.0)


def test_step_zero_dt_is_noop():
    """Step zero dt is noop."""
    plant = MultiTrvPlant(PROFILE_MULTI_SYMMETRIC, _initial())
    before = list(plant.state.T_rads)
    plant.step(dt_s=0.0, u_per_trv=[1.0, 1.0, 1.0], T_outdoor=5.0)
    assert plant.state.T_rads == before


def test_full_valve_warms_room_and_radiators():
    """Full valve warms room and radiators."""
    plant = MultiTrvPlant(PROFILE_MULTI_SYMMETRIC, _initial(T0=20.0))
    for _ in range(120):  # 1 hour at 30 s ticks
        plant.step(dt_s=30.0, u_per_trv=[1.0, 1.0, 1.0], T_outdoor=5.0)
    assert plant.state.T_room > 20.0
    for T_rad in plant.state.T_rads:
        assert T_rad > 20.0


def test_closed_valves_drift_toward_outdoor():
    """Closed valves drift toward outdoor."""
    plant = MultiTrvPlant(PROFILE_MULTI_SYMMETRIC, _initial(T0=22.0))
    for _ in range(1200):  # 10 h
        plant.step(dt_s=30.0, u_per_trv=[0.0, 0.0, 0.0], T_outdoor=0.0)
    assert plant.state.T_room < 22.0


def test_heterogeneous_profile_zeroes_deadband_trv():
    """Heterogeneous profile zeroes deadband trv."""
    plant = MultiTrvPlant(PROFILE_MULTI_HETEROGENEOUS, _initial(T0=20.0))
    # Middle TRV has a 22 % deadband. A 10 % command goes through 2.0 % on
    # the others but is zeroed on TRV[1].
    # Run long enough that the asymmetry shows up in the radiator
    # temperatures.
    for _ in range(60):
        plant.step(dt_s=30.0, u_per_trv=[0.10, 0.10, 0.10], T_outdoor=10.0)
    assert plant.state.T_rads[0] > plant.state.T_rads[1]
    assert plant.state.T_rads[2] > plant.state.T_rads[1]


def test_valve_clamping_below_zero_and_above_one():
    """Valve clamping below zero and above one."""
    plant = MultiTrvPlant(PROFILE_MULTI_SYMMETRIC, _initial())
    # Out-of-range u values are clamped to [0, 1] internally.
    plant.step(dt_s=30.0, u_per_trv=[-0.5, 2.0, 0.5], T_outdoor=5.0)
    # No exception, state is sane.
    assert all(math.isfinite(T) for T in plant.state.T_rads)


def test_equivalent_single_plant_sums_gains_and_coupling():
    """Equivalent single plant sums gains and coupling."""
    eq = _equivalent_single_plant(PROFILE_MULTI_ASYMMETRIC)
    assert eq.tau_room_min == PROFILE_MULTI_ASYMMETRIC.tau_room_min
    assert eq.tau_rad_min == PROFILE_MULTI_ASYMMETRIC.tau_rad_min
    assert math.isclose(eq.gain_heater, sum(PROFILE_MULTI_ASYMMETRIC.gain_heaters))
    assert math.isclose(
        eq.coupling_rad_room, sum(PROFILE_MULTI_ASYMMETRIC.coupling_rad_room)
    )


def test_make_multi_trv_adapter_threads_plant_for_oracle():
    """Make multi trv adapter threads plant for oracle."""
    adapter = make_multi_trv_adapter("ideal_oracle", PROFILE_MULTI_SYMMETRIC)
    # The oracle now sees the aggregated equivalent plant — sum of gains, etc.
    assert isinstance(adapter, IdealOracleAdapter)
    assert math.isclose(
        adapter._plant.gain_heater, sum(PROFILE_MULTI_SYMMETRIC.gain_heaters)
    )


def test_make_multi_trv_adapter_for_non_plant_aware():
    """Make multi trv adapter for non plant aware."""
    adapter = make_multi_trv_adapter("pid", PROFILE_MULTI_SYMMETRIC)
    assert isinstance(adapter, PidAdapter)


def test_make_multi_trv_adapter_runs_mpc_v2_as_it_ships_for_a_group():
    """A group's MPC v2 gets no applied valve and re-identifies nothing."""
    adapter = make_multi_trv_adapter("mpc_v2", PROFILE_MULTI_SYMMETRIC)
    assert isinstance(adapter, MpcV2ProductionAdapter)
    assert adapter._direct_valve is False
    assert adapter._valve_position_reported is False
    assert adapter._reid is False


def test_run_multi_trv_scenario_completes_and_marks_label():
    """Run multi trv scenario completes and marks label."""
    adapter = make_multi_trv_adapter("pid", PROFILE_MULTI_SYMMETRIC)
    result = run_multi_trv_scenario(
        adapter,
        S01_SETPOINT_STEP_SMALL,
        PROFILE_MULTI_SYMMETRIC,
        _initial(),
        step_s=30.0,
        stabilisation_min=0.0,  # skip pre-warm for test speed
    )
    assert result.scenario.endswith("[multi-TRV]")
    assert result.controller == "pid"
    m = result.metrics
    assert m.max_overshoot_K >= 0.0
    assert m.rmse_tracking_K >= 0.0


def test_run_multi_trv_scenario_with_stabilisation():
    """Run multi trv scenario with stabilisation."""
    adapter = make_multi_trv_adapter("ideal_oracle", PROFILE_MULTI_SYMMETRIC)
    # Exercise the stabilisation path.
    result = run_multi_trv_scenario(
        adapter,
        S01_SETPOINT_STEP_SMALL,
        PROFILE_MULTI_SYMMETRIC,
        _initial(),
        step_s=60.0,
        stabilisation_min=5.0,
    )
    assert result.controller == "ideal_oracle"
    assert math.isfinite(result.metrics.rmse_tracking_K)


def test_heterogeneous_multi_trv_run_keeps_room_bounded():
    """Heterogeneous multi trv run keeps room bounded."""
    adapter = make_multi_trv_adapter("pid", PROFILE_MULTI_HETEROGENEOUS)
    result = run_multi_trv_scenario(
        adapter,
        S01_SETPOINT_STEP_SMALL,
        PROFILE_MULTI_HETEROGENEOUS,
        _initial(),
        step_s=60.0,
        stabilisation_min=0.0,
    )
    # Even with a deadbanded TRV the run completes and produces finite metrics.
    assert math.isfinite(result.metrics.rmse_tracking_K)


def test_deadband_length_mismatch_raises():
    """A deadband list that is neither empty nor n_trvs long is rejected."""
    params = replace(PROFILE_MULTI_SYMMETRIC, deadband_pcts_per_trv=[10.0])
    with pytest.raises(ValueError):
        MultiTrvPlant(
            params, MultiTrvPlantState(T_room=20.0, T_rads=[20.0, 20.0, 20.0])
        )


def test_run_multi_trv_scenario_rejects_non_positive_step_s():
    """run_multi_trv_scenario rejects non positive step_s."""
    with pytest.raises(ValueError):
        run_multi_trv_scenario(
            PidAdapter(),
            S01_SETPOINT_STEP_SMALL,
            PROFILE_MULTI_SYMMETRIC,
            MultiTrvPlantState(T_room=20.0, T_rads=[20.0, 20.0, 20.0]),
            step_s=0.0,
        )


def test_run_multi_trv_scenario_honors_scenario_stabilisation_override(monkeypatch):
    """A per-scenario stabilisation override beats the caller default."""
    seen: dict[str, float] = {}

    def _spy(plant, scenario, stabilisation_min, step_s):
        seen["min"] = stabilisation_min

    monkeypatch.setattr(multi_trv_runner, "_stabilise_multi_trv", _spy)
    scenario = replace(
        S01_SETPOINT_STEP_SMALL, stabilisation_min=7.0, duration_minutes=1
    )
    run_multi_trv_scenario(
        PidAdapter(),
        scenario,
        PROFILE_MULTI_SYMMETRIC,
        MultiTrvPlantState(T_room=20.0, T_rads=[20.0, 20.0, 20.0]),
        stabilisation_min=60.0,
    )
    assert seen["min"] == 7.0


def test_heat_to_room_sums_every_radiator():
    """Each radiator contributes its own coupling × excess temperature."""
    params = replace(PROFILE_MULTI_SYMMETRIC, coupling_rad_room=[0.5, 1.0, 1.5])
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


def test_the_multi_trv_rooms_are_the_median_measured_room() -> None:
    """Every multi-TRV profile keeps the median room's room and wall."""
    room = PROFILE_MEASURED_P50
    for params in (
        PROFILE_MULTI_SYMMETRIC,
        PROFILE_MULTI_ASYMMETRIC,
        PROFILE_MULTI_HETEROGENEOUS,
    ):
        assert (params.tau_room_min, params.tau_wall_min, params.r_room_wall) == (
            room.tau_room_min,
            room.tau_wall_min,
            room.r_room_wall,
        )
    assert PROFILE_MULTI_SYMMETRIC.coupling_rad_room == [room.coupling_rad_room] * 3


def test_multi_trv_params_reject_a_wall_without_coupling() -> None:
    """A wall layer needs a positive room-wall coupling."""
    with pytest.raises(ValueError):
        MultiTrvPlantParams(tau_wall_min=900.0, r_room_wall=0.0)
    with pytest.raises(ValueError):
        MultiTrvPlantParams(tau_wall_min=-1.0)
