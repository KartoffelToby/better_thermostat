"""Benchmark runner — entry point.

Usage::

    python -m tests.benchmark.runner                              # all x all
    python -m tests.benchmark.runner --controller mpc             # one controller
    python -m tests.benchmark.runner --scenario S01_setpoint_step_small
    python -m tests.benchmark.runner --controller mpc --scenario S01_setpoint_step_small
    python -m tests.benchmark.runner --rooms holdout                # confirm a change
    python -m tests.benchmark.runner --compare pid tpi              # one pair, with its interval
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import logging
import math
import os
from pathlib import Path
import sys
from typing import Any, Literal, Protocol
import zlib

from homeassistant.components.climate.const import HVACAction

from custom_components.better_thermostat.core.desired import HeatingBlock
from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    gating_codes as anomaly_gating_codes,
    next_evaluation_monotonic as anomaly_next_evaluation_monotonic,
    step as anomaly_step,
    visible_codes as anomaly_visible_codes,
)
from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactReading,
    ContactRecovery,
    recovery_after_restart,
    step as contact_recovery_step,
)
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.snapshot import (
    HvacMode,
    TrvReported,
    WorldSnapshot,
)
from custom_components.better_thermostat.core.watchdog import CONTROL_TICK_S
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    MpcV2PlantPreset,
)
from custom_components.better_thermostat.utils.room_evidence import read_room_evidence
from custom_components.better_thermostat.utils.thermal_learning import HeatLossTracker

from . import schedules
from .actuator import Actuator, ActuatorParams, ActuatorProfile, least_opening
from .adapters.base import (
    BenchmarkContext,
    ControlCycleGate,
    ControllerAdapter,
    radio_channel_of,
)
from .adapters.baselines import BangBangAdapter, LinearPAdapter
from .adapters.heating_power_adapter import HeatingPowerAdapter
from .adapters.indirect_trv import (
    BOSCH_PARAMS,
    SONOFF_TRVZB_PARAMS,
    TADO_PARAMS,
    TUYA_PARAMS,
    IndirectTrvAdapter,
)
from .adapters.mpc_adapter import MpcAdapter
from .adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from .adapters.oracle import OBJECTIVES, IdealOracleAdapter, Objective
from .adapters.passive_modes import (
    AggressiveCalibrationAdapter,
    DefaultCalibrationAdapter,
    NoCalibrationAdapter,
)
from .adapters.pid_adapter import PidAdapter
from .adapters.tpi_adapter import TpiAdapter
from .bootstrap import ClusteredBootstrap
from .cell_cache import DEFAULT_CACHE_DIR, CellCache, cache_from_env, code_fingerprint
from .edge_cases import EdgeCase
from .input_stage import RoomTemperatureInput
from .metrics import MetricValues, TimeSeries, compute_metrics
from .multi_trv_plant import TRV_LAYOUTS
from .plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P30,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P70,
    PROFILE_MEASURED_P90,
    PROFILE_UNDERFLOOR,
    PlantParams,
    PlantState,
    RoomLosses,
    TwoStatePlant,
    holding_state,
    state_at_valve,
)
from .reporter import (
    DAILY_COUNTS,
    ScenarioResult,
    ScoredResult,
    average_over_seeds,
    render_daily_counts,
    render_headline,
    render_per_scenario,
    render_plant_sweep,
    render_score_matrix,
    score_grids,
    score_results,
)
from .rooms import (
    EXCLUDED,
    FITTED_ROOMS,
    GATE_ROOMS,
    HOLDOUT,
    TRAIN,
    never_trained_holdout_rooms,
    rooms_of,
    valve_of,
)
from .scenarios import (
    ALL_SCENARIOS,
    ScenarioConfig,
    draws_events,
    realised,
    runs_in_every_room,
    scores_settling,
)
from .scoring import PROFILES, UserProfile
from .sensor import REALISTIC_SENSOR_PARAMS, Sensor, trv_sensor_reading

ADAPTER_FACTORIES: dict[str, Callable[[], ControllerAdapter]] = {
    "mpc": MpcAdapter,
    # MPC v2 as it ships on AUTO: the Medium room model and one controller
    # state per target bucket.
    "mpc_v2": MpcV2ProductionAdapter,
    "mpc_v2+flow_temperature": lambda: MpcV2ProductionAdapter(
        configure_flow_temperature=True
    ),
    # MPC v2 with a flow temperature sensor.
    "mpc_v2+flow_sensor": lambda: MpcV2ProductionAdapter(flow_sensor=True),
    # MPC v2 on the Large room size, which the documentation recommends for
    # underfloor heating.
    "mpc_v2+large_room": lambda: MpcV2ProductionAdapter(
        preset=MpcV2PlantPreset.LARGE_ROOM
    ),
    "tpi": TpiAdapter,
    "pid": PidAdapter,
    "heating_power": HeatingPowerAdapter,
    # BT's offset-family modes: no smart controller, TRV-internal P-loop only.
    "default": DefaultCalibrationAdapter,
    "aggressive": AggressiveCalibrationAdapter,
    "no_calibration": NoCalibrationAdapter,
    "bangbang": BangBangAdapter,
    "linear_p": LinearPAdapter,
    "ideal_oracle": IdealOracleAdapter,
    # Indirect-TRV variants wrap an inner controller behind the TRV's
    # quantised setpoint / internal P-loop. The vendor-specific param
    # presets (TADO_PARAMS, BOSCH_PARAMS, TUYA_PARAMS, SONOFF_TRVZB_PARAMS)
    # live in adapters/indirect_trv.py.
    "pid+indirect_tado": lambda: IndirectTrvAdapter(PidAdapter(), TADO_PARAMS),
    "mpc+indirect_tado": lambda: IndirectTrvAdapter(MpcAdapter(), TADO_PARAMS),
    "mpc_v2+indirect_tado": lambda: MpcV2ProductionAdapter.behind_setpoint(TADO_PARAMS),
    "tpi+indirect_tado": lambda: IndirectTrvAdapter(TpiAdapter(), TADO_PARAMS),
    "heating_power+indirect_tado": lambda: IndirectTrvAdapter(
        HeatingPowerAdapter(), TADO_PARAMS
    ),
    # Bosch BTH-RA — wider hysteresis + command latency.
    "pid+indirect_bosch": lambda: IndirectTrvAdapter(PidAdapter(), BOSCH_PARAMS),
    "mpc+indirect_bosch": lambda: IndirectTrvAdapter(MpcAdapter(), BOSCH_PARAMS),
    "mpc_v2+indirect_bosch": lambda: MpcV2ProductionAdapter.behind_setpoint(
        BOSCH_PARAMS
    ),
    "tpi+indirect_bosch": lambda: IndirectTrvAdapter(TpiAdapter(), BOSCH_PARAMS),
    "heating_power+indirect_bosch": lambda: IndirectTrvAdapter(
        HeatingPowerAdapter(), BOSCH_PARAMS
    ),
    # Tuya TS0601 family — 1 K setpoint quantisation.
    "pid+indirect_tuya": lambda: IndirectTrvAdapter(PidAdapter(), TUYA_PARAMS),
    "mpc+indirect_tuya": lambda: IndirectTrvAdapter(MpcAdapter(), TUYA_PARAMS),
    "mpc_v2+indirect_tuya": lambda: MpcV2ProductionAdapter.behind_setpoint(TUYA_PARAMS),
    "tpi+indirect_tuya": lambda: IndirectTrvAdapter(TpiAdapter(), TUYA_PARAMS),
    "heating_power+indirect_tuya": lambda: IndirectTrvAdapter(
        HeatingPowerAdapter(), TUYA_PARAMS
    ),
    # Sonoff TRVZB offset-mode (post-FW 1.3).
    "pid+indirect_sonoff": lambda: IndirectTrvAdapter(
        PidAdapter(), SONOFF_TRVZB_PARAMS
    ),
    "mpc+indirect_sonoff": lambda: IndirectTrvAdapter(
        MpcAdapter(), SONOFF_TRVZB_PARAMS
    ),
    "mpc_v2+indirect_sonoff": lambda: MpcV2ProductionAdapter.behind_setpoint(
        SONOFF_TRVZB_PARAMS
    ),
    "tpi+indirect_sonoff": lambda: IndirectTrvAdapter(
        TpiAdapter(), SONOFF_TRVZB_PARAMS
    ),
    "heating_power+indirect_sonoff": lambda: IndirectTrvAdapter(
        HeatingPowerAdapter(), SONOFF_TRVZB_PARAMS
    ),
}

#: The factories as the source registers them; the cache stores a label's
#: runs only while the label still maps to its registered factory.
_REGISTERED_FACTORIES = dict(ADAPTER_FACTORIES)

PLANT_PROFILES: dict[str, PlantParams] = {
    "measured_p10": PROFILE_MEASURED_P10,
    "measured_p30": PROFILE_MEASURED_P30,
    "measured_p50": PROFILE_MEASURED_P50,
    "measured_p70": PROFILE_MEASURED_P70,
    "measured_p90": PROFILE_MEASURED_P90,
    "underfloor": PROFILE_UNDERFLOOR,
}

#: The rooms fitted to measured data, from the fastest fifth to the
#: slowest. They rank the controllers; every other plant assumes part of
#: its physics and ranks nothing on its own.
MEASURED_ROOMS: tuple[str, ...] = (
    "measured_p10",
    "measured_p30",
    "measured_p50",
    "measured_p70",
    "measured_p90",
)


#: The fitted rooms on either side of the split, by plant name. The
#: excluded rooms never run (see ``rooms.py``).
FITTED_PLANTS: dict[str, PlantParams] = {
    room.name: room.plant for room in FITTED_ROOMS if room.room_set is not EXCLUDED
}

#: The room sets ``--rooms`` names. ``train`` ranks the controllers and may
#: be tuned against; ``holdout`` only confirms a change decided on
#: ``train`` after the present split; ``holdout-clean`` leaves out the
#: holdout rooms an earlier split trained on, and confirms a change decided
#: before it; ``gate`` is the regression gate's subset of ``train``;
#: ``quintiles`` are the five named measured rooms.
ROOM_SETS: dict[str, tuple[str, ...]] = {
    "train": tuple(room.name for room in rooms_of(TRAIN)),
    "holdout": tuple(room.name for room in rooms_of(HOLDOUT)),
    "holdout-clean": tuple(room.name for room in never_trained_holdout_rooms()),
    "gate": tuple(room.name for room in GATE_ROOMS),
    "quintiles": MEASURED_ROOMS,
}

#: The room set of a run that names none.
DEFAULT_ROOM_SET = "train"

#: The first realisation of sensor noise and random events each room set
#: runs; seed ``k`` of a run is realisation ``base + k``. The holdout rooms
#: start above any seed count a run accepts (:data:`MAX_SEEDS`), so a
#: holdout run never replays a realisation a training run has seen.
REALISATION_BASE: dict[str, int] = {
    "train": 0,
    "holdout": 1000,
    "holdout-clean": 1000,
    "gate": 0,
    "quintiles": 0,
}

#: The most seeds a run takes: the realisations below the holdout rooms'.
MAX_SEEDS = REALISATION_BASE["holdout"]

_HOLDOUT_ROOMS = frozenset(ROOM_SETS["holdout"])


def realisation_base(room: str | None, room_set: str) -> int:
    """Return the first realisation ``room`` runs in a run over ``room_set``.

    A holdout room runs the holdout rooms' realisations whichever way it
    was selected; every other room runs its set's.
    """
    if room in _HOLDOUT_ROOMS:
        return REALISATION_BASE["holdout"]
    return REALISATION_BASE[room_set]


#: The home of each fitted room, the cluster the bootstrap draws.
ROOM_HOMES: dict[str, int] = {room.name: room.home for room in FITTED_ROOMS}

#: The label of the block that runs the scenarios on their own plants.
OWN_PLANTS = "own plants (assumed)"

#: What a report on the scenarios on their own plants reminds its reader of.
OWN_PLANTS_NOTE = (
    "Each of these scenarios runs once, on a plant of its own with assumed "
    "physics; they rank nothing and stay out of the headline."
)

#: The layouts ``--multi-trv`` splits each room's radiator by.
MULTI_TRV_LAYOUTS: tuple[str, ...] = tuple(TRV_LAYOUTS)

#: What a report on a multi-TRV layout reminds its reader of.
MULTI_TRV_NOTE = (
    "The room and its radiator are the fitted room's; how the radiator is "
    "split over three TRVs is assumed. Each TRV gets the controller's "
    "command; the reference commands each TRV on its own."
)


def multi_trv_label(room: str, layout: str) -> str:
    """Return the label of a room's block under a multi-TRV layout."""
    return f"{room} [multi-TRV {layout}]"


