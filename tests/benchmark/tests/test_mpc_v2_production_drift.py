"""Drift guards binding the ``mpc_v2`` row to the production MPC v2 path.

The production-path adapter calls the functions the climate entity and the
calibration dispatch call, in the order they call them. These tests fail
when production stops calling one of them, when the adapter stops calling
the production object, or when the adapter's bucket keying, adoption or
persistence parts from what the state manager does.
"""

from __future__ import annotations

from collections.abc import Iterator
import math
import time
from types import CodeType, ModuleType, SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

from custom_components.better_thermostat import calibration
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils import controlling, hvac_action
from custom_components.better_thermostat.utils.calibration import pid, state_key
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Params,
    PlantParams,
    compute,
    export_mpc_v2_state,
    prior as prior_module,
    reid as reid_module,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
    MpcV2ReidData,
)
from custom_components.better_thermostat.utils.state_manager import StateManager
from custom_components.better_thermostat.utils.thermal_learning import HeatLossTracker
from tests.benchmark.adapters import mpc_v2_production_adapter as adapter_module
from tests.benchmark.adapters.base import BenchmarkContext
from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.adapters.mpc_v2_adapter import MpcV2Adapter
from tests.benchmark.adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from tests.benchmark.runner import ADAPTER_FACTORIES, run_scenario
from tests.benchmark.scenarios import (
    S01_SETPOINT_STEP_SMALL,
    S07_OUTDOOR_STEP_COLD,
    S14_NIGHTLY_SETBACK,
    S15_DAILY_CYCLE,
)
from tests.benchmark.scoring import PROFILES, compute_scores


def _names(code: CodeType) -> Iterator[str]:
    """Yield the global and attribute names ``code`` and its nested code load."""
    yield from code.co_names
    for const in code.co_consts:
        if isinstance(const, CodeType):
            yield from _names(const)


def _module_names(module: ModuleType) -> set[str]:
    """Return every name the functions and methods of ``module`` load."""
    names: set[str] = set()
    for value in vars(module).values():
        candidates = [value]
        if isinstance(value, type) and value.__module__ == module.__name__:
            candidates = list(vars(value).values())
        for candidate in candidates:
            code = getattr(candidate, "__code__", None)
            if isinstance(code, CodeType):
                names.update(_names(code))
    return names


# Each production function the adapter calls, its home module and the
# production function that calls it.
_CALL_SITES = [
    pytest.param(
        "resolve_mpc_v2_plant_prior",
        prior_module,
        calibration._compute_mpc_v2_balance,
        id="resolve_mpc_v2_plant_prior",
    ),
    pytest.param(
        "reid_fits_flow",
        reid_module,
        calibration._lookup_mpc_v2_reid,
        id="reid_fits_flow",
    ),
    pytest.param(
        "build_reid_sample",
        reid_module,
        calibration._record_mpc_v2_reid_sample,
        id="build_reid_sample",
    ),
    pytest.param(
        "claim_reid_fit",
        reid_module,
        calibration._maybe_start_mpc_v2_reid_fit,
        id="claim_reid_fit",
    ),
    pytest.param(
        "run_reid_fit",
        reid_module,
        calibration._maybe_start_mpc_v2_reid_fit,
        id="run_reid_fit",
    ),
    pytest.param(
        "reid_result_from_outcome",
        reid_module,
        calibration._maybe_start_mpc_v2_reid_fit,
        id="reid_result_from_outcome",
    ),
    pytest.param(
        "compute_mpc_v2",
        compute,
        calibration._compute_mpc_v2_balance,
        id="compute_mpc_v2",
    ),
    pytest.param(
        "compute_hvac_action",
        hvac_action,
        BetterThermostat._compute_hvac_action_pure,
        id="compute_hvac_action",
    ),
    pytest.param("bucket_tag_of", state_key, pid.build_bucket_key, id="bucket_tag_of"),
]


@pytest.mark.parametrize(("name", "home", "production_caller"), _CALL_SITES)
def test_adapter_calls_what_production_calls(name, home, production_caller):
    """Production and the adapter both call the same function object."""
    assert name in set(_names(production_caller.__code__))
    assert name in _module_names(adapter_module)
    assert getattr(adapter_module, name) is getattr(home, name)


