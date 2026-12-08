"""Drift guards binding the ``mpc_v2`` row to the production MPC v2 path.

The production-path adapter calls the functions the climate entity and the
calibration dispatch call, in the order they call them. These tests fail
when production stops calling one of them, when the adapter stops calling
the production object, or when the adapter's bucket keying, adoption or
persistence parts from what the state manager does. One test runs a day
through the adapter and through the production learners and calibration
side by side and holds every cycle of the two equal.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
import math
import time
from types import CodeType, ModuleType, SimpleNamespace
from typing import Any, cast, override
from unittest.mock import MagicMock

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.core import State
import pytest

from custom_components.better_thermostat import calibration
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.utils import controlling, hvac_action
from custom_components.better_thermostat.utils.calibration import mpc, pid, state_key
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Params,
    PlantParams,
    compute,
    export_mpc_v2_state,
    prior as prior_module,
    reid as reid_module,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.io import MpcV2Output
from custom_components.better_thermostat.utils.calibration.mpc_v2.params import (
    AUTO_START_TAU_ROOM_MIN,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
    MpcV2ReidData,
)
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.state_manager import StateManager
from custom_components.better_thermostat.utils.thermal_learning import (
    HeatingPowerTracker,
    HeatLossTracker,
)
from tests.benchmark import runner as runner_module
from tests.benchmark.adapters import mpc_v2_production_adapter as adapter_module
from tests.benchmark.adapters.base import BenchmarkContext
from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.adapters.indirect_trv import TADO_PARAMS, IndirectTrvAdapter
from tests.benchmark.adapters.mpc_v2_production_adapter import (
    LONG_RUNNING_HOST_SECONDS,
    SCENARIO_EPOCH,
    MpcV2ProductionAdapter,
)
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

# The chain production keys an MPC v2 state through: each caller and the
# name it loads.
_KEY_CHAIN = [
    pytest.param(calibration._compute_mpc_v2_balance, "build_mpc_key", id="single"),
    pytest.param(
        calibration._compute_mpc_v2_balance, "build_mpc_group_key", id="group"
    ),
    pytest.param(mpc.build_mpc_key, "build_bucket_key", id="single_bucket"),
    pytest.param(mpc.build_mpc_group_key, "build_bucket_key", id="group_bucket"),
    pytest.param(pid.build_bucket_key, "bucket_tag_of", id="bucket_tag"),
]


@pytest.mark.parametrize(("name", "home", "production_caller"), _CALL_SITES)
def test_adapter_calls_what_production_calls(name, home, production_caller):
    """Production and the adapter both call the same function object."""
    assert name in set(_names(production_caller.__code__))
    assert name in _module_names(adapter_module)
    assert getattr(adapter_module, name) is getattr(home, name)


@pytest.mark.parametrize(("caller", "name"), _KEY_CHAIN)
def test_production_keys_mpc_v2_through_the_bucket_key(caller, name):
    """Production's MPC v2 key goes through ``build_bucket_key``."""
    assert name in set(_names(caller.__code__))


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

    balance = list(_names(calibration._compute_mpc_v2_balance.__code__))
    assert (
        balance.index("resolve_mpc_v2_plant_prior")
        < balance.index("compute_mpc_v2")
        < balance.index("_record_mpc_v2_reid_sample")
        < balance.index("_maybe_start_mpc_v2_reid_fit")
    )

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
    """A new thermostat's first cycle runs on the AUTO start prior."""
    adapter = MpcV2ProductionAdapter()

    out = adapter.step(_ctx(0.0))

    expected = AUTO_START_TAU_ROOM_MIN
    assert adapter.learning_trace()[0].tau_room_minutes == expected
    assert out.diagnostics["tau_room_min"] == expected


@pytest.mark.parametrize("target", [21.0, 21.2, 18.0, math.nan])
def test_bucket_tag_matches_the_production_key(target):
    """The adapter keys a target where production keys MPC v2 state."""
    adapter = MpcV2ProductionAdapter()
    entity = cast(
        BetterThermostat,
        SimpleNamespace(unique_id=adapter._unique_id, heat_target_temperature=target),
    )

    adapter_key = adapter._state_key(target)

    assert adapter_key == mpc.build_mpc_key(entity, adapter_module._TRV_ENTITY_ID)
    group_key = mpc.build_mpc_group_key(entity)
    assert adapter_key.rsplit(":", 1)[1] == group_key.rsplit(":", 1)[1]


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