#: How a report names each room set.
ROOM_SET_TITLES: dict[str, str] = {
    "train": "training rooms",
    "holdout": "holdout rooms",
    "holdout-clean": "holdout rooms no split has trained on",
    "gate": "gate rooms",
    "quintiles": "measured quintile rooms",
}

#: What a report on the holdout rooms reminds its reader of.
HOLDOUT_RULE = (
    "Holdout rooms confirm a change decided on the training rooms after "
    "the present split; a change decided before it is confirmed by "
    "--rooms holdout-clean, and a change tuned against them is no longer "
    "confirmed by them."
)


def plant_named(name: str) -> PlantParams:
    """Return the plant of a named profile or of a fitted room."""
    return PLANT_PROFILES[name] if name in PLANT_PROFILES else FITTED_PLANTS[name]


def is_measured(plant_name: str) -> bool:
    """Return whether ``plant_name`` is a room fitted to measured data."""
    return plant_name in MEASURED_ROOMS or plant_name in FITTED_PLANTS


def flow_temperature_at(scenario: ScenarioConfig, t: float) -> float | None:
    """Return the flow temperature reaching the radiators at ``t``, in °C.

    ``None`` when the scenario keeps the plant's own ``T_water``.
    """
    if scenario.flow_temperature_schedule is None:
        return None
    return scenario.flow_temperature_schedule(t)


def heat_delivered_at(scenario: ScenarioConfig, t: float) -> bool:
    """Return whether heating water reaches the radiators at ``t``.

    ``True`` when the scenario schedules no heat delivery pause.
    """
    if scenario.heat_delivery_schedule is None:
        return True
    return scenario.heat_delivery_schedule(t)


def held_room_temperature(scenario: ScenarioConfig) -> float:
    """Return the temperature the room has been held at when ``scenario`` starts."""
    if scenario.initial_room_temperature is not None:
        return scenario.initial_room_temperature
    return scenario.setpoint_schedule(0.0)


def starts_holding(scenario: ScenarioConfig) -> bool:
    """Return whether the controller starts as one that has held the room.

    It has when the scenario names no ``initial_room_temperature``: the
    room then starts at the initial setpoint. A scenario that names one
    starts the controller cold, also where it names the setpoint itself;
    a scenario author omits the field to get the day of holding.
    """
    return scenario.initial_room_temperature is None


def holding_start(
    scenario: ScenarioConfig, plant: PlantParams
) -> tuple[PlantState, float]:
    """Return the steady state ``scenario`` starts from in ``plant``, and its valve.

    The room sits at :func:`held_room_temperature` under the scenario's
    initial outdoor temperature, flow temperature and sun, the wall at
    rest and the radiator where the returned valve fraction keeps it. A
    plant that cannot hold that temperature starts where its fully open
    valve leaves the room.
    """
    T_outdoor, flow_temperature, Q_solar = _initial_inputs(scenario)
    return holding_state(
        plant,
        held_room_temperature(scenario),
        T_outdoor,
        flow_temperature=flow_temperature,
        Q_K_per_min=Q_solar,
    )


def _initial_inputs(scenario: ScenarioConfig) -> tuple[float, float | None, float]:
    """Return the scenario's outdoor temperature, flow temperature and sun at the start.

    The sun as the heat it adds to the room, in K/min.
    """
    Q_solar = (
        scenario.solar_intensity_schedule(0.0) * scenario.solar_max_K_per_min
        if scenario.solar_intensity_schedule is not None
        else 0.0
    )
    return (scenario.outdoor_schedule(0.0), flow_temperature_at(scenario, 0.0), Q_solar)


class PlantFacade(Protocol):
    """Minimal plant interface ``_drive_adapter`` works against.

    The benchmark drives both single-TRV (``TwoStatePlant``) and
    multi-TRV (``MultiTrvPlant``) simulators through the same loop. The
    facade adapts each plant's native shape (scalar valve vs. vector
    valves) to the loop's uniform "apply one valve_percent, see one room and
    one radiator temperature" view.
    """

    @property
    def T_room(self) -> float:
        """Current room air temperature, in °C."""
        ...

    @property
    def T_rad(self) -> float:
        """Single-radiator view of the plant (mean over radiators if multi-TRV), in °C."""
        ...

    @property
    def heat_to_room_K_per_min(self) -> float:
        """Heat all radiators currently deliver to the room, in room-K/min."""
        ...

    @property
    def actuators(self) -> Sequence[Actuator]:
        """The simulated valves, one per TRV, which hold their last position.

        Empty for a plant that models no valve.
        """
        ...

    def apply(
        self,
        dt_s: float,
        valve_percent: float,
        T_outdoor: float,
        Q_K_per_min: float,
        flow_temperature: float | None,
        heat_delivered: bool,
        valve_percent_per_trv: Sequence[float] | None = None,
    ) -> None:
        """Step the plant forward by ``dt_s`` seconds under the given valve, outdoor and heat-source inputs.

        ``valve_percent_per_trv`` gives each TRV of a group its own command
        in place of ``valve_percent``.
        """
        ...


class _SingleTrvFacade:
    """Wrap :class:`TwoStatePlant` for the shared drive loop."""

    def __init__(self, plant: TwoStatePlant, actuator: Actuator) -> None:
        self._plant = plant
        self._actuator = actuator

    @property
    def plant(self) -> TwoStatePlant:
        """The simulated room and radiator, for a reference that reads them."""
        return self._plant

    @property
    def actuators(self) -> tuple[Actuator]:
        """The simulated valve, for a reference that reads it."""
        return (self._actuator,)

    @property
    def T_room(self) -> float:
        return self._plant.state.T_room

    @property
    def T_rad(self) -> float:
        return self._plant.state.T_rad

    @property
    def heat_to_room_K_per_min(self) -> float:
        return self._plant.heat_to_room_K_per_min

    def apply(
        self,
        dt_s: float,
        valve_percent: float,
        T_outdoor: float,
        Q_K_per_min: float,
        flow_temperature: float | None,
        heat_delivered: bool,
        valve_percent_per_trv: Sequence[float] | None = None,
    ) -> None:
        if valve_percent_per_trv is not None:
            raise ValueError("a single-TRV plant takes one valve command")
        u = self._actuator.apply(valve_percent)
        self._plant.step(
            dt_s,
            u,
            T_outdoor,
            Q_K_per_min=Q_K_per_min,
            flow_temperature=flow_temperature,
            heat_delivered=heat_delivered,
        )