def test_learners_run_in_the_order_of_a_control_cycle():
    """Heating power, then heat loss, then the controller, as in production."""
    production = list(_names(controlling.control_queue.__code__))
    assert (
        production.index("calculate_heating_power")
        < production.index("calculate_heat_loss")
        < production.index("compute_control_cycle")
    )
    heating = list(_names(BetterThermostat.calculate_heating_power.__code__))
    assert heating.index("update") < heating.index("abort_cycle")

    adapter = list(_names(MpcV2ProductionAdapter._compute.__code__))
    assert (
        adapter.index("_learn_thermal")
        < adapter.index("resolve_mpc_v2_plant_prior")
        < adapter.index("compute_mpc_v2")
        < adapter.index("build_reid_sample")
        < adapter.index("_maybe_fit")
    )
    learners = list(_names(MpcV2ProductionAdapter._learn_thermal.__code__))
    assert learners.index("abort_cycle") < learners.index("_loss_tracker")


def _ctx(t: float, target: float = 21.0, room: float = 20.0) -> BenchmarkContext:
    return BenchmarkContext(
        t=t,
        dt=30.0,
        target_temperature=target,
        room_temperature=room,
        raw_room_temperature=room,
        trv_temperature=room + 1.0,
        outdoor_temperature=5.0,
        last_valve_percent=40.0,
    )


def _run(adapter: MpcV2ProductionAdapter, targets: list[float], start: float = 0.0):
    """Step one control cycle every five minutes through ``targets``."""
    for i, target in enumerate(targets):
        adapter.step(_ctx(start + 300.0 * i, target=target))


def test_first_cycle_runs_on_the_shipped_cold_start_prior():
    """A new thermostat's first cycle runs on τ 15 / initial heat-loss rate."""
    adapter = MpcV2ProductionAdapter()

    out = adapter.step(_ctx(0.0))

    expected = 15.0 / HeatLossTracker().heat_loss_rate
    assert expected == 1500.0
    assert adapter.learning_trace()[0].tau_room_minutes == expected
    assert out.diagnostics["tau_room_min"] == expected


@pytest.mark.parametrize("target", [21.0, 21.2, 18.0, math.nan])
def test_bucket_tag_matches_the_production_key(target):
    """The adapter keys a target where ``build_bucket_key`` keys it."""
    entity = cast(
        BetterThermostat,
        SimpleNamespace(unique_id="uid", heat_target_temperature=target),
    )

    production_key = pid.build_bucket_key(entity, "climate.trv")
    adapter_key = MpcV2ProductionAdapter()._state_key(target)

    assert adapter_key.rsplit(":", 1)[1] == production_key.rsplit(":", 1)[1]


def _reid_result() -> MpcV2ReidData:
    return MpcV2ReidData(
        tau_room_minutes=700.0,
        gain_heater=3.0,
        fitted_ts=1.0,
        rmse_prior_kelvin=0.3,
        rmse_fit_kelvin=0.1,
        n_segments=3,
    )


def test_adoption_matches_the_state_manager():
    """Adopting a fit leaves the same states as the state manager's adopt."""
    adapter = MpcV2ProductionAdapter()
    twin = MpcV2ProductionAdapter()
    twin._unique_id = adapter._unique_id
    schedule = [21.0] * 6 + [18.0] * 6
    _run(adapter, schedule)
    _run(twin, schedule)
    assert len(adapter._live) == 2

    manager = StateManager(MagicMock(), "adopt")
    for key, live in twin._live.items():
        manager.set_mpc_v2_live(key, live)
    result = _reid_result()
    manager.adopt_mpc_v2_reid(f"{adapter._unique_id}:reid", result)
    adapter.adopt_reid(result)

    assert adapter._live == {}
    assert adapter._stored == manager.state.mpc_v2
    params = MpcV2Params(plant=PlantParams(tau_room_min=700.0, gain_heater=3.0))
    for key in adapter._stored:
        assert export_mpc_v2_state(
            adapter._live_state(key, params)
        ) == export_mpc_v2_state(manager.get_mpc_v2_live(key, params))