# MPC v2 on the fixed 480 min prior, per scenario: the balanced overall
# score, discomfort (K·h), total valve travel (%) and delivered heat (K).
_PRIOR480_RECORDED = {
    S01_SETPOINT_STEP_SMALL.name: (0.900, 0.254394271332119, 258.0, 6.948065102194565),
    S07_OUTDOOR_STEP_COLD.name: (0.938, 0.0, 152.0, 15.019117972561443),
    S14_NIGHTLY_SETBACK.name: (0.922, 5.726028508717059, 395.0, 33.41752374538163),
}


@pytest.mark.parametrize(
    "scenario",
    [S01_SETPOINT_STEP_SMALL, S07_OUTDOOR_STEP_COLD, S14_NIGHTLY_SETBACK],
    ids=lambda s: s.name,
)
def test_prior480_row_holds_its_recorded_metrics(scenario):
    """The fixed-prior row keeps the metrics recorded for it."""
    row = run_scenario(ADAPTER_FACTORIES["mpc_v2+prior480"](), scenario)
    oracle = run_scenario(IdealOracleAdapter(plant_params=scenario.plant), scenario)

    overall, discomfort, travel, heat = _PRIOR480_RECORDED[scenario.name]
    assert row.metrics.discomfort_K_h == pytest.approx(discomfort, rel=1e-9, abs=1e-12)
    assert row.metrics.total_valve_travel_percent == pytest.approx(travel, rel=1e-9)
    assert row.metrics.delivered_heat_K == pytest.approx(heat, rel=1e-9)
    score = compute_scores(row.metrics, oracle.metrics, PROFILES["balanced"])
    assert score.overall == pytest.approx(overall, abs=5e-4)


def test_a_day_runs_a_fit_and_adopts_it_in_time():
    """A day with a setback cycle fits, adopts and stays cheap to run."""
    adapter = MpcV2ProductionAdapter()

    started = time.perf_counter()
    run_scenario(adapter, S15_DAILY_CYCLE)
    elapsed = time.perf_counter() - started

    trace = adapter.learning_trace()
    statuses = [p.fit_status for p in trace if p.fit_status is not None]
    assert "accepted" in statuses
    assert trace[0].tau_room_minutes == AUTO_START_TAU_ROOM_MIN
    assert trace[-1].tau_room_minutes != trace[0].tau_room_minutes
    assert elapsed < 3.0


def test_a_fit_from_the_start_prior_lands_near_the_room():
    """A fit started far from the room does not settle on a parameter bound.

    The first fit runs while the room is on the fast AUTO prior, a quarter of
    S15's room time constant, which is also the bar the fit has to beat.
    """
    adapter = MpcV2ProductionAdapter()

    run_scenario(adapter, S15_DAILY_CYCLE)

    room = S15_DAILY_CYCLE.plant
    adopted = {
        (p.tau_room_minutes, p.gain_heater)
        for p in adapter.learning_trace()
        if p.tau_room_minutes != AUTO_START_TAU_ROOM_MIN
    }
    assert adopted
    for tau, gain in adopted:
        assert room.tau_room_min / 2.0 <= tau <= 2.0 * room.tau_room_min
        assert gain > reid_module.GAIN_HEATER_BOUNDS[0]


def test_behind_a_setpoint_a_reported_position_feeds_the_samples():
    """An indirect TRV that reports its position records re-ID samples."""
    reported = replace(TADO_PARAMS, reports_valve_position=True)
    for params, expected in ((TADO_PARAMS, False), (reported, True)):
        wrapper = cast(Any, runner_module._mpc_v2_behind_setpoint(params))
        assert isinstance(wrapper, IndirectTrvAdapter)
        inner = wrapper.inner
        assert isinstance(inner, MpcV2ProductionAdapter)
        assert inner._direct_valve is False
        assert inner._valve_position_reported is expected


class _DoneFuture:
    """An executor job that ran when it was submitted."""

    def __init__(self, value: object) -> None:
        self._value = value

    def result(self) -> object:
        return self._value

    def add_done_callback(self, callback: Callable[[_DoneFuture], None]) -> None:
        callback(self)