def start_holding(
    scenario: ScenarioConfig, plant: PlantParams
) -> tuple[_SingleTrvFacade, float]:
    """Return the plant and actuator at :func:`holding_start`, and the holding command.

    The actuator has been sitting at the command that holds the room, which
    its hysteresis remembers, and the pipe has carried its flow. It is the
    scenario's valve where the scenario names one, else the fitted room's
    (``rooms.valve_of``), else a linear valve.
    """
    initial_state, holding_u = holding_start(scenario, plant)
    actuator = Actuator(scenario.actuator_params or valve_of(plant) or ActuatorParams())
    holding_valve_percent = actuator.command_for_flow(holding_u)
    delivered = actuator.hold(holding_valve_percent)
    if not math.isclose(delivered, holding_u, rel_tol=1e-9, abs_tol=1e-12):
        # Below its deadband the valve gives no flow: it holds the nearer
        # of shut and its least opening, and the room starts where that
        # flow keeps it.
        least, _ = least_opening(actuator)
        opened = actuator.hold(least)
        if abs(opened - holding_u) < abs(delivered - holding_u):
            holding_valve_percent, delivered = least, opened
        else:
            actuator.hold(holding_valve_percent)
        initial_state = state_at_valve(plant, delivered, *_initial_inputs(scenario))
        holding_u = delivered
    simulated = TwoStatePlant(plant, initial_state, initial_u=holding_u)
    return _SingleTrvFacade(simulated, actuator), holding_valve_percent


#: How long every controller holds the room before a scenario starts, in
#: seconds. A whole day keeps the controller's time of day on the
#: scenario's.
HOLDING_DAY_S = 24 * 3600.0

BENCH_TRV = "climate.bench_trv"


def _holding_steps(step_s: float) -> int | None:
    """Return how many ``step_s`` steps make the day of holding, or ``None``.

    ``None`` where no whole number of steps does, which includes a step
    that is not finite or too small to count the day in. Only a whole
    number lets the scenario start on the controller's clock where its day
    of holding ended.
    """
    if not math.isfinite(step_s) or step_s <= 0.0:
        return None
    quotient = HOLDING_DAY_S / step_s
    if not math.isfinite(quotient):
        return None
    steps = round(quotient)
    if steps >= 1 and math.isclose(steps * step_s, HOLDING_DAY_S, abs_tol=1e-6):
        return steps
    return None


def _divides_the_holding_day(step_s: float) -> bool:
    """Return whether a whole number of ``step_s`` steps makes the day of holding."""
    return _holding_steps(step_s) is not None


def _held_inputs(scenario: ScenarioConfig) -> ScenarioConfig:
    """Return ``scenario`` with every input held at its value at the start.

    The sensor keeps its noise and resolution, without the dropout, drift
    and calibration error the scenario gives it: a scenario's sensor fault
    starts with the scenario, on a room held at the true setpoint. No
    window opens, the heat source never stops, and an extra disturbance
    keeps its value at the start: a door that opens during the scenario is
    shut while the room is held.
    """

    def _held(
        schedule: Callable[[float], float] | None,
    ) -> Callable[[float], float] | None:
        return None if schedule is None else schedules.constant(schedule(0.0))

    sensor = scenario.sensor_params or REALISTIC_SENSOR_PARAMS
    return replace(
        scenario,
        setpoint_schedule=schedules.constant(scenario.setpoint_schedule(0.0)),
        outdoor_schedule=schedules.constant(scenario.outdoor_schedule(0.0)),
        solar_intensity_schedule=_held(scenario.solar_intensity_schedule),
        controller_solar_schedule=_held(scenario.controller_solar_schedule),
        flow_temperature_schedule=_held(scenario.flow_temperature_schedule),
        extra_disturbance_schedule=_held(scenario.extra_disturbance_schedule),
        window_open_schedule=None,
        heat_delivery_schedule=None,
        sensor_params=replace(
            sensor,
            dropout_from_t_s=0.0,
            dropout_until_t_s=-1.0,
            drift_K_per_h=0.0,
            bias_K=0.0,
        ),
        controller_restart_t_s=None,
    )


def observes_the_run(adapter: ControllerAdapter) -> bool:
    """Return whether ``adapter`` reads the simulation itself, as the oracle does.

    Such a reference keeps no history, so it needs no day of holding.
    """
    return callable(getattr(adapter, "observe_run", None))


#: Starts a plant in the steady state that holds a scenario's first
#: setpoint, as :func:`start_holding` does, and returns the plant and the
#: command that holds it.
StartHolding = Callable[[ScenarioConfig], tuple[PlantFacade, float]]


def _hold_the_day_before(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    plant: PlantParams,
    step_s: float,
    learned_sensor: bool,
) -> float:
    """Let ``adapter`` hold ``plant`` for :data:`HOLDING_DAY_S` before ``scenario``.

    :func:`hold_a_day` on the single-TRV plant.
    """
    return hold_a_day(
        adapter,
        scenario,
        lambda held: start_holding(held, plant),
        plant.T_water,
        step_s,
        learned_sensor,
    )


def hold_a_day(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    start: StartHolding,
    nominal_flow_temperature: float,
    step_s: float,
    learned_sensor: bool,
) -> float:
    """Let ``adapter`` hold the room for :data:`HOLDING_DAY_S` before ``scenario``.

    The controller starts from the steady state ``start`` gives, with the
    holding valve handed over, and holds the room under the scenario's
    first inputs, so
    whatever it estimates, integrates or learns while holding has settled
    when the scenario starts. Nothing of this day is scored, and the
    scenario starts its plant afresh from the same steady state: every
    controller and the reference start from one room, so the reference
    bounds every candidate. A controller whose own equilibrium lies off the
    setpoint drifts there during the run.

    Returns how far the room is from the setpoint when the day ends, in K:
    the offset the controller's own equilibrium has after a day.

    Raises
    ------
    ValueError
        If ``step_s`` does not divide the day of holding.
    """
    steps = _holding_steps(step_s)
    if steps is None:
        raise ValueError(f"step_s must divide the day of holding, got {step_s}")
    held = _held_inputs(scenario)
    facade, holding_valve_percent = start(held)
    _drive_adapter(
        adapter,
        facade,
        held,
        step_s,
        # The last of the day's steps starts one step before its end. The
        # count, not the day's length, sets it: a step a rounding error
        # longer than a whole part of the day would lose the last one.
        (steps - 1) * step_s,
        handle_controller_restart=False,
        learned_sensor=learned_sensor,
        nominal_flow_temperature=nominal_flow_temperature,
        holding_valve_percent=holding_valve_percent,
    )
    return facade.T_room - held.setpoint_schedule(0.0)


