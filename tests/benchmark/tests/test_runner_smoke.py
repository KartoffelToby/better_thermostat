"""End-to-end runs through the shared drive loop."""

from __future__ import annotations

from dataclasses import replace
import math
from typing import Any, override

import pytest

from tests.benchmark import schedules
from tests.benchmark.actuator import Actuator, ActuatorParams
from tests.benchmark.adapters.base import (
    BenchmarkContext,
    BenchmarkOutput,
    ControllerFamily,
)
from tests.benchmark.adapters.mpc_adapter import MpcAdapter
from tests.benchmark.metrics import compute_metrics
from tests.benchmark.multi_trv_runner import (
    group_in,
    make_multi_trv_adapter,
    run_multi_trv_scenario,
    start_group_holding,
)
from tests.benchmark.plant import PlantState, TwoStatePlant
from tests.benchmark.runner import (
    ADAPTER_FACTORIES,
    _drive_adapter,
    _make_adapter,
    _SingleTrvFacade,
    run_scenario,
)
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL, ScenarioConfig
from tests.benchmark.sensor import SensorParams


def test_mpc_against_s01_runs_to_completion():
    """End-to-end: MPC adapter runs through S01 without crashes."""
    adapter = MpcAdapter()
    result = run_scenario(adapter, S01_SETPOINT_STEP_SMALL)
    # Smoke-level expectations only — assert nothing crashed and produced
    # something sensible.
    assert result.controller == "mpc"
    assert result.scenario == S01_SETPOINT_STEP_SMALL.name
    # Metric values are finite numbers (settling may legitimately be inf if
    # the algorithm fails to converge — we don't assert PASS here).
    m = result.metrics
    # Finite (not NaN/inf) is the real invariant; >= 0 alone would admit inf.
    assert math.isfinite(m.max_overshoot_K)
    assert math.isfinite(m.max_undershoot_K)
    assert (m.settling_time_min >= 0.0) or math.isinf(m.settling_time_min)
    assert math.isfinite(m.rmse_tracking_K)
    assert math.isfinite(m.valve_cycle_count)
    assert math.isfinite(m.integral_valve_percent_minutes)


def test_mpc_run_is_deterministic():
    """Two independent MPC runs of S01 produce byte-identical metrics.

    The production MPC uses ``random.random()`` for its hybrid-learning
    forced calibration; the adapter seeds a deterministic stand-in so the
    benchmark's reproducibility guarantee holds for MPC too. This guards
    against that seeding regressing.
    """
    a = run_scenario(MpcAdapter(), S01_SETPOINT_STEP_SMALL).metrics
    b = run_scenario(MpcAdapter(), S01_SETPOINT_STEP_SMALL).metrics
    assert a == b


# A room 4 K below its target with the window open for the whole run.
_COLD_ROOM_WINDOW_OPEN = ScenarioConfig(
    name="window_open_cold_room",
    description="Window open throughout, room 4 K below a 21 °C target",
    duration_minutes=20,
    plant=S01_SETPOINT_STEP_SMALL.plant,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    window_open_schedule=lambda _t: True,
    initial_room_temperature=17.0,
)


@pytest.mark.parametrize("controller", sorted(ADAPTER_FACTORIES))
def test_open_window_closes_the_valve_for_every_controller(controller):
    """No registered controller heats a cold room through an open window.

    Better Thermostat turns the TRVs off while a window is open, whatever
    the calibration mode, so the plant sees a closed valve for the whole run.
    """
    result = run_scenario(
        _make_adapter(controller, _COLD_ROOM_WINDOW_OPEN.plant), _COLD_ROOM_WINDOW_OPEN
    )
    assert result.metrics.integral_valve_percent_minutes == 0.0


def test_open_window_closes_the_valve_on_a_multi_trv_plant():
    """The multi-TRV block drives the same loop and closes every radiator."""
    group = group_in(_COLD_ROOM_WINDOW_OPEN.plant, "symmetric")
    result = run_multi_trv_scenario(
        make_multi_trv_adapter("pid", group), _COLD_ROOM_WINDOW_OPEN, group
    )
    assert result.metrics.integral_valve_percent_minutes == 0.0


class _ConstantValveAdapter:
    """Commands a fixed valve and records every context it is handed."""

    name: str = "constant_valve"
    family: ControllerFamily = "valve"

    def __init__(self, valve_percent: float) -> None:
        self._valve_percent = valve_percent
        self.seen: list[BenchmarkContext] = []

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        _ = prior
        self.seen.clear()

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        self.seen.append(ctx)
        return BenchmarkOutput(valve_percent=self._valve_percent)

    def export_state(self) -> dict[str, Any]:
        return {}