class _ProductionThermostat:
    """The climate entity state the production MPC v2 path reads.

    The learners, the HVAC action and the calibration run on the production
    code; this object only holds what the climate entity would hold.
    """

    _compute_hvac_action = BetterThermostat._compute_hvac_action
    _compute_hvac_action_pure = BetterThermostat._compute_hvac_action_pure
    _commit_hvac_action = BetterThermostat._commit_hvac_action
    _cooler_previously_active = BetterThermostat._cooler_previously_active
    _get_outdoor_temperature = BetterThermostat._get_outdoor_temperature
    heating_power = BetterThermostat.heating_power
    heat_loss_rate = BetterThermostat.heat_loss_rate

    def __init__(self, unique_id: str, entity_id: str) -> None:
        self.t = 0.0
        self.plant_prior: PlantParams | None = None
        self.outdoor_temperature = 0.0
        self.unique_id = unique_id
        self.entity_id = entity_id
        self.device_name = "twin"
        self.state_mgr = StateManager(MagicMock(), "twin")
        self.trv = SimpleNamespace(
            advanced={CONF_CALIBRATION: CalibrationOutput.DIRECT_VALVE_BASED.value},
            capabilities=lambda: SimpleNamespace(supports_valve_write=True),
            valve_position=None,
            last_valve_percent=None,
            current_temperature=None,
            valve_max_opening=100.0,
            calibration_balance=None,
        )
        self.real_trvs = {entity_id: self.trv}
        self.hass = SimpleNamespace(
            states=SimpleNamespace(get=self._read_state),
            async_add_executor_job=lambda job, *args: _DoneFuture(job(*args)),
        )
        self.clock = SimpleNamespace(
            monotonic=lambda: self.t + LONG_RUNNING_HOST_SECONDS,
            now=self._wall_clock,
            utcnow=self._wall_clock,
        )
        self.kernel_state = SimpleNamespace(
            control_mode=SimpleNamespace(mode=ControlMode.OPTIMAL)
        )
        self.outdoor_sensor_entity_id = "sensor.outdoor"
        self.weather_entity_id: str | None = None
        self.cooler_entity_id: str | None = None
        self.hvac_mode = HVACMode.HEAT
        self.bt_hvac_mode = HVACMode.HEAT
        self.tolerance = adapter_module.DEFAULT_TOLERANCE_KELVIN
        self.cool_target_temperature: float | None = None
        self.heat_target_temperature = 0.0
        self.room_temperature = 0.0
        self.contact_open = False
        self.contact_sensed_open = False
        self.call_for_heat = True
        self.learning_held = False
        self.is_removed = False
        self.dispatched_control_cycle: object | None = None
        self.attr_hvac_action: HVACAction | None = None
        self.old_attr_hvac_action: HVACAction | None = None
        self._hysteresis = adapter_module.ToleranceHysteresis()
        self._heating_tracker = HeatingPowerTracker()
        self._loss_tracker = HeatLossTracker()
        self.schedule_save_state = MagicMock()
        self.async_write_ha_state = MagicMock()

    def _wall_clock(self):
        return SCENARIO_EPOCH + timedelta(seconds=self.t)

    def _read_state(self, entity_id: str) -> State | None:
        if entity_id != self.outdoor_sensor_entity_id:
            return None
        return State(
            entity_id, str(self.outdoor_temperature), {"unit_of_measurement": "°C"}
        )

    def run_cycle(
        self, ctx: BenchmarkContext, loop: asyncio.AbstractEventLoop
    ) -> MpcV2Output | None:
        """Run the learners and the MPC v2 balance on ``ctx``."""
        self.t = ctx.t
        self.heat_target_temperature = ctx.target_temperature
        self.room_temperature = ctx.room_temperature
        self.contact_open = self.contact_sensed_open = ctx.window_open
        self.trv.current_temperature = ctx.trv_temperature
        self.trv.last_valve_percent = ctx.last_valve_percent
        entity = cast(BetterThermostat, self)
        loop.run_until_complete(BetterThermostat.calculate_heating_power(entity))
        loop.run_until_complete(BetterThermostat.calculate_heat_loss(entity))
        output, _ = calibration._compute_mpc_v2_balance(entity, self.entity_id)
        return output


# Scenario seconds a window stands open: once while the room heats up in
# the morning, once in the night setback after the fit.
_WINDOWS = ((1800.0, 3600.0), (72000.0, 73800.0))


@dataclass
class _Cycle:
    adapter_out: Any
    production_out: MpcV2Output | None