def _drive_adapter(
    adapter: ControllerAdapter,
    facade: PlantFacade,
    scenario: ScenarioConfig,
    step_s: float,
    duration_s: float,
    handle_controller_restart: bool,
    learned_sensor: bool = False,
    nominal_flow_temperature: float | None = None,
    holding_valve_percent: float = 0.0,
    start_adapter: bool = True,
    clock_offset_s: float = 0.0,
) -> TimeSeries:
    """Drive an adapter through one scenario, returning the recorded series.

    Shared between :func:`run_scenario` and the multi-TRV runner — the
    only difference between the two is *how* the valve command reaches
    the plant, which the facade encapsulates. With ``learned_sensor`` an
    adapter that offers ``adopt_sensor`` is handed the room sensor's
    parameters before the first step. ``nominal_flow_temperature`` is the
    simulated plant's ``T_water``, which the context reports as the nominal
    flow temperature.

    ``holding_valve_percent`` is the command that has held the room before
    the run. The first step reports it as the previous valve, and where
    the scenario :func:`starts_holding`, an adapter that offers
    ``adopt_holding_valve`` is handed it before the first step, so it
    starts as one that has been holding the room.

    ``start_adapter=False`` continues an adapter a previous call started,
    without resetting it or handing it anything. ``clock_offset_s`` is
    added to the time the adapter is told, so it continues its own clock
    where that call left it; the schedules, the sensor and the recorded
    series keep the scenario's time.
    """
    sensor_params = scenario.sensor_params or REALISTIC_SENSOR_PARAMS
    # Derive a stable per-scenario seed so sensor noise/jitter is
    # decorrelated across scenarios while staying fully reproducible.
    # ``zlib.crc32`` is used over the built-in ``hash`` because the latter
    # is salted per process (PYTHONHASHSEED) and would break determinism.
    seed_key = (
        scenario.name
        if scenario.noise_seed == 0
        else f"{scenario.name}#{scenario.noise_seed}"
    )
    sensor = Sensor(sensor_params, seed=zlib.crc32(seed_key.encode()))
    room_input = RoomTemperatureInput()
    if start_adapter:
        adapter.reset()
        if learned_sensor:
            # A controller that learns the sensor then starts as one that
            # has watched it for days; the others have nothing to adopt.
            adopt = getattr(adapter, "adopt_sensor", None)
            if callable(adopt):
                adopt(sensor_params)
        if starts_holding(scenario):
            adopt_holding = getattr(adapter, "adopt_holding_valve", None)
            if callable(adopt_holding):
                adopt_holding(holding_valve_percent)
        observe = getattr(adapter, "observe_run", None)
        if callable(observe):
            observe(facade, scenario, step_s)

    t_s_list: list[float] = []
    T_room_list: list[float] = []
    T_setpoint_list: list[float] = []
    valve_percent_list: list[float] = []
    per_trv_list: list[tuple[float, ...] | None] = []
    held_list: list[tuple[float, ...]] = []
    radio_list: list[tuple[float, ...] | None] = []
    radio_channel = radio_channel_of(adapter)
    last_radio_command: tuple[float, ...] | None = None
    window_open_list: list[bool] = []
    heat_to_room_list: list[float] = []
    anomalies_list: list[tuple[str, ...]] = []

    anomaly_tracker = AnomalyEvidenceTracker() if scenario.anomaly_detection else None
    anomaly_state = AnomalyState()
    heat_loss_tracker = HeatLossTracker()
    learning_held = False
    contact_recovery = ContactRecovery()
    last_cycle_t: float | None = None
    followup_due_t: float | None = None

    t = 0.0
    last_valve_percent = holding_valve_percent
    restart_fired = False
    # What the previous step showed; a change in any of them is an event
    # that requests a control cycle.
    seen: tuple[int, float | None, float, bool] | None = None
    next_tick_t = 0.0

    while t <= duration_s + 1e-6:
        if (
            handle_controller_restart
            and scenario.controller_restart_t_s is not None
            and not restart_fired
            and t >= scenario.controller_restart_t_s
        ):
            # Simulate an HA restart: snapshot persistent state, drop
            # the in-RAM controller, rehydrate from storage. Adapters
            # without export_state get a true cold-start reset.
            stored: dict[str, Any] | None = None
            export = getattr(adapter, "export_state", None)
            if callable(export):
                # Let a genuinely broken export_state surface rather than
                # silently cold-starting; a non-dict return is still
                # tolerated (treated as no persisted state).
                candidate = export()
                if isinstance(candidate, dict):
                    stored = candidate
            adapter.reset(prior=stored)
            room_input.reset()
            seen = None
            restart_fired = True
            if contact_recovery.holds_learning(t):
                contact_recovery = recovery_after_restart(t)
            last_cycle_t = None
            if anomaly_tracker is not None:
                # The store keeps the learned heating shortfall; the
                # kernel's anomaly state and the rest of the tracker,
                # the disturbance baseline with it, live in RAM only.
                stored_shortfall = anomaly_tracker.heating_shortfall
                anomaly_tracker = AnomalyEvidenceTracker()
                anomaly_tracker.restore_heating_shortfall(stored_shortfall)
                anomaly_state = AnomalyState()
                # The store keeps the learned heat loss, not the idle
                # stretch the tracker was following.
                heat_loss_tracker.abort_cycle()
                learning_held = False
                followup_due_t = None

        target = scenario.setpoint_schedule(t)
        T_outdoor = scenario.outdoor_schedule(t)
        window_open = (
            scenario.window_open_schedule(t)
            if scenario.window_open_schedule is not None
            else False
        )
        controller_window_open = (
            window_open if scenario.controller_sees_window else False
        )
        contact_recovery = contact_recovery_step(
            contact_recovery,
            ContactReading(
                reported_open=controller_window_open,
                confirmed_open=controller_window_open,
            ),
            t,
        )
        airing_holds_learning = contact_recovery.holds_learning(t)
        solar_intensity = (
            scenario.solar_intensity_schedule(t)
            if scenario.solar_intensity_schedule is not None
            else 0.0
        )
        controller_solar = (
            scenario.controller_solar_schedule(t)
            if scenario.controller_solar_schedule is not None
            else solar_intensity
        )
        flow_temperature = flow_temperature_at(scenario, t)
        heat_delivered = heat_delivered_at(scenario, t)
        # On dropout the sensor returns None and the input stage holds its
        # last committed value rather than handing over the plant truth.
        room_input.update(t, sensor.read(t, facade.T_room))
        trv_report = trv_sensor_reading(
            facade.T_room, facade.T_rad, scenario.trv_sensor_rad_fraction
        )
        # Before the first committed reading BT controls on the TRV's own
        # temperature, as its sensor-fallback rung does.
        T_measured = room_input.room_temperature
        if T_measured is None:
            T_measured = trv_report
        now_seen = (room_input.commits, trv_report, target, controller_window_open)
        control_event = now_seen != seen
        seen = now_seen
        if followup_due_t is not None and t >= followup_due_t - 1e-6:
            control_event = True
            followup_due_t = None
        control_tick = t >= next_tick_t
        if control_tick:
            next_tick_t += CONTROL_TICK_S

        # The anomaly region decides before the controller runs, as the
        # kernel does: a finding holds learning on the cycle it begins.
        if anomaly_tracker is not None and (control_event or control_tick):
            reported_outdoor = round(T_outdoor, 2)
            room_evidence = read_room_evidence(
                anomaly_tracker,
                instance_name=BENCH_TRV,
                now_monotonic=t,
                room_temperature=T_measured,
                room_temperature_filtered=room_input.room_temperature_filtered,
                outdoor_temperature=reported_outdoor,
                temperature_slope=room_input.temperature_slope_K_per_min,
                heat_loss_rate=heat_loss_tracker.heat_loss_rate,
                cooling_time_constant_minutes=(
                    heat_loss_tracker.cooling_time_constant_minutes
                ),
                trv_raw_temperatures={BENCH_TRV: trv_report},
                contact_open=controller_window_open,
            )
            snap = WorldSnapshot(
                now=datetime.fromtimestamp(t, tz=UTC),
                now_monotonic=t,
                heat_target_temperature=target,
                hvac_mode=HvacMode.HEAT,
                room_temperature=T_measured,
                room_temperature_filtered=room_input.room_temperature_filtered,
                temperature_slope=room_input.temperature_slope_K_per_min,
                outdoor_temperature=reported_outdoor,
                window_open=controller_window_open,
                is_day=controller_solar > 0.0,
                solar_intensity=controller_solar,
                trvs={
                    BENCH_TRV: TrvReported(
                        entity_id=BENCH_TRV,
                        hvac_mode=HvacMode.HEAT,
                        current_temperature=trv_report,
                        setpoint=target,
                        raw_temperature=trv_report,
                        raw_temperature_slope_kelvin_per_min=(
                            room_evidence.trv_slopes[BENCH_TRV]
                        ),
                        raw_temperature_drop_kelvin=room_evidence.trv_drops[BENCH_TRV],
                        valve_percent=last_valve_percent,
                    )
                },
                thermal_evidence=room_evidence.thermal,
            )
            heating_blocked_by = HeatingBlock.WINDOW if controller_window_open else None
            anomaly_state = anomaly_step(
                anomaly_state,
                snap,
                control_mode=ControlMode.OPTIMAL,
                heating_blocked_by=heating_blocked_by,
                contact_open=controller_window_open,
                addressed_trvs=(BENCH_TRV,),
            )
            gating = anomaly_gating_codes(anomaly_state, t)
            learning_held = bool(gating)
            anomaly_tracker.commit_cycle(
                snap,
                anomaly_state,
                anomaly_detection=True,
                control_mode=ControlMode.OPTIMAL,
                learning_held=learning_held or airing_holds_learning,
                heating_blocked_by=heating_blocked_by,
                contact_open=controller_window_open,
                addressed_trvs=(BENCH_TRV,),
            )
            if room_input.room_temperature is not None:
                heat_loss_tracker.update(
                    room_input.room_temperature,
                    HVACAction.HEATING if last_valve_percent > 0.0 else HVACAction.IDLE,
                    snap.now,
                    learning_paused=learning_held or airing_holds_learning,
                    outdoor_temperature=reported_outdoor,
                )
            followup_due_t = anomaly_next_evaluation_monotonic(
                anomaly_state,
                room_time_constant_minutes=anomaly_tracker.room_time_constant_minutes(
                    t
                ),
            )

        suspected_window_active = (
            scenario.anomaly_suppression
            and anomaly_state.rapid_loss.is_gating(t, 3600.0)
        )
        effective_window_open = controller_window_open or suspected_window_active

        ctx = BenchmarkContext(
            t=t + clock_offset_s,
            dt=step_s,
            target_temperature=target,
            room_temperature=T_measured,
            raw_room_temperature=facade.T_room,
            trv_temperature=trv_report,
            outdoor_temperature=T_outdoor,
            window_open=effective_window_open,
            solar_intensity=controller_solar,
            last_valve_percent=last_valve_percent,
            sensor_calibration_error_K=sensor.observed_calibration_error_K,
            room_temperature_filtered=room_input.room_temperature_filtered,
            temperature_slope_K_per_min=room_input.temperature_slope_K_per_min,
            trv_internal_temperature=trv_sensor_reading(
                facade.T_room,
                facade.T_rad,
                scenario.trv_sensor_rad_fraction,
                resolution_K=0.0,
            ),
            control_event=control_event,
            control_tick=control_tick,
            flow_temperature=(
                nominal_flow_temperature
                if flow_temperature is None
                else flow_temperature
            ),
            nominal_flow_temperature=nominal_flow_temperature,
            heat_delivered=heat_delivered,
            learning_paused=learning_held,
            learning_interval_held=(
                learning_held
                or airing_holds_learning
                or (
                    last_cycle_t is not None
                    and contact_recovery.holds_learning(last_cycle_t)
                )
            ),
            room_from_trv=room_input.room_temperature is None,
        )

        out = adapter.step(ctx)
        if control_event or control_tick:
            last_cycle_t = t
        # Better Thermostat turns every TRV off while a window is open,
        # whatever the calibration mode: the kernel's window region decides
        # that above the controller. The controller still runs and sees the
        # open window, but the plant gets a closed valve.
        raw_valve_percent = (
            0.0
            if controller_window_open or out.valve_percent is None
            else out.valve_percent
        )
        if isinstance(adapter, ControlCycleGate):
            # BT writes a direct-valve command as a whole percent.
            raw_valve_percent = float(round(raw_valve_percent))

        if anomaly_tracker is not None and (control_event or control_tick):
            # The observer's step is recorded after the plan, for the
            # next cycle's evidence.
            if "normalised_innovation" in out.diagnostics:
                tau_room_min = max(float(out.diagnostics["tau_room_min"]), 1.0)
                anomaly_tracker.record_mpc_v2_diagnostics(
                    now_monotonic=t,
                    room_temperature_hat=float(out.diagnostics["T_room_hat"]),
                    radiator_temperature_hat=float(out.diagnostics["T_rad_hat"]),
                    disturbance_kelvin_per_min=float(
                        out.diagnostics["D_hat_K_per_min"]
                    ),
                    disturbance_at_bound=bool(out.diagnostics["disturbance_at_bound"]),
                    normalised_innovation=float(
                        out.diagnostics["normalised_innovation"]
                    ),
                    room_time_constant_minutes=float(out.diagnostics["tau_room_min"]),
                    k_rad_room_per_min=float(out.diagnostics["coupling_rad_room"])
                    / tau_room_min,
                    k_loss_per_min=1.0 / tau_room_min,
                    learning_held=learning_held,
                    airing_holds_learning=airing_holds_learning,
                    commanded_valve_percent=raw_valve_percent,
                    room_temperature=T_measured,
                    contact_open=controller_window_open,
                )
        valve_percent = 0.0 if suspected_window_active else raw_valve_percent
        per_trv = out.valve_percent_per_trv
        if per_trv is not None:
            # A reference that commands each TRV of a group on its own is
            # recorded with the mean of its commands.
            per_trv = [
                0.0 if controller_window_open or suspected_window_active else v
                for v in per_trv
            ]
            valve_percent = sum(per_trv) / len(per_trv)
        last_valve_percent = valve_percent
        if radio_channel == "valve":
            # BT sends each TRV its own whole-percent command.
            last_radio_command = tuple(
                float(round(v))
                for v in (per_trv if per_trv is not None else [valve_percent])
            )
        elif radio_channel == "setpoint" and out.sent_setpoint is not None:
            last_radio_command = (out.sent_setpoint,)

        t_s_list.append(t)
        T_room_list.append(facade.T_room)
        T_setpoint_list.append(target)
        valve_percent_list.append(valve_percent)
        per_trv_list.append(None if per_trv is None else tuple(per_trv))
        window_open_list.append(window_open)
        heat_to_room_list.append(facade.heat_to_room_K_per_min)
        if anomaly_tracker is not None:
            room_codes, trv_codes = anomaly_visible_codes(anomaly_state)
            combined_codes = {code.value for code in room_codes}
            for codes in trv_codes.values():
                combined_codes.update(code.value for code in codes)
            anomalies_list.append(tuple(sorted(combined_codes)))

        floor_percent = (
            scenario.valve_floor_percent(t)
            if callable(scenario.valve_floor_percent)
            else float(scenario.valve_floor_percent)
        )
        plant_valve_percent = max(valve_percent, floor_percent)
        Q_solar = solar_intensity * scenario.solar_max_K_per_min
        Q_window = -scenario.window_loss_K_per_min if window_open else 0.0
        Q_extra = (
            scenario.extra_disturbance_schedule(t)
            if scenario.extra_disturbance_schedule is not None
            else 0.0
        )
        facade.apply(
            step_s,
            plant_valve_percent,
            T_outdoor,
            Q_K_per_min=Q_solar + Q_window + Q_extra,
            flow_temperature=flow_temperature,
            heat_delivered=heat_delivered,
            valve_percent_per_trv=per_trv,
        )
        held = tuple(a.applied_percent for a in facade.actuators)
        if held:
            held_list.append(held)
        radio_list.append(last_radio_command)
        t += step_s

    return TimeSeries(
        t_s=t_s_list,
        T_room=T_room_list,
        T_setpoint=T_setpoint_list,
        valve_percent=valve_percent_list,
        heat_to_room_K_per_min=heat_to_room_list,
        window_open=window_open_list,
        valve_percent_per_trv=_rows_per_trv(valve_percent_list, per_trv_list),
        anomalies=anomalies_list if anomaly_tracker is not None else (),
        # A plant without valves records no position; its commands stand
        # for one.
        held_valve_percent_per_trv=held_list if len(held_list) == len(t_s_list) else [],
        radio_command_per_trv=_sent_throughout(radio_list),
    )