def test_open_window_overrides_the_valve_only_while_open():
    """The controller keeps running through the window; only the plant input closes.

    The controller is told the window is open, and each step hands it the
    valve the plant received on the step before: closed while the window
    is open, its own command again once the window closes.
    """
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=schedules.pulse_bool(5 * 60.0, 10 * 60.0),
    )
    adapter = _ConstantValveAdapter(60.0)
    plant = TwoStatePlant(scenario.plant, PlantState(T_room=17.0, T_rad=17.0))
    facade = _SingleTrvFacade(plant, Actuator(ActuatorParams()))

    _drive_adapter(
        adapter, facade, scenario, 60.0, 15 * 60.0, handle_controller_restart=False
    )

    seen = {round(ctx.t / 60.0): ctx for ctx in adapter.seen}
    assert [seen[m].window_open for m in (4, 5, 9, 10)] == [False, True, True, False]
    # The valve applied at minutes 4, 5, 9 and 10.
    applied = [seen[m + 1].last_valve_percent for m in (4, 5, 9, 10)]
    assert applied == [60.0, 0.0, 0.0, 60.0]


def test_a_constant_command_through_a_window_writes_the_valve_never():
    """The window is the TRV's mode, so the series marks it and the valve stays.

    The plant gets a closed valve while the window is open, but Better
    Thermostat switches the TRV off rather than writing 0 %, and the
    command it sends after the window is the one it sent before.
    """
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=schedules.pulse_bool(5 * 60.0, 10 * 60.0),
    )
    adapter = _ConstantValveAdapter(60.0)
    plant = TwoStatePlant(scenario.plant, PlantState(T_room=17.0, T_rad=17.0))
    facade = _SingleTrvFacade(plant, Actuator(ActuatorParams()))

    series = _drive_adapter(
        adapter, facade, scenario, 60.0, 15 * 60.0, handle_controller_restart=False
    )

    assert list(series.window_open) == [False] * 5 + [True] * 5 + [False] * 6
    assert compute_metrics(series, transient_start_s=0.0).radio_write_count == 0


class _RecordingActuator(Actuator):
    """Records the flow each ``apply`` hands to the plant."""

    def __init__(self, params: ActuatorParams) -> None:
        super().__init__(params)
        self.flows: list[float] = []

    @override
    def apply(self, command_percent: float) -> float:
        flow = super().apply(command_percent)
        self.flows.append(flow)
        return flow


class _ScheduledValveAdapter(_ConstantValveAdapter):
    """Commands 60 % for two minutes, 5 % for two, 8 % until minute 10, then 3 %."""

    @override
    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        self.seen.append(ctx)
        minute = ctx.t / 60.0
        if minute < 2:
            return BenchmarkOutput(valve_percent=60.0)
        if minute < 4:
            return BenchmarkOutput(valve_percent=5.0)
        if minute < 10:
            return BenchmarkOutput(valve_percent=8.0)
        return BenchmarkOutput(valve_percent=3.0)


def test_open_window_closes_the_plant_valve_through_actuator_hysteresis():
    """The window close reaches the plant when hysteresis would hold the valve.

    With a 10 % band, the valve moves from 60 % to 5 % and then holds 5 %
    against the 8 % command. Closing for the window is inside that band
    too, yet the plant must get 0 %, not the held 5 %. After the window,
    3 % lies inside the band around the closed valve, so it stays closed.
    """
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=schedules.pulse_bool(5 * 60.0, 10 * 60.0),
    )
    adapter = _ScheduledValveAdapter(0.0)
    plant = TwoStatePlant(scenario.plant, PlantState(T_room=17.0, T_rad=17.0))
    actuator = _RecordingActuator(ActuatorParams(hysteresis_percent=10.0))
    facade = _SingleTrvFacade(plant, actuator)

    _drive_adapter(
        adapter, facade, scenario, 60.0, 15 * 60.0, handle_controller_restart=False
    )

    # One entry per minute, minutes 0 to 15.
    window = [ctx.window_open for ctx in adapter.seen]
    assert window == [False] * 5 + [True] * 5 + [False] * 6
    assert actuator.flows == [0.6] * 2 + [0.05] * 3 + [0.0] * 11


def test_a_command_inside_the_actuator_deadband_delivers_no_heat():
    """Energy follows the plant: a valve held shut by the deadband heats nothing.

    The commanded valve integral still counts the 3 % command, while the
    delivered heat matches a run with the valve closed.
    """
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=None,
        actuator_params=ActuatorParams(deadband_percent=5.0),
    )
    commanded = run_scenario(_ConstantValveAdapter(3.0), scenario).metrics
    closed = run_scenario(_ConstantValveAdapter(0.0), scenario).metrics
    assert commanded.integral_valve_percent_minutes > 0.0
    assert commanded.delivered_heat_K == pytest.approx(closed.delivered_heat_K)