class _TwinnedAdapter(MpcV2ProductionAdapter):
    """The production adapter, with the production path run on each cycle."""

    def __init__(self, check: Callable[[_TwinnedAdapter, BenchmarkContext], None]):
        super().__init__()
        self.production = _ProductionThermostat(
            self._unique_id, adapter_module._TRV_ENTITY_ID
        )
        self._loop = asyncio.new_event_loop()
        self._check = check
        self.cycles: list[_Cycle] = []

    @override
    def _compute(self, ctx):
        window = any(start <= ctx.t < end for start, end in _WINDOWS)
        # Both read the outdoor temperature the way production reads a
        # sensor state of it.
        self.production.outdoor_temperature = round(ctx.outdoor_temperature, 2)
        outdoor = calibration._get_current_outdoor_temperature(
            cast(BetterThermostat, self.production)
        )
        assert outdoor is not None
        ctx = replace(
            ctx, window_open=ctx.window_open or window, outdoor_temperature=outdoor
        )
        out = super()._compute(ctx)
        production_out = self.production.run_cycle(ctx, self._loop)
        self.cycles.append(_Cycle(out, production_out))
        self._check(self, ctx)
        return out

    def close(self) -> None:
        self._loop.close()


def _states_of(adapter: MpcV2ProductionAdapter) -> dict[str, object]:
    states: dict[str, object] = {
        key: export_mpc_v2_state(live) for key, live in adapter._live.items()
    }
    for key, stored in adapter._stored.items():
        states.setdefault(key, stored)
    return states


def _production_states(manager: StateManager) -> dict[str, object]:
    states: dict[str, object] = {
        key: export_mpc_v2_state(live) for key, live in manager._mpc_v2_live.items()
    }
    for key, stored in manager.state.mpc_v2.items():
        states.setdefault(key, stored)
    return states


def _check_cycle(adapter: _TwinnedAdapter, ctx: BenchmarkContext) -> None:
    production = adapter.production
    manager = production.state_mgr
    cycle = adapter.cycles[-1]
    trace = adapter.learning_trace()[-1]

    assert production.plant_prior is not None
    assert production.plant_prior.tau_room_min == trace.tau_room_minutes, ctx.t
    assert production.plant_prior.gain_heater == trace.gain_heater, ctx.t
    assert (
        production._heating_tracker.heating_power
        == adapter._heating_tracker.heating_power
    )
    assert (
        production._loss_tracker.heat_loss_rate == adapter._loss_tracker.heat_loss_rate
    )
    assert _production_states(manager) == _states_of(adapter), ctx.t
    reid_key = f"{adapter._unique_id}:reid"
    production_buffer = manager.get_mpc_v2_reid_runtime(reid_key).buffer.samples
    assert production_buffer == adapter._reid_runtime.buffer.samples, ctx.t
    assert manager.get_mpc_v2_reid(reid_key) == adapter._reid_result, ctx.t

    if cycle.adapter_out.diagnostics.get("early_exit"):
        assert cycle.production_out is None, ctx.t
        return
    assert cycle.production_out is not None, ctx.t
    assert cycle.production_out.valve_percent == round(cycle.adapter_out.valve_percent)
    balance = production.trv.calibration_balance
    tau = cycle.adapter_out.diagnostics["tau_room_min"]
    assert balance["debug"]["tau_room_min"] == tau, ctx.t
    assert cycle.production_out.diagnostics.tau_room_min == tau, ctx.t


def test_the_adapter_runs_what_production_runs(monkeypatch):
    """A day through the adapter and through production ends the same.

    Every cycle of a daily cycle with two open windows runs once through the
    adapter and once through the production learners and
    ``_compute_mpc_v2_balance``; the learned rates, the plant prior, every
    bucket's controller state, the sample buffer, the adopted fit and the
    valve command agree on each cycle.
    """
    adapter = _TwinnedAdapter(_check_cycle)
    monkeypatch.setattr(compute, "time", lambda: adapter.production.t)
    resolve = calibration.resolve_mpc_v2_plant_prior

    def _recorded_prior(*args: Any, **kwargs: Any) -> PlantParams:
        adapter.production.plant_prior = resolve(*args, **kwargs)
        return adapter.production.plant_prior

    monkeypatch.setattr(calibration, "resolve_mpc_v2_plant_prior", _recorded_prior)
    try:
        run_scenario(adapter, S15_DAILY_CYCLE)
    finally:
        adapter.close()

    trace = adapter.learning_trace()
    assert "accepted" in {p.fit_status for p in trace}
    assert len({p.bucket_tag for p in trace}) >= 3
    assert any(c.production_out is None for c in adapter.cycles)
    assert adapter._reid_result is not None