def _sent_throughout(
    commands: Sequence[tuple[float, ...] | None],
) -> list[tuple[float, ...]]:
    """Return what each TRV holds as sent at each sample, from BT's commands.

    ``None`` marks a sample before the first command, as while a window is
    open from the start; the TRV holds there what the first command then
    confirms, so it counts no write. A sample with one command where
    others hold one per TRV sent that command to every TRV. Empty where
    nothing was sent.
    """
    first = next((c for c in commands if c is not None), None)
    if first is None:
        return []
    n_trvs = max(len(c) for c in commands if c is not None)
    rows = [first if c is None else c for c in commands]
    return [row * n_trvs if len(row) == 1 else row for row in rows]


def _rows_per_trv(
    shared: Sequence[float], individual: Sequence[tuple[float, ...] | None]
) -> list[tuple[float, ...]]:
    """Return each step's command per TRV, or no rows for a run of shared commands.

    ``individual`` holds a step's commands where the TRVs got their own,
    else ``None``: every TRV then got the step's ``shared`` command.
    """
    n_trvs = next((len(row) for row in individual if row is not None), None)
    if n_trvs is None:
        return []
    return [
        (command,) * n_trvs if row is None else row
        for command, row in zip(shared, individual, strict=True)
    ]


def run_scenario(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    step_s: float = 30.0,
    plant_params: PlantParams | None = None,
    learned_sensor: bool = False,
) -> ScenarioResult:
    """Drive a controller through one scenario and return measured metrics.

    :func:`run_scenario_with_series` also returns the recorded time series.

    The plant starts from :func:`holding_start` and the actuator at the
    command that holds it there; the run lasts the scenario's duration in
    every plant. Where the scenario :func:`starts_holding`, the controller
    has held the room for :func:`_hold_the_day_before`, and the metrics
    record where that day left the room (``held_offset_K``); a cold start
    starts it fresh.

    Parameters
    ----------
    adapter:
        The controller-under-test wrapped in its benchmark adapter.
    scenario:
        Scenario configuration.
    step_s:
        Simulator step size in seconds.
    plant_params:
        Optional override for the scenario's plant — reuses one scenario
        across multiple plant profiles. When ``None`` the scenario's
        default plant is used.
    learned_sensor:
        Start a controller that learns the room sensor's reporting
        threshold with that threshold already learned, as it stands after
        days in service. ``False`` starts it cold, as on the day it is
        installed.

    Raises
    ------
    ValueError
        If ``step_s`` is not positive.
    """
    return run_scenario_with_series(
        adapter,
        scenario,
        step_s=step_s,
        plant_params=plant_params,
        learned_sensor=learned_sensor,
    )[0]


def run_scenario_with_series(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    step_s: float = 30.0,
    plant_params: PlantParams | None = None,
    learned_sensor: bool = False,
) -> tuple[ScenarioResult, TimeSeries]:
    """:func:`run_scenario` together with the time series the run recorded."""
    actual_plant = plant_params if plant_params is not None else scenario.plant
    # The scenario with the simulated plant, so whatever reads the plant from
    # the scenario reads the room that runs.
    effective_scenario = (
        scenario if plant_params is None else _replace_plant(scenario, actual_plant)
    )
    return run_from_holding_with_series(
        adapter,
        effective_scenario,
        lambda s: start_holding(s, actual_plant),
        nominal_flow_temperature=actual_plant.T_water,
        losses=actual_plant,
        step_s=step_s,
        learned_sensor=learned_sensor,
    )


def run_from_holding(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    start: StartHolding,
    *,
    nominal_flow_temperature: float,
    losses: RoomLosses,
    step_s: float = 30.0,
    learned_sensor: bool = False,
) -> ScenarioResult:
    """Drive a controller through one scenario on the plant ``start`` builds.

    :func:`run_scenario` for any plant: ``start`` returns the plant in the
    steady state that holds the scenario's first setpoint and the command
    that holds it. The day of holding before the scenario runs on a plant
    ``start`` builds afresh.

    Raises
    ------
    ValueError
        If ``step_s`` is not finite and positive, or the scenario starts
        with a day of holding that ``step_s`` does not divide.
    """
    return run_from_holding_with_series(
        adapter,
        scenario,
        start,
        nominal_flow_temperature=nominal_flow_temperature,
        losses=losses,
        step_s=step_s,
        learned_sensor=learned_sensor,
    )[0]


def run_from_holding_with_series(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    start: StartHolding,
    *,
    nominal_flow_temperature: float,
    losses: RoomLosses,
    step_s: float = 30.0,
    learned_sensor: bool = False,
) -> tuple[ScenarioResult, TimeSeries]:
    """:func:`run_from_holding` together with the time series the run recorded."""
    if not math.isfinite(step_s) or step_s <= 0.0:
        raise ValueError(f"step_s must be finite and > 0, got {step_s}")
    clock_offset_s = 0.0
    holds = starts_holding(scenario) and not observes_the_run(adapter)
    held_offset_K = 0.0
    if holds:
        steps = _holding_steps(step_s)
        if steps is None:
            raise ValueError(f"step_s must divide the day of holding, got {step_s}")
        held_offset_K = hold_a_day(
            adapter, scenario, start, nominal_flow_temperature, step_s, learned_sensor
        )
        # One step after the last call of the day of holding.
        clock_offset_s = steps * step_s
    facade, holding_valve_percent = start(scenario)
    series = _drive_adapter(
        adapter,
        facade,
        scenario,
        step_s,
        scenario.duration_minutes * 60.0,
        handle_controller_restart=True,
        learned_sensor=learned_sensor,
        nominal_flow_temperature=nominal_flow_temperature,
        holding_valve_percent=holding_valve_percent,
        start_adapter=not holds,
        clock_offset_s=clock_offset_s,
    )
    result = ScenarioResult(
        controller=adapter.name,
        scenario=scenario.name,
        metrics=replace(
            compute_metrics(
                series,
                scenario.transient_start_s,
                scores_settling(scenario),
                losses=losses,
            ),
            held_offset_K=held_offset_K,
        ),
    )
    return result, series


def _replace_plant(scenario: ScenarioConfig, plant: PlantParams) -> ScenarioConfig:
    """Return a copy of *scenario* with the plant attribute replaced."""
    return replace(scenario, plant=plant)


#: Factories for adapters that accept ``plant_params=`` and should
#: receive the override. Other registered factories either ignore the
#: override (e.g. the RLS-learning variants are meant to discover the
#: plant from data) or take no constructor arguments.
PLANT_AWARE_FACTORIES: dict[str, Callable[[PlantParams], ControllerAdapter]] = {
    "ideal_oracle": lambda plant: IdealOracleAdapter(plant_params=plant)
}