def test_the_context_carries_the_calibration_error_of_the_held_reading():
    """Between sensor reports the oracle sees the drift the candidate sees."""
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=None,
        sensor_params=SensorParams(sample_interval_s=600.0, drift_K_per_h=0.6),
    )
    adapter = _ConstantValveAdapter(0.0)
    run_scenario(adapter, scenario, step_s=60.0)
    seen = {round(ctx.t / 60.0): ctx.sensor_calibration_error_K for ctx in adapter.seen}
    # Reports at minutes 0 and 10; minute 5 still holds the minute-0 drift.
    assert seen[5] == pytest.approx(0.0)
    assert seen[10] == pytest.approx(0.1)


@pytest.mark.parametrize("fraction", [0.0, 0.1, 1.0])
def test_the_context_carries_the_trv_sensor_reading(fraction: float):
    """Controllers see the TRV's own reading, between room and radiator."""
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=None,
        trv_sensor_rad_fraction=fraction,
    )
    adapter = _ConstantValveAdapter(100.0)
    run_scenario(adapter, scenario, step_s=60.0)
    readings = [ctx.trv_temperature for ctx in adapter.seen]
    assert all(r is not None and r == round(r, 1) for r in readings)
    excess = [
        r - ctx.raw_room_temperature
        for r, ctx in zip(readings, adapter.seen, strict=True)
        if r is not None
    ]
    if fraction == 0.0:
        assert max(abs(e) for e in excess) <= 0.05 + 1e-9
    else:
        assert max(excess) > 1.0


def test_the_context_carries_the_filter_and_slope_after_the_first_ticks():
    """The EMA and its slope reach the controllers from the minute ticks on."""
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN, window_open_schedule=None, sensor_params=SensorParams()
    )
    adapter = _ConstantValveAdapter(100.0)
    run_scenario(adapter, scenario, step_s=30.0)
    by_t = {ctx.t: ctx for ctx in adapter.seen}
    assert by_t[0.0].room_temperature_filtered is not None
    assert by_t[60.0].temperature_slope_K_per_min is None
    slope = by_t[600.0].temperature_slope_K_per_min
    assert slope is not None
    assert slope > 0.0


def test_a_restart_clears_the_input_stage():
    """An HA restart starts the filter over from the next reading."""
    plain = replace(_COLD_ROOM_WINDOW_OPEN, window_open_schedule=None)
    uninterrupted = _ConstantValveAdapter(100.0)
    run_scenario(uninterrupted, plain, step_s=30.0)
    before = {ctx.t: ctx for ctx in uninterrupted.seen}[600.0]
    assert before.temperature_slope_K_per_min is not None

    restarted = _ConstantValveAdapter(100.0)
    run_scenario(restarted, replace(plain, controller_restart_t_s=600.0), step_s=30.0)
    # The adapter's own reset empties its record, so it starts at the restart.
    first = restarted.seen[0]
    assert first.t == 600.0
    assert first.temperature_slope_K_per_min is None
    assert first.room_temperature_filtered == first.room_temperature


def test_without_a_committed_reading_the_controller_sees_the_trv():
    """A sensor that is out from the start leaves the controller on the TRV."""
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN,
        window_open_schedule=None,
        sensor_params=SensorParams(dropout_from_t_s=0.0, dropout_until_t_s=300.0),
    )
    adapter = _ConstantValveAdapter(100.0)
    run_scenario(adapter, scenario, step_s=60.0)
    first = adapter.seen[0]
    assert first.trv_temperature is not None
    # The room is held at 17 °C, so the radiator is warm and the TRV on it
    # reads above the room.
    assert first.trv_temperature > first.raw_room_temperature + 0.5
    assert first.room_temperature == first.trv_temperature


class _SensorAdoptingAdapter(_ConstantValveAdapter):
    """Records every room sensor it is asked to adopt."""

    def __init__(self, valve_percent: float) -> None:
        super().__init__(valve_percent)
        self.adopted: list[SensorParams] = []

    def adopt_sensor(self, sensor: SensorParams) -> None:
        self.adopted.append(sensor)


@pytest.mark.parametrize("learned_sensor", [False, True])
def test_a_learned_sensor_is_handed_to_the_adapter_before_the_first_step(
    learned_sensor: bool,
) -> None:
    """Only a learned-sensor run hands over the scenario's room sensor."""
    sensor = SensorParams(report_threshold_K=0.5, heartbeat_s=3600.0)
    scenario = replace(
        _COLD_ROOM_WINDOW_OPEN, window_open_schedule=None, sensor_params=sensor
    )
    adapter = _SensorAdoptingAdapter(40.0)

    run_scenario(adapter, scenario, learned_sensor=learned_sensor)

    assert adapter.adopted == ([sensor] if learned_sensor else [])