def test_a_setback_switches_bucket_and_the_comfort_bucket_resumes():
    """21 → 18 → 21 runs two states, and the 21 °C one carries on."""
    adapter = MpcV2ProductionAdapter()
    _run(adapter, [21.0] * 6)
    comfort_key = adapter._state_key(21.0)
    comfort = adapter._live[comfort_key]
    stamp = comfort.last_compute_ts

    _run(adapter, [18.0] * 6, start=1800.0)
    assert adapter._live[comfort_key].last_compute_ts == stamp
    _run(adapter, [21.0], start=3600.0)

    assert len(adapter._live) == 2
    assert adapter._live[comfort_key] is comfort
    assert comfort.last_compute_ts == 3600.0
    assert {p.bucket_tag for p in adapter.learning_trace()} == {"t21.0", "t18.0"}


def test_a_restart_keeps_what_production_persists():
    """Export and reset keep the fit, rates and states, not the buffer."""
    adapter = MpcV2ProductionAdapter()
    _run(adapter, [21.0] * 6 + [18.0] * 6)
    adapter.adopt_reid(_reid_result())
    adapter._loss_tracker.heat_loss_rate = 0.02
    adapter._reid_runtime.last_fit_attempt_ts = 123.0
    assert adapter._reid_runtime.buffer.samples
    stored_keys = set(adapter.export_state()["mpc_v2"])

    adapter.reset(prior=adapter.export_state())

    assert adapter._reid_result == _reid_result()
    assert adapter._loss_tracker.heat_loss_rate == 0.02
    assert set(adapter._stored) == stored_keys
    assert adapter._live == {}
    assert adapter._reid_runtime.buffer.samples == []
    assert adapter._reid_runtime.last_fit_attempt_ts == 0.0


def test_a_restart_clamps_the_rates_as_the_state_manager_does():
    """A stored rate outside the learners' band comes back clamped."""
    adapter = MpcV2ProductionAdapter()
    adapter.reset(prior={"thermal": {"heat_loss_rate": 0.5, "heating_power": math.nan}})

    manager = StateManager(MagicMock(), "clamp")
    manager.state.thermal.heat_loss_rate = 0.5
    assert adapter._loss_tracker.heat_loss_rate == (
        manager.clamped_thermal().heat_loss_rate
    )
    assert adapter._heating_tracker.heating_power == (
        type(adapter._heating_tracker)().heating_power
    )


# The balanced overall score of the ``mpc_v2`` row before it switched to the
# production path, per scenario.
_PRIOR480_OVERALL = {
    S01_SETPOINT_STEP_SMALL.name: 0.900,
    S07_OUTDOOR_STEP_COLD.name: 0.938,
    S14_NIGHTLY_SETBACK.name: 0.922,
}


@pytest.mark.parametrize(
    "scenario",
    [S01_SETPOINT_STEP_SMALL, S07_OUTDOOR_STEP_COLD, S14_NIGHTLY_SETBACK],
    ids=lambda s: s.name,
)
def test_prior480_row_is_the_former_default_row(scenario):
    """``mpc_v2+prior480`` runs exactly what ``mpc_v2`` ran before the switch."""
    row = run_scenario(ADAPTER_FACTORIES["mpc_v2+prior480"](), scenario)
    former = run_scenario(MpcV2Adapter(), scenario)
    oracle = run_scenario(IdealOracleAdapter(plant_params=scenario.plant), scenario)

    assert row.metrics == former.metrics
    score = compute_scores(row.metrics, oracle.metrics, PROFILES["balanced"])
    assert score.overall == pytest.approx(_PRIOR480_OVERALL[scenario.name], abs=5e-4)


def test_a_day_runs_a_fit_and_adopts_it_in_time():
    """A day with a setback cycle fits, adopts and stays cheap to run."""
    adapter = MpcV2ProductionAdapter()

    started = time.perf_counter()
    run_scenario(adapter, S15_DAILY_CYCLE)
    elapsed = time.perf_counter() - started

    trace = adapter.learning_trace()
    statuses = [p.fit_status for p in trace if p.fit_status is not None]
    assert "accepted" in statuses
    assert trace[-1].tau_room_minutes < trace[0].tau_room_minutes
    assert elapsed < 3.0