def _row_label(name: str) -> str:
    """Return the label a registered controller's results carry."""
    return ADAPTER_FACTORIES[name]().name


def _make_adapter(name: str, plant_override: PlantParams | None) -> ControllerAdapter:
    """Instantiate an adapter, threading plant params into model-aware adapters."""
    plant_aware_factory = PLANT_AWARE_FACTORIES.get(name)
    if plant_override is not None and plant_aware_factory is not None:
        return plant_aware_factory(plant_override)
    return ADAPTER_FACTORIES[name]()


#: The label of the oracle's runs.
ORACLE = "ideal_oracle"

#: The label of each reference run, by its objective; the ``tracking`` run,
#: the one without foresight, carries the oracle's own label.
ORACLE_RUNS: dict[Objective, str] = {
    objective: ORACLE if objective == "tracking" else f"{ORACLE}:{objective}"
    for objective in OBJECTIVES
}


def oracle_objective(label: str) -> Objective | None:
    """Return the objective of a reference run's label, or ``None`` for a candidate."""
    for objective, run_label in ORACLE_RUNS.items():
        if label == run_label:
            return objective
    return None


def reference_metrics(runs: Iterable[MetricValues]) -> MetricValues:
    """Return the reference a candidate is scored against, from the reference runs.

    Each comfort component takes the best value any reference run reached,
    which is the clairvoyant run that minimises it first; valve travel,
    energy and the diagnostics come from the first run, the one without
    foresight (see ``adapters/oracle.py``).
    """
    runs = list(runs)
    first = runs[0]
    return replace(
        first,
        discomfort_K_h=min(m.discomfort_K_h for m in runs),
        max_overshoot_K=min(m.max_overshoot_K for m in runs),
        settling_time_min=min(m.settling_time_min for m in runs),
        settling_error_K_h=min(m.settling_error_K_h for m in runs),
    )


def run_reference(
    scenario: ScenarioConfig,
    step_s: float = 30.0,
    plant_params: PlantParams | None = None,
) -> MetricValues:
    """Run the reference runs of ``scenario``; return what candidates are scored against."""
    plant = plant_params if plant_params is not None else scenario.plant
    return reference_metrics(
        run_scenario(
            IdealOracleAdapter(plant_params=plant, objective=objective),
            scenario,
            step_s=step_s,
            plant_params=plant_params,
        ).metrics
        for objective in OBJECTIVES
    )


@dataclass(frozen=True)
class _Cell:
    """One controller × scenario run, named so a worker process can rebuild it.

    ``plant`` is a ``PLANT_PROFILES`` or ``FITTED_PLANTS`` key that replaces
    the scenario's own plant, or ``None`` to keep it. ``realisation`` picks
    the sensor noise and random events (:func:`scenarios.realised`).
    ``overlay`` gives the scenario the realistic sensor and the
    equal-percentage actuator of ``--plant-sweep``. ``layout`` names a
    ``multi_trv_plant.TRV_LAYOUTS`` entry that splits the room's radiator
    over a group of TRVs, or is ``None`` for the room's single radiator.
    ``edge_case`` lays an edge case over the plant and valve the cell runs on.
    """

    controller: str
    scenario: str
    plant: str | None
    realisation: int
    overlay: bool
    sensor_overrides: tuple[tuple[str, float], ...]
    step_s: float
    learned_sensor: bool
    layout: str | None = None
    edge_case: EdgeCase = EdgeCase()


def _cell_scenario(cell: _Cell) -> ScenarioConfig:
    """Return the scenario a cell runs, with its sensor, actuator and seed."""
    scenario = ALL_SCENARIOS[cell.scenario]
    if cell.overlay:
        scenario = replace(
            scenario,
            sensor_params=REALISTIC_SENSOR_PARAMS,
            actuator_params=ActuatorParams(
                profile=ActuatorProfile.EQUAL_PERCENTAGE, equal_percentage_exponent=3.0
            ),
        )
    else:
        scenario = _with_sensor_overrides(scenario, dict(cell.sensor_overrides))
    return realised(scenario, cell.realisation)


def _cell_setup(cell: _Cell) -> tuple[ScenarioConfig, PlantParams, PlantParams | None]:
    """Return the scenario a cell runs, its plant, and the plant that replaces the scenario's.

    The last is ``None`` where the cell runs the scenario's own plant as
    it is.
    """
    scenario = _cell_scenario(cell)
    plant_override = None if cell.plant is None else plant_named(cell.plant)
    plant = plant_override if plant_override is not None else scenario.plant
    if not cell.edge_case.is_neutral:
        # The room's valve is found by its plant, so it is fixed before the
        # edge case changes the plant.
        scenario = cell.edge_case.scenario(
            replace(
                scenario, actuator_params=scenario.actuator_params or valve_of(plant)
            )
        )
        plant = plant_override = cell.edge_case.plant(plant)
    return scenario, plant, plant_override


def _run_cell(cell: _Cell) -> ScenarioResult:
    """Run one cell; module level so a worker process can run it."""
    scenario, plant, plant_override = _cell_setup(cell)
    if cell.layout is not None:
        from .multi_trv_runner import (
            group_in,
            make_multi_trv_adapter,
            run_multi_trv_scenario,
        )

        group = group_in(plant, cell.layout, scenario.actuator_params)
        return run_multi_trv_scenario(
            make_multi_trv_adapter(cell.controller, group),
            scenario,
            group,
            step_s=cell.step_s,
            learned_sensor=cell.learned_sensor,
        )
    objective = oracle_objective(cell.controller)
    adapter = (
        _make_adapter(cell.controller, plant)
        if objective is None
        else IdealOracleAdapter(plant_params=plant, objective=objective)
    )
    return run_scenario(
        adapter,
        scenario,
        step_s=cell.step_s,
        plant_params=plant_override,
        learned_sensor=cell.learned_sensor and objective is None,
    )


def _quiet_worker() -> None:
    """Silence the controllers' logging in a worker process."""
    logging.disable(logging.CRITICAL)


def _compute_cells(cells: list[_Cell], jobs: int) -> dict[_Cell, ScenarioResult]:
    """Run each cell, in ``jobs`` worker processes."""
    if jobs == 1 or len(cells) == 1:
        return {cell: _run_cell(cell) for cell in cells}
    with ProcessPoolExecutor(max_workers=jobs, initializer=_quiet_worker) as pool:
        return dict(zip(cells, pool.map(_run_cell, cells), strict=True))


def _run_cells(
    cells: list[_Cell],
    jobs: int,
    cache: CellCache | Literal["environment"] | None = "environment",
) -> dict[_Cell, ScenarioResult]:
    """Run every distinct cell once, in ``jobs`` worker processes.

    With a ``cache``, a cell whose result is stored for the current code is
    read instead of run. ``"environment"`` uses the cache
    ``BT_BENCHMARK_CACHE`` names, if any; ``None`` uses none.
    """
    unique = list(dict.fromkeys(cells))
    if cache == "environment":
        cache = cache_from_env()
    if cache is None:
        return _compute_cells(unique, jobs)
    return cache.run(
        unique,
        lambda missing: _compute_cells(missing, jobs),
        _cell_code,
        result_type=ScenarioResult,
    )


def _cell_code(cell: _Cell) -> str | None:
    """Return the fingerprint of the code a cell's run depends on.

    A reference run builds no controller; a candidate run depends on its
    own factory's code. A label added or replaced after the runner
    registered its factories has no fingerprint, as the code of its
    factory is unknown, and its runs bypass the cache.
    """
    if oracle_objective(cell.controller) is not None:
        return code_fingerprint(None)
    factory = ADAPTER_FACTORIES.get(cell.controller)
    if factory is None or factory is not _REGISTERED_FACTORIES.get(cell.controller):
        return None
    return code_fingerprint(cell.controller)


@dataclass(frozen=True)
class _Block:
    """A labelled set of runs scored against its own reference runs.

    ``plant`` replaces the plant of every scenario in the block, or is
    ``None`` to run each on its own. ``layout`` splits the plant's radiator
    over a group of TRVs (:data:`MULTI_TRV_LAYOUTS`), or is ``None``.
    """

    label: str
    plant: str | None
    scenarios: tuple[str, ...]
    layout: str | None = None


def _blocks(args: argparse.Namespace, scenarios: list[str]) -> list[_Block] | str:
    """Return the blocks the arguments ask for, or the unknown plant's name.

    A room set runs the scenarios that run in every room in each of its
    rooms, and the scenarios that pin a plant of their own once, on it, in
    a block of their own that ranks nothing (``OWN_PLANTS``). With
    ``--multi-trv`` it runs the same scenarios again in each room for each
    of :data:`MULTI_TRV_LAYOUTS`.
    """
    plant_args: list[str] = args.plant or []
    if args.plant_sweep or not plant_args:
        in_rooms = tuple(s for s in scenarios if runs_in_every_room(ALL_SCENARIOS[s]))
        own = tuple(s for s in scenarios if s not in in_rooms)
        blocks = (
            [_Block(room, room, in_rooms) for room in ROOM_SETS[args.rooms]]
            if in_rooms
            else []
        )
        if own and not args.plant_sweep:
            blocks.append(_Block(OWN_PLANTS, None, own))
        if args.multi_trv and in_rooms:
            blocks.extend(
                _Block(multi_trv_label(room, layout), room, in_rooms, layout)
                for layout in MULTI_TRV_LAYOUTS
                for room in ROOM_SETS[args.rooms]
            )
        return blocks
    if "all" in plant_args:
        names = list(PLANT_PROFILES)
    else:
        names = list(dict.fromkeys(plant_args))
    for name in names:
        if name not in PLANT_PROFILES and name not in FITTED_PLANTS:
            return name
    return [_Block(_plant_label(name), name, tuple(scenarios)) for name in names]


def _plant_label(name: str) -> str:
    """Return a ``--plant`` block's label, which says where the plant comes from."""
    provenance = "measured" if is_measured(name) else "assumed"
    return f"plant={name} ({provenance})"