class _RampAdapter:
    """Commands a valve that climbs by ``step_percent`` at every step."""

    name: str = "ramp"
    family: ControllerFamily = "valve"

    def __init__(self, start: float, step_percent: float) -> None:
        self._start = start
        self._step = step_percent
        self._next = start

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        _ = prior
        self._next = self._start

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        _ = ctx
        valve = self._next
        self._next += self._step
        return BenchmarkOutput(valve_percent=valve)

    def export_state(self) -> dict[str, Any]:
        return {}


_HELD_ROOM = replace(_COLD_ROOM_WINDOW_OPEN, window_open_schedule=None)


def _ramp_series(actuator: ActuatorParams, step_percent: float = 1.0):
    plant = TwoStatePlant(_HELD_ROOM.plant, PlantState(T_room=20.0, T_rad=20.0))
    facade = _SingleTrvFacade(plant, Actuator(actuator))
    return _drive_adapter(
        _RampAdapter(30.0, step_percent),
        facade,
        _HELD_ROOM,
        60.0,
        20 * 60.0,
        handle_controller_restart=False,
    )


def test_the_series_records_the_position_a_quantised_valve_holds():
    """A valve that positions in 5 % steps starts once per step, not per command."""
    series = _ramp_series(ActuatorParams(quantize_percent=5.0))
    held = [p for (p,) in series.held_valve_percent_per_trv]
    assert all(p % 5.0 == 0.0 for p in held)
    m = compute_metrics(series, transient_start_s=0.0)
    # Commands 30 … 50 % in 1 % steps; the valve holds 30, 35, …, 50.
    assert m.radio_write_count == 20
    assert m.motor_start_count == 4


def test_a_valve_with_hysteresis_starts_only_when_the_command_leaves_it():
    """Commands inside the hysteresis band move nothing."""
    series = _ramp_series(ActuatorParams(hysteresis_percent=4.0))
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.radio_write_count == 20
    assert m.motor_start_count == 5


def test_a_continuous_valve_starts_once_per_whole_percent():
    """Commands drifting by tenths of a percent move the motor once per percent."""
    series = _ramp_series(ActuatorParams(), step_percent=0.25)
    m = compute_metrics(series, transient_start_s=0.0)
    # 30 → 35 % in quarter-percent steps: five whole percents crossed.
    assert m.motor_start_count == 5


class _SwappingGroupAdapter:
    """Commands each TRV of a group on its own; the mean stays at 30 %."""

    name: str = "swapping_group"
    family: ControllerFamily = "valve"

    def __init__(self, commands: list[tuple[float, ...]]) -> None:
        self._commands = commands
        self._step = 0

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        _ = prior
        self._step = 0

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        _ = ctx
        per_trv = self._commands[min(self._step, len(self._commands) - 1)]
        self._step += 1
        return BenchmarkOutput(
            valve_percent=sum(per_trv) / len(per_trv), valve_percent_per_trv=per_trv
        )

    def export_state(self) -> dict[str, Any]:
        return {}


def test_a_multi_trv_series_records_each_valve_on_its_own():
    """Commands that swap between TRVs leave the mean alone but start two motors and are sent."""
    group = group_in(_HELD_ROOM.plant, "symmetric")
    facade, _ = start_group_holding(_HELD_ROOM, group)
    commands: list[tuple[float, ...]] = [
        (20.0, 40.0, 30.0),
        (40.0, 20.0, 30.0),
        (40.0, 20.0, 30.0),
    ]
    series = _drive_adapter(
        _SwappingGroupAdapter(commands),
        facade,
        _HELD_ROOM,
        60.0,
        120.0,
        handle_controller_restart=False,
    )
    assert [tuple(sample) for sample in series.held_valve_percent_per_trv] == commands
    assert list(series.valve_percent) == [30.0, 30.0, 30.0]
    assert [tuple(sample) for sample in series.radio_command_per_trv] == commands
    m = compute_metrics(series, transient_start_s=0.0)
    assert m.motor_start_count == pytest.approx(2 / 3)
    assert m.radio_write_count == pytest.approx(2 / 3)


def test_the_radio_command_follows_the_adapter_channel():
    """A valve mode sends its whole-percent command, an offset mode nothing."""
    pid = run_scenario(ADAPTER_FACTORIES["pid"](), S01_SETPOINT_STEP_SMALL).metrics
    default = run_scenario(
        ADAPTER_FACTORIES["default"](), S01_SETPOINT_STEP_SMALL
    ).metrics
    tado = run_scenario(
        ADAPTER_FACTORIES["pid+indirect_tado"](), S01_SETPOINT_STEP_SMALL
    ).metrics
    assert pid.radio_write_count == pid.motor_start_count
    assert math.isnan(default.radio_write_count)
    assert math.isfinite(tado.radio_write_count)
