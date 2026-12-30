"""Drift guards binding the ``mpc_v2`` row to the production MPC v2 path.

The production-path adapter calls the functions the climate entity and the
calibration dispatch call, in the order they call them. These tests fail
when production stops calling one of them, when the adapter stops calling
the production object, or when the adapter's bucket keying or
persistence parts from what the state manager does. One test runs a day
through the adapter and through the production learners and calibration
side by side and holds every cycle of the two equal.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import math
from types import CodeType, ModuleType, SimpleNamespace
from typing import Any, cast, override
from unittest.mock import MagicMock

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.core import State
import pytest

from custom_components.better_thermostat import calibration
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactReading,
    ContactRecovery,
    step,
)
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.outdoor import add_reading
from custom_components.better_thermostat.utils import hvac_action
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.calibration import mpc, pid, state_key
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2PlantPreset,
    PlantParams,
    compute,
    export_mpc_v2_state,
    make_plant_prior,
    params as params_module,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.io import MpcV2Output
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CONF_MPC_V2_PLANT_PRESET,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.state_manager import StateManager
from custom_components.better_thermostat.utils.thermal_learning import (
    HeatingPowerTracker,
    HeatLossTracker,
)
from custom_components.better_thermostat.utils.weather import DampedSource
from tests.benchmark.adapters import mpc_v2_production_adapter as adapter_module
from tests.benchmark.adapters.base import BenchmarkContext
from tests.benchmark.adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from tests.benchmark.runner import HOLDING_DAY_S, run_scenario, starts_holding
from tests.benchmark.scenarios import S15_DAILY_CYCLE

# The wall clock at scenario time 0 of the production twin.
SCENARIO_EPOCH = datetime(2026, 1, 5, tzinfo=UTC)

# How long the production twin's host has been running at scenario time 0,
# in seconds.
LONG_RUNNING_HOST_SECONDS = 7 * 86400.0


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
        "make_plant_prior",
        params_module,
        calibration._compute_mpc_v2_balance,
        id="make_plant_prior",
    ),
    pytest.param(
        "compute_mpc_v2",
        compute,
        calibration._compute_mpc_v2_balance,
        id="compute_mpc_v2",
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


def test_the_balance_runs_in_the_order_of_the_adapter():
    """Prior, then controller, in production as in the adapter."""
    balance = list(_names(calibration._compute_mpc_v2_balance.__code__))
    assert balance.index("make_plant_prior") < balance.index("compute_mpc_v2")

    adapter = list(_names(MpcV2ProductionAdapter._compute.__code__))
    assert adapter.index("make_plant_prior") < adapter.index("compute_mpc_v2")


@pytest.mark.parametrize("learned", ["heat_loss_rate", "heating_power"])
def test_no_thermal_learner_reaches_the_mpc_v2_prior(learned):
    """The adapter may leave the thermal learners out: MPC v2 reads neither rate."""
    names = set(_names(calibration._compute_mpc_v2_balance.__code__))
    names |= set(_names(params_module.make_plant_prior.__code__))
    assert learned not in names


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
    """A new thermostat's first cycle runs on the Medium room model."""
    adapter = MpcV2ProductionAdapter()

    out = adapter.step(_ctx(0.0))

    expected = make_plant_prior(MpcV2PlantPreset.MEDIUM_ROOM).tau_room_min
    assert expected == 480.0
    assert adapter.plan_trace()[0].tau_room_minutes == expected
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
    assert {p.bucket_tag for p in adapter.plan_trace()} == {"t21.0", "t18.0"}


def test_a_restart_keeps_what_production_persists():
    """Export and reset keep every bucket's state and resume from it."""
    adapter = MpcV2ProductionAdapter()
    _run(adapter, [21.0] * 6 + [18.0] * 6)
    exported = adapter.export_state()
    stored_keys = set(exported["mpc_v2"])
    assert len(stored_keys) == 2

    adapter.reset(prior=exported)

    assert set(adapter._stored) == stored_keys
    assert adapter._live == {}
    assert adapter.export_state() == exported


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
    airing_holds_learning = BetterThermostat.airing_holds_learning
    lasting_learning_held = BetterThermostat.lasting_learning_held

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
            resting_command=None,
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
            control_mode=SimpleNamespace(mode=ControlMode.OPTIMAL),
            quiet_valve=None,
            anomaly_detection=False,
            anomaly_suppression=False,
            anomaly=AnomalyState(),
        )
        self.outdoor_sensor_entity_id = "sensor.outdoor"
        self.flow_sensor_entity_id: str | None = None
        self.weather_entity_id: str | None = None
        self.outdoor_source = DampedSource()
        self.off_temperature = 20.0
        self.weather_source = DampedSource()
        self.cooler_entity_id: str | None = None
        self.hvac_mode = HVACMode.HEAT
        self.bt_hvac_mode = HVACMode.HEAT
        self.tolerance = 0.0
        self.cool_target_temperature: float | None = None
        self.heat_target_temperature = 0.0
        self.room_temperature = 0.0
        self.contact_open = False
        self.call_for_heat = True
        self.learning_held = False
        self.contact_recovery = ContactRecovery()
        self.anomaly_evidence = AnomalyEvidenceTracker()
        self.is_removed = False
        self.dispatched_control_cycle: object | None = None
        self.attr_hvac_action: HVACAction | None = None
        self.old_attr_hvac_action: HVACAction | None = None
        self._hysteresis = hvac_action.ToleranceHysteresis()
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
        self.contact_open = ctx.window_open
        self.contact_recovery = step(
            self.contact_recovery,
            ContactReading(
                reported_open=ctx.window_open, confirmed_open=ctx.window_open
            ),
            self.clock.monotonic(),
        )
        self.trv.current_temperature = ctx.trv_temperature
        self.trv.last_valve_percent = ctx.last_valve_percent
        # The outdoor sensor's listener feeds each new state to the filter.
        self.outdoor_source.damping = add_reading(
            self.outdoor_source.damping,
            ctx.outdoor_temperature,
            self.clock.utcnow().timestamp(),
        )
        entity = cast(BetterThermostat, self)
        loop.run_until_complete(BetterThermostat.calculate_heating_power(entity))
        loop.run_until_complete(BetterThermostat.calculate_heat_loss(entity))
        output, _ = calibration._compute_mpc_v2_balance(entity, self.entity_id)
        return output