def _block_cell(
    block: _Block, controller: str, scenario: str, seed: int, args: argparse.Namespace
) -> _Cell:
    """Return the cell ``controller`` runs ``scenario`` in within ``block``.

    Seed ``seed`` runs realisation :func:`realisation_base` ``+ seed``.
    A reference run reads the true room and never the sensor, so its cell
    is the same for every seed and sensor setting and runs once, unless the
    realisation draws the scenario's events.
    """
    realisation = realisation_base(block.plant, args.rooms) + seed
    reference = oracle_objective(controller) is not None
    if reference and not draws_events(ALL_SCENARIOS[scenario]):
        realisation = 0
    return _Cell(
        controller=controller,
        scenario=scenario,
        plant=block.plant,
        realisation=realisation,
        overlay=args.plant_sweep,
        sensor_overrides=(
            () if reference else tuple(sorted(args.sensor_overrides.items()))
        ),
        step_s=args.step_s,
        learned_sensor=args.learned_sensor and not reference,
        layout=block.layout,
        edge_case=args.edge_case,
    )


def _cli_cache(args: argparse.Namespace) -> CellCache | None:
    """Return the cache the command line asks for, or ``None`` for ``--no-cache``."""
    return None if args.no_cache else CellCache(args.cache_dir)


def _score_blocks(
    blocks: list[_Block],
    controllers: list[str],
    args: argparse.Namespace,
    profile: UserProfile,
) -> list[list[ScoredResult]]:
    """Run and score every block once per noise seed."""
    cells = [
        _block_cell(block, controller, scenario, seed, args)
        for seed in range(args.seeds)
        for block in blocks
        for controller in [*ORACLE_RUNS.values(), *controllers]
        for scenario in block.scenarios
    ]
    cache = _cli_cache(args)
    results = _run_cells(cells, args.jobs, cache)
    if cache is not None:
        print(
            f"cache {cache.directory}: {cache.hits} runs read, {cache.misses} simulated",
            file=sys.stderr,
        )
    per_seed: list[list[ScoredResult]] = []
    for seed in range(args.seeds):
        oracles: dict[tuple[str, str], MetricValues] = {}
        grouped: dict[str, list[ScenarioResult]] = {}
        for block in blocks:
            for scenario in block.scenarios:
                oracles[(block.label, scenario)] = reference_metrics(
                    results[_block_cell(block, run, scenario, seed, args)].metrics
                    for run in ORACLE_RUNS.values()
                )
            grouped[block.label] = [
                results[_block_cell(block, controller, scenario, seed, args)]
                for controller in controllers
                for scenario in block.scenarios
            ]
        per_seed.append(score_results(grouped, oracles, profile))
    return per_seed


def main(argv: list[str] | None = None) -> int:
    """CLI entry point — parse args, run benchmarks, print report."""
    parser = argparse.ArgumentParser(description="Run the calibration benchmark.")
    parser.add_argument(
        "--controller",
        action="append",
        default=[],
        help=(
            "Controller(s) to run. Choices: "
            f"{sorted(ADAPTER_FACTORIES.keys())}. Repeat for multiple. "
            "Omit for all."
        ),
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=[],
        help="Scenario name(s). Repeat for multiple. Omit for all.",
    )
    parser.add_argument(
        "--step-s",
        type=float,
        default=30.0,
        help="Simulator step in seconds (default 30).",
    )
    parser.add_argument(
        "--plant",
        action="append",
        default=[],
        help=(
            "Run every selected scenario on this plant instead of a room "
            "set, one matrix per plant. Choices: "
            f"{sorted(PLANT_PROFILES.keys())} or a fitted room "
            "(ideal_<home>_<room>, see rooms.py). Use 'all' for every "
            "named profile."
        ),
    )
    parser.add_argument(
        "--rooms",
        choices=list(ROOM_SETS),
        default=None,
        help=(
            "The rooms the matrix runs in (default train). 'train' ranks "
            "the controllers and may be tuned against; 'holdout' only "
            "confirms a change decided on 'train' after the present split, "
            "never tunes; 'holdout-clean' leaves out the holdout rooms an "
            "earlier split trained on and confirms a change decided before "
            "it; 'gate' is "
            "the regression gate's five training rooms; 'quintiles' the "
            "five named measured rooms."
        ),
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        action="append",
        default=[],
        metavar=("A", "B"),
        help=(
            "Print A's mean overall minus B's with its interval and a "
            "verdict (better, worse, not distinguishable). Repeatable. "
            "Without --controller only the compared controllers run."
        ),
    )
    parser.add_argument(
        "--per-room",
        action="store_true",
        help="Also print each controller's overall score per room.",
    )
    parser.add_argument(
        "--profile",
        choices=list(PROFILES.keys()),
        default="balanced",
        help=(
            "User profile that weighs the overall score: balanced, "
            "comfort_first, longevity_first, energy_first. Default: balanced."
        ),
    )
    parser.add_argument(
        "--per-scenario",
        action="store_true",
        help="Also print a controller × scenario detail table under the matrix.",
    )
    parser.add_argument(
        "--plant-sweep",
        action="store_true",
        help=(
            "Run the scenarios that run in every room on each room of "
            "--rooms with the realistic sensor and the equal-percentage actuator, and "
            "print one matrix per room plus a cross-room summary. Scenarios "
            "that pin their own plant (underfloor, low-temperature supply, "
            "pipe delay, heat pump) are left out."
        ),
    )
    parser.add_argument(
        "--seeds",
        type=int,
        default=1,
        help=(
            "Average every controller × scenario cell over this many sensor "
            "noise realisations (default 1). With --per-scenario, a second "
            "table shows each cell's spread (max − min) across them."
        ),
    )
    parser.add_argument(
        "--sensor-noise",
        type=float,
        default=None,
        metavar="K",
        help="Room sensor noise σ in K for every scenario (default: per scenario).",
    )
    parser.add_argument(
        "--report-threshold",
        type=float,
        default=None,
        metavar="K",
        help=(
            "Change in K that makes the room sensor report, for every scenario "
            "(default: per scenario)."
        ),
    )
    parser.add_argument(
        "--heartbeat-s",
        type=float,
        default=None,
        metavar="S",
        help=(
            "Seconds after which the room sensor reports anyway, for every "
            "scenario; 0 disables it (default: per scenario)."
        ),
    )
    parser.add_argument(
        "--dead-time-s",
        type=float,
        default=0.0,
        metavar="S",
        help=(
            "Delay every valve command by S seconds on its way to the radiator, "
            "in every plant the run uses, references included (default 0)."
        ),
    )
    parser.add_argument(
        "--radiator-scale",
        type=float,
        default=1.0,
        metavar="F",
        help=(
            "Give every plant's radiator F times its heat output at the same "
            "temperatures, references included: below 1 undersized, above 1 "
            "oversized (default 1)."
        ),
    )
    parser.add_argument(
        "--quick-opening-valve",
        action="store_true",
        help=(
            "Replace every valve with a quick-opening one, which passes most "
            "of its flow in the first fifth of its lift, references included."
        ),
    )
    parser.add_argument(
        "--learned-sensor",
        action="store_true",
        help=(
            "Start controllers that learn the room sensor's reporting threshold "
            "(mpc_v2) with it already learned, as after days in service. "
            "Without it they have only the day of holding before each scenario."
        ),
    )
    parser.add_argument(
        "--multi-trv",
        action="store_true",
        help=(
            "In addition to the single-TRV matrix, run the scenarios that "
            "run in every room in each room of --rooms with its radiator "
            "split over three TRVs, one matrix per layout (symmetric, "
            "asymmetric, heterogeneous); each TRV gets the controller's "
            "valve %%."
        ),
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 1,
        help="Worker processes for the single-TRV runs (default: one per CPU).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help=(
            "Directory that stores each run under a hash of the run and of the "
            "code it depends on, so a repeated run is read, not simulated "
            "(default: .benchmark-cache in the repository)."
        ),
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Simulate every run, reading and storing nothing.",
    )
    args = parser.parse_args(argv)
    profile = PROFILES[args.profile]
    if not math.isfinite(args.step_s) or args.step_s <= 0.0:
        print("--step-s must be finite and > 0", file=sys.stderr)
        return 2
    if not 1 <= args.seeds <= MAX_SEEDS:
        print(
            f"--seeds must be between 1 and {MAX_SEEDS}: the holdout rooms' "
            "realisations start above that",
            file=sys.stderr,
        )
        return 2
    if not _divides_the_holding_day(args.step_s):
        print(
            f"--step-s must divide the day of holding ({HOLDING_DAY_S:.0f} s)",
            file=sys.stderr,
        )
        return 2
    if args.jobs < 1:
        print("--jobs must be >= 1", file=sys.stderr)
        return 2
    sensor_overrides = {
        field: value
        for field, value in (
            ("noise_std_K", args.sensor_noise),
            ("report_threshold_K", args.report_threshold),
            ("heartbeat_s", args.heartbeat_s),
        )
        if value is not None
    }
    if any(
        not math.isfinite(value) or value < 0.0 for value in sensor_overrides.values()
    ):
        print(
            "--sensor-noise, --report-threshold and --heartbeat-s must be finite "
            "and >= 0",
            file=sys.stderr,
        )
        return 2
    if (sensor_overrides or args.learned_sensor) and args.plant_sweep:
        print(
            "--sensor-noise, --report-threshold, --heartbeat-s and "
            "--learned-sensor cannot be combined with --plant-sweep",
            file=sys.stderr,
        )
        return 2
    args.sensor_overrides = sensor_overrides
    try:
        args.edge_case = EdgeCase(
            dead_time_s=args.dead_time_s,
            radiator_scale=args.radiator_scale,
            quick_opening_valve=args.quick_opening_valve,
        )
    except ValueError:
        print(
            "--dead-time-s must be finite and >= 0, --radiator-scale finite and > 0",
            file=sys.stderr,
        )
        return 2
    if args.seeds > 1 and (args.plant or args.plant_sweep):
        print(
            "--seeds cannot be combined with --plant or --plant-sweep", file=sys.stderr
        )
        return 2
    if args.multi_trv and (args.plant or args.plant_sweep):
        print(
            "--multi-trv needs a room set; it cannot be combined with --plant "
            "or --plant-sweep",
            file=sys.stderr,
        )
        return 2
    if args.multi_trv and args.dead_time_s > 0.0:
        # A TRV group's plant has no valve delay to carry the dead time.
        print("--dead-time-s cannot be combined with --multi-trv", file=sys.stderr)
        return 2

    if args.rooms is not None and args.plant:
        print("--rooms cannot be combined with --plant", file=sys.stderr)
        return 2
    if args.compare and (args.plant or args.plant_sweep):
        print(
            "--compare needs a room set; it cannot be combined with --plant "
            "or --plant-sweep",
            file=sys.stderr,
        )
        return 2
    args.rooms = args.rooms or DEFAULT_ROOM_SET
    compared = list(dict.fromkeys(name for pair in args.compare for name in pair))
    controllers = list(
        dict.fromkeys(
            [*args.controller, *compared]
            if args.controller or compared
            else ADAPTER_FACTORIES.keys()
        )
    )
    # A scenario named twice is one scenario: a second column of the same
    # runs would weigh it double and narrow the interval without evidence.
    scenarios = list(dict.fromkeys(args.scenario)) or list(ALL_SCENARIOS.keys())

    # Validate names before any filtering indexes into the registries.
    for c in controllers:
        if c not in ADAPTER_FACTORIES:
            print(f"Unknown controller: {c}", file=sys.stderr)
            return 2
    labelled_pairs: list[tuple[str, str]] = []
    for first, second in args.compare:
        labels = (_row_label(first), _row_label(second))
        if labels[0] == labels[1]:
            print(
                f"--compare {first} {second}: both report as {labels[0]}",
                file=sys.stderr,
            )
            return 2
        labelled_pairs.append(labels)
    row_labels = {name: _row_label(name) for name in controllers}
    for name in compared:
        sharing = [
            other
            for other in controllers
            if other != name and row_labels[other] == row_labels[name]
        ]
        if sharing:
            print(
                f"--compare {name}: {', '.join(sharing)} also report as "
                f"{row_labels[name]}, and the comparison would take their mean; "
                "run one of them",
                file=sys.stderr,
            )
            return 2
    for s in scenarios:
        if s not in ALL_SCENARIOS:
            print(f"Unknown scenario: {s}", file=sys.stderr)
            return 2
    if args.compare and not any(
        runs_in_every_room(ALL_SCENARIOS[s]) for s in scenarios
    ):
        print(
            "--compare needs a scenario that runs in every room of the set; "
            "the selected ones run only on plants of their own",
            file=sys.stderr,
        )
        return 2

    if args.plant_sweep:
        # Scenarios that pin their own plant carry that plant's intent.
        scenarios = [s for s in scenarios if runs_in_every_room(ALL_SCENARIOS[s])]
        if not scenarios:
            print(
                "--plant-sweep: all selected scenarios pin their own plant; "
                "nothing to sweep",
                file=sys.stderr,
            )
    blocks = _blocks(args, scenarios)
    if isinstance(blocks, str):
        print(f"Unknown plant profile: {blocks}", file=sys.stderr)
        return 2

    per_seed = _score_blocks(blocks, controllers, args, profile)
    scored, spread = average_over_seeds(per_seed)
    by_block: dict[str, list[ScoredResult]] = {block.label: [] for block in blocks}
    for sr in scored:
        by_block[sr.block_label].append(sr)

    if not args.edge_case.is_neutral:
        print(f"[edge case on every plant: {args.edge_case.describe()}]")
    if args.plant_sweep:
        for label, items in by_block.items():
            print(f"\n[{label}]")
            print(render_score_matrix(items, profile))
        print(render_plant_sweep(by_block, profile))
    elif args.plant:
        # One labelled matrix per plant: averaging unrelated plants into one
        # row would hide which plant a result came from.
        for block in blocks:
            items = by_block[block.label]
            print(f"\n[{block.label}]")
            ranks = block.plant is not None and is_measured(block.plant)
            print(render_score_matrix(items, profile, ranks=ranks))
            if args.per_scenario:
                print(render_per_scenario(items, profile))
                _print_daily_counts(items, args)
    else:
        single = [block for block in blocks if block.layout is None]
        labels = {block.label for block in single}
        _render_room_set(
            single,
            [sr for sr in scored if sr.block_label in labels],
            [sr for sr in spread if sr.block_label in labels],
            by_block,
            labelled_pairs,
            args,
            profile,
        )
        if args.multi_trv:
            _render_multi_trv(blocks, scored, labelled_pairs, args, profile)

    return 0


def _render_room_set(
    blocks: list[_Block],
    scored: list[ScoredResult],
    spread: list[ScoredResult],
    by_block: dict[str, list[ScoredResult]],
    labelled_pairs: list[tuple[str, str]],
    args: argparse.Namespace,
    profile: UserProfile,
) -> None:
    """Print a room set's matrix and headline, then the scenarios on their own plants.

    Only the room blocks rank: every room holds the same scenarios, so the
    mean over all their cells is the mean over the rooms of each room's
    mean. The scenarios that pin a plant of their own run on assumed
    physics, so their matrix stands apart.
    """
    rooms = [block for block in blocks if block.label != OWN_PLANTS]
    in_rooms = [sr for sr in scored if sr.block_label != OWN_PLANTS]
    seeds_note = "" if args.seeds == 1 else f", mean of {args.seeds} noise seeds"
    if rooms:
        print(
            f"\n[single-TRV, mean over the {len(rooms)} "
            f"{ROOM_SET_TITLES[args.rooms]}{seeds_note}]"
        )
        if args.rooms in ("holdout", "holdout-clean"):
            print(HOLDOUT_RULE)
        print(render_score_matrix(in_rooms, profile))
        print(
            render_headline(
                score_grids(in_rooms),
                ClusteredBootstrap(
                    [block.label for block in rooms],
                    rooms[0].scenarios,
                    homes=ROOM_HOMES,
                ),
                compare=labelled_pairs,
                dimensions={
                    dimension: score_grids(in_rooms, dimension)
                    for dimension in ("comfort", "actuator", "energy")
                },
            )
        )
        if args.per_room:
            print(
                render_plant_sweep(
                    {block.label: by_block[block.label] for block in rooms},
                    profile,
                    title="Per room",
                )
            )
    if OWN_PLANTS in by_block:
        print(f"\n[{OWN_PLANTS}: scenarios that pin their plant{seeds_note}]")
        print(OWN_PLANTS_NOTE)
        print(render_score_matrix(by_block[OWN_PLANTS], profile, ranks=False))
    if args.per_scenario:
        print(render_per_scenario(scored, profile))
        _print_daily_counts(scored, args)
        if args.seeds > 1:
            print(
                render_per_scenario(
                    spread,
                    profile,
                    title=f"Per-scenario spread (max − min) over {args.seeds} seeds",
                )
            )


def _with_sensor_overrides(
    scenario: ScenarioConfig, overrides: dict[str, float]
) -> ScenarioConfig:
    """Return ``scenario`` with the given room sensor fields replaced."""
    if not overrides:
        return scenario
    sensor = scenario.sensor_params or REALISTIC_SENSOR_PARAMS
    return replace(scenario, sensor_params=replace(sensor, **overrides))


def _render_multi_trv(
    blocks: list[_Block],
    scored: list[ScoredResult],
    labelled_pairs: list[tuple[str, str]],
    args: argparse.Namespace,
    profile: UserProfile,
) -> None:
    """Print one matrix and headline per TRV layout, over the room set's rooms.

    Each layout's rooms are scored against the reference on the same group,
    and the interval draws their homes as the single-TRV headline does.
    """
    seeds_note = "" if args.seeds == 1 else f", mean of {args.seeds} noise seeds"
    for layout in MULTI_TRV_LAYOUTS:
        rooms = [block for block in blocks if block.layout == layout]
        if not rooms:
            continue
        labels = {block.label for block in rooms}
        items = [sr for sr in scored if sr.block_label in labels]
        print(
            f"\n[multi-TRV {layout}, mean over the {len(rooms)} "
            f"{ROOM_SET_TITLES[args.rooms]}{seeds_note}]"
        )
        print(MULTI_TRV_NOTE)
        if args.rooms in ("holdout", "holdout-clean"):
            print(HOLDOUT_RULE)
        print(render_score_matrix(items, profile))
        print(
            render_headline(
                score_grids(items),
                ClusteredBootstrap(
                    [block.label for block in rooms],
                    rooms[0].scenarios,
                    homes={
                        block.label: ROOM_HOMES[block.plant]
                        for block in rooms
                        if block.plant in ROOM_HOMES
                    },
                ),
                compare=labelled_pairs,
                dimensions={
                    dimension: score_grids(items, dimension)
                    for dimension in ("comfort", "actuator", "energy")
                },
            )
        )
        if args.per_scenario:
            print(render_per_scenario(items, profile))
            # Every TRV of the group receives the group command, so the
            # radio writes are each TRV's own; the motor starts are each
            # TRV's, averaged over the group.
            _print_daily_counts(items, args)


def _print_daily_counts(scored: list[ScoredResult], args: argparse.Namespace) -> None:
    """Print the motor starts and radio writes per day, naming the seeds they average."""
    for count, heading in DAILY_COUNTS.items():
        title = (
            heading
            if args.seeds == 1
            else f"{heading}, mean of {args.seeds} noise seeds"
        )
        print(render_daily_counts(scored, count, title=title))


if __name__ == "__main__":
    sys.exit(main())