# Controller-clock seconds a window stands open: once while the room heats
# up in the morning, once in the night setback. The controller clock runs on
# from the day of holding S15 starts with.
_WINDOWS = tuple(
    (HOLDING_DAY_S + start, HOLDING_DAY_S + end)
    for start, end in ((1800.0, 3600.0), (72000.0, 73800.0))
)


@dataclass
class _Cycle:
    adapter_out: Any
    production_out: MpcV2Output | None


class _TwinnedAdapter(MpcV2ProductionAdapter):
    """The production adapter, with the production path run on each cycle."""

    def __init__(
        self,
        check: Callable[[_TwinnedAdapter, BenchmarkContext], None],
        preset: MpcV2PlantPreset = MpcV2PlantPreset.AUTO,
    ):
        super().__init__(preset=preset)
        self.production = _ProductionThermostat(
            self._unique_id, adapter_module._TRV_ENTITY_ID
        )
        self.production.trv.advanced[CONF_MPC_V2_PLANT_PRESET] = preset.value
        self._loop = asyncio.new_event_loop()
        self._check = check
        self.cycles: list[_Cycle] = []
        self.window_cycles = 0

    @override
    def _compute(self, ctx):
        window = any(start <= ctx.t < end for start, end in _WINDOWS)
        self.window_cycles += window and ctx.t >= HOLDING_DAY_S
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
    trace = adapter.plan_trace()[-1]

    assert production.plant_prior is not None
    assert production.plant_prior.tau_room_min == trace.tau_room_minutes, ctx.t
    assert production.plant_prior.gain_heater == trace.gain_heater, ctx.t
    assert _production_states(manager) == _states_of(adapter), ctx.t

    if cycle.adapter_out.diagnostics.get("early_exit"):
        assert cycle.production_out is None, ctx.t
        return
    assert cycle.production_out is not None, ctx.t
    assert cycle.production_out.valve_percent == round(cycle.adapter_out.valve_percent)
    balance = production.trv.calibration_balance
    tau = cycle.adapter_out.diagnostics["tau_room_min"]
    assert balance["debug"]["tau_room_min"] == tau, ctx.t
    assert cycle.production_out.diagnostics.tau_room_min == tau, ctx.t


def _run_twinned(monkeypatch, preset: MpcV2PlantPreset) -> _TwinnedAdapter:
    """Run S15 through the adapter and production side by side on ``preset``."""
    adapter = _TwinnedAdapter(_check_cycle, preset)
    monkeypatch.setattr(compute, "time", lambda: adapter.production.t)
    resolve = calibration.make_plant_prior

    def _recorded_prior(*args: Any, **kwargs: Any) -> PlantParams:
        adapter.production.plant_prior = resolve(*args, **kwargs)
        return adapter.production.plant_prior

    monkeypatch.setattr(calibration, "make_plant_prior", _recorded_prior)
    try:
        run_scenario(adapter, S15_DAILY_CYCLE)
    finally:
        adapter.close()
    return adapter


@pytest.mark.parametrize(
    "preset", [MpcV2PlantPreset.MEDIUM_ROOM, MpcV2PlantPreset.LARGE_ROOM]
)
def test_a_room_size_row_runs_what_production_runs(monkeypatch, preset):
    """On a room size the adapter keeps production's prior."""
    adapter = _run_twinned(monkeypatch, preset)

    expected = make_plant_prior(preset=preset).tau_room_min
    assert {p.tau_room_minutes for p in adapter.plan_trace()} == {expected}


def test_the_adapter_runs_what_production_runs(monkeypatch):
    """A day through the adapter and through production ends the same.

    Every cycle of a daily cycle with two open windows runs once through the
    adapter and once through the production learners and
    ``_compute_mpc_v2_balance``; the plant prior, every bucket's controller
    state and the valve command agree on each cycle.
    """
    adapter = _run_twinned(monkeypatch, MpcV2PlantPreset.AUTO)

    assert starts_holding(S15_DAILY_CYCLE)
    assert adapter.window_cycles > 0
    trace = adapter.plan_trace()
    assert {p.tau_room_minutes for p in trace} == {480.0}
    assert len({p.bucket_tag for p in trace}) >= 3
    assert any(c.production_out is None for c in adapter.cycles)
