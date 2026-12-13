"""The references every score is normalised against.

:class:`IdealOracleAdapter` plans the valve with knowledge no real
controller has: the simulated plant itself (its parameters and full state,
radiator and wall included, and the true room temperature behind the
sensor) and the true actuator and pipe delay. Every :data:`REPLAN_S` it
solves a quadratic programme over the next three days on the exact
discrete plant and applies the plan until the next solve.

Its decision is the radiator's heat input, in which the plant is linear;
the valve fraction that delivers it follows from the radiator's
temperature at each step, and the actuator's curve turns that into a
command. The heat input is bounded by what a fully open valve delivers,
and it is zero where the heat source pauses or a window is open, as for
every candidate.

In a room whose radiators sit behind TRVs of their own
(``multi_trv_plant.TrvGroup``) each radiator's heat input is a decision of
its own, and each TRV gets its own command: more freedom than a candidate
has, which sends one command to the whole group. A TRV that ignores
commands below a deadband takes either none or at least the flow at the
deadband: the plan is solved once without that floor, then again with
each of its blocks held shut or at least at the floor, whichever the
first plan was nearer.

Four runs make up the reference; :data:`OBJECTIVES` names them. Three are
clairvoyant: they also know the scenario's whole future (setpoint,
outdoor temperature, sun, windows, heat-source pauses and flow
temperature), and each minimises one comfort component of the scored
phase first, because no single controller is best in all three: holding
the room in the band against a window that opens soon means heating it
above the setpoint first, which is an overshoot.

``discomfort``
    The deviation beyond the comfort band, integrated over the scored
    phase.
``overshoot``
    The largest excess over the setpoint in the scored phase, then
    discomfort.
``settling``
    The time until the room enters the band to stay before the setpoint
    next moves: inside that window, being outside the band weighs by the
    share of the window gone by, as the settling metric weighs it, and at
    least as much as discomfort, so the run enters the band early and keeps
    it there to the window's end; after the window comfort only breaks
    ties.

Before the scored phase these runs weigh discomfort only lightly, enough
to break ties: whatever helps the scored phase, they do.

The fourth run, ``tracking``, holds the setpoint as well as it can with
the same knowledge of the plant but without foresight: it plans as if
every input stayed at its present value, and plans again when one
changes. It holds the room where the sensor reads the setpoint, so it
shares the sensor's calibration error with the candidates. Its valve
travel and heat are the yardsticks of the actuator and energy scores:
what a controller that knows the room needs to move and spend to follow
the scenario as it comes.

Below their first terms, every run prefers the setpoint to an edge of the
band, less heat to more and a still valve to a moving one, with weights
small enough that it gives up no comfort for any of them.

Every run plans again as soon as a window opens or closes or the heat
source pauses or resumes, so that a block of the plan starts there.

The band and the overshoot hold at the end of every block, and at every
simulator step the plan runs before its next solve or reaches soon after
(:data:`STEP_ROWS_S`): the room keeps warming for a while after the valve
closes, and a peak between two block ends would otherwise go unseen.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
import importlib
import math
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal, Protocol

import numpy as np
from numpy.typing import NDArray

from ..actuator import Actuator
from ..metrics import COMFORT_BAND_K
from ..multi_trv_plant import MultiTrvPlant, MultiTrvPlantParams
from ..plant import PlantParams, PlantState, TwoStatePlant
from ..sensor import REALISTIC_SENSOR_PARAMS
from .base import BenchmarkContext, BenchmarkOutput, ControllerFamily

if TYPE_CHECKING:
    from ..scenarios import ScenarioConfig

FloatArray = NDArray[np.float64]
BoolArray = NDArray[np.bool_]

Objective = Literal["tracking", "discomfort", "overshoot", "settling"]

#: The reference runs: the yardstick without foresight, then the three
#: clairvoyant bounds of the comfort components.
OBJECTIVES: tuple[Objective, ...] = ("tracking", "discomfort", "overshoot", "settling")


def _load_daqp() -> ModuleType:
    """Return the ``daqp`` solver module, a dependency of the benchmark."""
    return importlib.import_module("daqp")


#: The plan's blocks as (length in seconds, count), from the solve on.
#: The heat input holds within a block; the blocks grow with the distance,
#: where only the anticipation of slow changes needs them. Three days
#: cover the slowest measured room's response to a setpoint step.
PLAN_BLOCKS_S: tuple[tuple[float, int], ...] = (
    (120.0, 15),
    (600.0, 21),
    (1800.0, 16),
    (3 * 3600.0, 20),
)

#: Seconds between two solves, the span of the plan's two-minute blocks;
#: the plan runs open-loop in between, on a plant it predicts exactly.
REPLAN_S = 1800.0

#: Seconds from the solve over which the band and the overshoot hold at
#: every simulator step, not only at block ends: the span the plan runs,
#: and an hour beyond it in which the heat it leaves in the radiator still
#: reaches the room.
STEP_ROWS_S = REPLAN_S + 3600.0

#: Weight of a K·h of discomfort.
W_DISCOMFORT = 1.0
#: Share of that weight before the scored phase in a clairvoyant run:
#: enough to break ties, too little to hold back anything that helps the
#: scored phase.
W_BEFORE_SCORED = 0.001
#: Weight of a K of overshoot in the scored phase: first in the
#: ``overshoot`` run, a tie-break in the others.
W_OVERSHOOT_FIRST = 1000.0
W_OVERSHOOT_TIE = 0.01
#: Weight of a K·h outside the band in the ``settling`` run's settling
#: window, relative to discomfort, at the window's end. It grows with the
#: share of the window gone by, as the settling metric weighs it
#: (``metrics._compute_settling_error_K_h``), and never falls below
#: discomfort's own weight, so a late exit from the band costs more than
#: an early one.
W_SETTLING = 1000.0
#: Weight of a K²·h of deviation from the setpoint.
W_TRACKING = 0.001
#: Weight of a K·h of heat input, so that of two equally comfortable plans
#: the one that heats less wins.
W_HEAT = 1e-5
#: Weight of a squared change of the heat input (K²) between blocks.
W_MOVE = 1e-6
#: How far inside the comfort band the plan holds the room, in K: a state
#: planned on the band's edge falls outside it by a rounding error, and the
#: metrics count the band's edge as outside.
_BAND_MARGIN_K = 0.005
#: Curvature on the slack variables, relative to their linear weight, that
#: keeps the programme strictly convex.
_SLACK_CURVATURE = 1e-4
#: Changes of a held input at which the ``tracking`` run plans again
#: before :data:`REPLAN_S`: the temperature it holds the room at, outdoor
#: and flow temperature in K, sun as a share of full sun. A window or
#: heat-source change always does.
_REPLAN_SETPOINT_K = 0.01
_REPLAN_OUTDOOR_K = 0.5
_REPLAN_FLOW_K = 1.0
_REPLAN_SUN = 0.05

_INF = 1e30


def _settling_end(scenario: ScenarioConfig, step_s: float) -> float:
    """Return when the setpoint first moves after the scored phase starts, in s.

    On the run's sample grid, as the settling metric sees it: the first
    sample whose setpoint differs from the first scored sample's, else the
    run's last sample; settling is measured up to then.
    """
    last = math.floor(scenario.duration_minutes * 60.0 / step_s + 1e-9)
    k = math.ceil(scenario.transient_start_s / step_s - 1e-9)
    setpoint = scenario.setpoint_schedule(k * step_s)
    for k in range(k + 1, last + 1):
        if scenario.setpoint_schedule(k * step_s) != setpoint:
            return k * step_s
    return last * step_s


class ObservedRun(Protocol):
    """The simulation a reference reads its state from."""

    @property
    def plant(self) -> TwoStatePlant | MultiTrvPlant:
        """The simulated room and its radiators."""
        ...

    @property
    def actuators(self) -> Sequence[Actuator]:
        """The simulated valves, one per radiator."""
        ...


@dataclass(frozen=True)
class _Radiators:
    """The plant as the reference models it: N radiators heating one room."""

    gain: FloatArray
    coupling: FloatArray
    tau_rad_min: float
    tau_room_min: float
    tau_wall_min: float
    r_room_wall: float
    T_water: float

    @property
    def count(self) -> int:
        """The number of radiators."""
        return len(self.gain)

    @classmethod
    def of(cls, params: PlantParams | MultiTrvPlantParams) -> _Radiators:
        """Return the model of a single-TRV or a multi-TRV plant."""
        if isinstance(params, PlantParams):
            gains, couplings = [params.gain_heater], [params.coupling_rad_room]
        else:
            gains, couplings = params.gain_heaters, params.coupling_rad_room
        return cls(
            gain=np.asarray(gains, dtype=np.float64),
            coupling=np.asarray(couplings, dtype=np.float64),
            tau_rad_min=params.tau_rad_min,
            tau_room_min=params.tau_room_min,
            tau_wall_min=params.tau_wall_min,
            r_room_wall=params.r_room_wall,
            T_water=params.T_water,
        )


def _state_of(plant: TwoStatePlant | MultiTrvPlant) -> FloatArray:
    """Return the plant's state as the reference orders it: radiators, room, wall."""
    state = plant.state
    wall = state.T_wall if state.T_wall is not None else state.T_room
    rads = [state.T_rad] if isinstance(state, PlantState) else list(state.T_rads)
    return np.array([*rads, state.T_room, wall], dtype=np.float64)


def _least_opening(actuator: Actuator) -> tuple[float, float]:
    """Return the least command a valve with a deadband opens at, and its flow.

    The command is the deadband, raised to the first position quantisation
    keeps at or above it; ``(0, 0)`` without a deadband.
    """
    params = actuator.params
    deadband = params.deadband_percent
    if deadband <= 0.0:
        return 0.0, 0.0
    command = deadband
    if params.quantize_percent > 0.0:
        step = params.quantize_percent
        command = min(100.0, math.ceil(deadband / step - 1e-9) * step)
    valve = Actuator(replace(params, hysteresis_percent=0.0))
    return command, valve.flow_for(command)


@dataclass(frozen=True)
class _Timeline:
    """Every input of the run, step by step."""

    setpoint: FloatArray
    # The room sensor's calibration error (bias and drift), in K.
    calibration: FloatArray
    outdoor: FloatArray
    # Heat the sun and an open window add to the room, in K/min.
    gain: FloatArray
    flow_temperature: FloatArray
    window_open: BoolArray
    delivered: BoolArray
    # 1 where the radiator can take heat: the heat source delivers and the
    # command that reaches it was not issued with a window open.
    heat_available: FloatArray
    # Zero-state response to the outdoor temperature, sun and windows.
    free_response: FloatArray
    scored: BoolArray
    t_s: FloatArray


@dataclass(frozen=True)
class _Outlook:
    """What a plan from one step expects over its blocks."""

    # Plant state at each block's end without heat input.
    free: FloatArray
    # State change at each block's end per unit of heat in each block.
    gain: FloatArray
    setpoint: FloatArray
    flow_end: FloatArray
    flow_start: FloatArray
    idle: BoolArray
    scored: BoolArray
    t_end: FloatArray
    # The same at every simulator step of the first :data:`STEP_ROWS_S`
    # that ends no block: the state without heat input, its change per
    # unit of heat in each block, the setpoint, whether the step is scored,
    # and when it ends.
    step_free: FloatArray
    step_gain: FloatArray
    step_setpoint: FloatArray
    step_scored: BoolArray
    step_t: FloatArray


@dataclass(frozen=True)
class _Plan:
    """The heat input per block and radiator."""

    heat: FloatArray
    # When each block ends, in seconds of the run.
    t_end: FloatArray
    # Each radiator's temperature at each block's end.
    rad_end: FloatArray


class IdealOracleAdapter:
    """Receding-horizon optimiser on the true plant; see the module docstring.

    The runner hands it the simulation through :meth:`observe_run` before
    the first step; it holds no history of its own, so it needs no day of
    holding before a scenario.
    """

    family: ControllerFamily = "valve"

    def __init__(
        self,
        plant_params: PlantParams | MultiTrvPlantParams | None = None,
        objective: Objective = "tracking",
    ) -> None:
        # The plant the reference is built for; the run it observes must
        # simulate the same one.
        self._params = plant_params
        self.objective: Objective = objective
        self.name: str = (
            "ideal_oracle" if objective == "tracking" else f"ideal_oracle:{objective}"
        )
        self._run: ObservedRun | None = None
        self._model: _Radiators | None = None
        self._scenario: ScenarioConfig | None = None
        self._step_s = 30.0
        self._delay_steps = 0
        self._timeline: _Timeline | None = None
        self._plan: _Plan | None = None
        self._plan_step = 0
        self._planned_inputs: tuple[float, ...] = ()
        self._heat_applied = np.zeros(1)
        # The least flow each valve gives once it opens, and the command it
        # opens at; 0 without a deadband.
        self._floors = np.zeros(1)
        self._floor_commands = np.zeros(1)
        self._settling_end_s = 0.0
        self._daqp = _load_daqp()

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        """Drop the plan; the next step plans again from the plant's state."""
        _ = prior
        self._plan = None

    def observe_run(
        self, run: ObservedRun, scenario: ScenarioConfig, step_s: float
    ) -> None:
        """Take the simulation, the scenario and the step it runs with.

        Raises
        ------
        ValueError
            If the simulated plant is not the one the reference was built
            for, or the run has not one valve per radiator.
        """
        plant = run.plant
        params = plant.params
        if self._params is not None and self._params != params:
            raise ValueError("the oracle observes a plant it was not built for")
        model = _Radiators.of(params)
        actuators = list(run.actuators)
        if len(actuators) != model.count:
            raise ValueError(
                f"the oracle needs one valve per radiator, got {len(actuators)} "
                f"for {model.count}"
            )
        self._params = params
        self._model = model
        self._run = run
        self._scenario = scenario
        self._step_s = step_s
        self._delay_steps = (
            len(plant.flows_in_transit(step_s))
            if isinstance(plant, TwoStatePlant)
            else 0
        )
        openings = [_least_opening(actuator) for actuator in actuators]
        self._floor_commands = np.array([command for command, _ in openings])
        self._floors = np.array([flow for _, flow in openings])
        self._build_model(model, step_s)
        self._timeline = None
        self._plan = None
        self._settling_end_s = _settling_end(scenario, step_s)
        flow_temperature = (
            model.T_water
            if scenario.flow_temperature_schedule is None
            else scenario.flow_temperature_schedule(0.0)
        )
        flows = np.array(
            [actuator.flow_for(actuator.applied_percent) for actuator in actuators]
        )
        self._heat_applied = (
            model.gain * flows * (flow_temperature - _state_of(plant)[: model.count])
        )

    # --- Model ---

    def _build_model(self, model: _Radiators, step_s: float) -> None:
        """Build the exact one-step matrices of the explicit-Euler plant.

        The state is every radiator's temperature, then the room's, then
        the wall's.
        """
        dt = step_s / 60.0
        count = model.count
        room = count
        wall = count + 1
        size = count + 2
        radiators = np.arange(count)
        a = np.zeros((size, size))
        a[radiators, radiators] = 1.0 - dt / model.tau_rad_min
        a[radiators, room] = dt / model.tau_rad_min
        a[room, radiators] = dt * model.coupling / model.tau_room_min
        coupling = float(model.coupling.sum())
        if model.tau_wall_min > 0.0:
            r = model.r_room_wall
            a[room, room] = 1.0 - dt * (coupling + r) / model.tau_room_min
            a[room, wall] = dt * r / model.tau_room_min
            a[wall, room] = dt * r / model.tau_wall_min
            a[wall, wall] = 1.0 - dt * (r + 1.0) / model.tau_wall_min
        else:
            # RC2: the room loses to outdoor directly; the wall row idles.
            a[room, room] = 1.0 - dt * (coupling + 1.0) / model.tau_room_min
            a[wall, wall] = 1.0
        b = np.zeros((size, count))
        b[radiators, radiators] = dt / model.tau_rad_min
        self._a = a
        self._b = b
        self._room = room
        self._dt_min = dt

        lengths = [
            max(1, round(block_s / step_s))
            for block_s, count_of in PLAN_BLOCKS_S
            for _ in range(count_of)
        ]
        n = len(lengths)
        self._block_len = np.array(lengths)
        self._block_end = np.cumsum(lengths)
        self._block_hours = self._block_len * step_s / 3600.0
        # Each block's hours per radiator, weighted by the share of the
        # room's heat that radiator's input carries.
        self._heat_hours = np.kron(
            self._block_hours, model.coupling / model.coupling.mean()
        )
        self._horizon = int(self._block_end[-1])
        self._replan_steps = max(1, round(REPLAN_S / step_s))
        step_rows = min(self._horizon, max(1, round(STEP_ROWS_S / step_s)))
        # The steps that end no block; a step that ends one is held there.
        ends = np.arange(1, step_rows + 1)
        self._step_ends = ends[~np.isin(ends, self._block_end)]
        # Where the steps are held one by one, each state at a block's end
        # stands for one step of the discomfort integral, not the block.
        self._slack_hours = np.where(
            self._block_end <= step_rows, step_s / 3600.0, self._block_hours
        )
        # The block each step's heat belongs to, for every step a row reaches.
        self._heat_block = np.searchsorted(
            self._block_end, np.arange(step_rows), side="right"
        )

        power = {length: np.linalg.matrix_power(a, length) for length in set(lengths)}
        # Sum of A^j over a block of each length.
        summed: dict[int, FloatArray] = {}
        for length in set(lengths):
            acc = np.zeros((size, size))
            term = np.eye(size)
            for _ in range(length):
                acc += term
                term = a @ term
            summed[length] = acc
        # A^m·B for every m inside the longest block, the oldest step last.
        longest = max(lengths)
        a_m_b = np.zeros((longest, size, count))
        vec = b.copy()
        for m in range(longest):
            a_m_b[m] = vec
            vec = a @ vec
        self._a_m_b = a_m_b
        # A^(end_i), the sum of A^j below end_i, and A^(end_i - end_b).
        to_end = np.zeros((n, size, size))
        sum_to_end = np.zeros((n, size, size))
        between = np.zeros((n, n, size, size))
        acc = np.eye(size)
        total = np.zeros((size, size))
        for i, length in enumerate(lengths):
            total = total + acc @ summed[length]
            acc = power[length] @ acc
            to_end[i] = acc
            sum_to_end[i] = total
            between[i, i] = np.eye(size)
            if i:
                between[i, :i] = np.einsum(
                    "kl,blm->bkm", power[length], between[i - 1, :i]
                )
        self._to_end = to_end
        self._sum_to_end = sum_to_end
        self._between = between
        # What a constant unit heat input in every block gives at each end.
        full_blocks = np.array([summed[length] @ b for length in lengths])
        self._steady_gain = self._per_heat(between, full_blocks)
        # Differences between consecutive blocks, the first against the
        # heat input applied before the plan, radiator by radiator.
        diff = np.kron(np.eye(n) - np.eye(n, k=-1), np.eye(count))
        self._move_hessian = 2.0 * W_MOVE * diff.T @ diff

    @staticmethod
    def _per_heat(between: FloatArray, blocks: FloatArray) -> FloatArray:
        """Return the state change at each block's end per unit of each heat input.

        ``blocks`` holds the state change at a block's end per unit of each
        radiator's heat in that block; the heat inputs are ordered by block,
        then radiator.
        """
        n, _, size, _ = between.shape
        count = blocks.shape[-1]
        return np.einsum("ibkl,blj->ibjk", between, blocks).reshape(n, n * count, size)

    def _disturbance(self, outdoor: float, gain: float) -> FloatArray:
        """Return the one-step state change the outdoor and the room's gains add."""
        assert self._model is not None
        model = self._model
        dt = self._dt_min
        w = np.zeros(model.count + 2)
        if model.tau_wall_min > 0.0:
            w[self._room] = dt * gain
            w[self._room + 1] = dt * outdoor / model.tau_wall_min
        else:
            w[self._room] = dt * (gain + outdoor / model.tau_room_min)
        return w

    def _timeline_through(self, last_step: int) -> _Timeline:
        """Return the run's inputs from step 0 through ``last_step``."""
        if self._timeline is not None and len(self._timeline.setpoint) > last_step:
            return self._timeline
        assert self._scenario is not None and self._model is not None
        scenario = self._scenario
        model = self._model
        # Twice what is asked for, so the timeline is rebuilt a few times
        # over a run at most.
        count = 2 * last_step + 2
        t_s = np.asarray(np.arange(count) * self._step_s, dtype=np.float64)
        sensor = scenario.sensor_params or REALISTIC_SENSOR_PARAMS
        calibration = np.asarray(
            sensor.bias_K + sensor.drift_K_per_h * t_s / 3600.0, dtype=np.float64
        )
        setpoint = np.empty(count)
        outdoor = np.empty(count)
        gain = np.empty(count)
        flow = np.empty(count)
        window = np.zeros(count, dtype=bool)
        delivered = np.ones(count, dtype=bool)
        size = model.count + 2
        free = np.empty((count, size))
        for k in range(count):
            t = float(t_s[k])
            setpoint[k] = scenario.setpoint_schedule(t)
            outdoor[k] = scenario.outdoor_schedule(t)
            flow[k] = (
                model.T_water
                if scenario.flow_temperature_schedule is None
                else scenario.flow_temperature_schedule(t)
            )
            if scenario.window_open_schedule is not None:
                window[k] = scenario.window_open_schedule(t)
            if scenario.heat_delivery_schedule is not None:
                delivered[k] = scenario.heat_delivery_schedule(t)
            sun = (
                0.0
                if scenario.solar_intensity_schedule is None
                else scenario.solar_intensity_schedule(t)
            )
            gain[k] = sun * scenario.solar_max_K_per_min - (
                scenario.window_loss_K_per_min if window[k] else 0.0
            )
        # The command that reaches the radiator at k was issued with the
        # window as it was ``delay`` steps before.
        issued_open = np.zeros(count, dtype=bool)
        issued_open[self._delay_steps :] = window[: count - self._delay_steps]
        available = (delivered & ~issued_open).astype(np.float64)
        a = self._a
        dt = self._dt_min
        room = self._room
        if model.tau_wall_min > 0.0:
            room_in = dt * gain
            wall_in = dt * outdoor / model.tau_wall_min
        else:
            room_in = dt * (gain + outdoor / model.tau_room_min)
            wall_in = np.zeros(count)
        x = np.zeros(size)
        for k in range(count):
            free[k] = x
            x = a @ x
            x[room] += room_in[k]
            x[room + 1] += wall_in[k]
        self._timeline = _Timeline(
            setpoint=setpoint,
            calibration=calibration,
            outdoor=outdoor,
            gain=gain,
            flow_temperature=flow,
            window_open=window,
            delivered=delivered,
            heat_available=available,
            free_response=free,
            # The metrics see the scored phase up to the run's last sample;
            # what the plan predicts beyond it is not scored.
            scored=(t_s >= scenario.transient_start_s)
            & (t_s <= scenario.duration_minutes * 60.0 + 1e-6),
            t_s=t_s,
        )
        return self._timeline

    # --- Control ---

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Apply the plan, solving it again every :data:`REPLAN_S`."""
        run = self._run
        model = self._model
        if run is None or model is None:
            raise RuntimeError("the oracle runs only on a simulation it observes")
        k = round(ctx.t / self._step_s)
        d = self._delay_steps
        timeline = self._timeline_through(k + d + self._horizon + 1)
        x = _state_of(run.plant)
        if d:
            x = self._advance_through_pipe(x, k, timeline)
        arrival = k + d
        if self._needs_plan(k, timeline):
            outlook = (
                self._held_outlook(x, k, arrival, timeline)
                if self.objective == "tracking"
                else self._clairvoyant_outlook(x, arrival, timeline)
            )
            self._plan = self._solve(x, outlook)
            self._plan_step = k
            self._planned_inputs = self._inputs(k, timeline)
        plan = self._plan
        assert plan is not None
        block = int(np.searchsorted(self._block_end, k - self._plan_step, side="right"))
        heat = plan.heat[block]
        actuators = list(run.actuators)
        if ctx.window_open or not timeline.heat_available[arrival]:
            # The radiators take no heat from this command: keep the valves.
            return _output([actuator.applied_percent for actuator in actuators], {})
        self._heat_applied = heat.copy()
        headroom = model.gain * (timeline.flow_temperature[arrival] - x[: model.count])
        flows: list[float] = []
        commands: list[float] = []
        for i, actuator in enumerate(actuators):
            if headroom[i] <= 0.0:
                # A radiator at or above the flow temperature takes no heat
                # at any opening, and an open valve would cool it: the
                # plan's heat is never negative, so the valve closes.
                flow = 0.0
            else:
                # The flow that delivers the block's heat at the radiator's
                # present temperature: the plan's heat, step by step, up to
                # what a full valve gives.
                flow = max(0.0, min(1.0, float(heat[i]) / headroom[i]))
            floor = float(self._floors[i])
            if 0.0 < flow < floor:
                # Below its deadband the valve stays shut: the nearer of
                # shut and the least opening it takes.
                flow = floor if flow >= floor / 2.0 else 0.0
            command = actuator.command_for_flow(flow)
            if flow > 0.0 and floor > 0.0:
                command = max(command, float(self._floor_commands[i]))
            flows.append(flow)
            commands.append(command)
        return _output(
            commands,
            {
                "heat_plan": round(float(heat.sum()), 3),
                "flow": round(sum(flows) / len(flows), 4),
            },
        )

    @staticmethod
    def _inputs(k: int, timeline: _Timeline) -> tuple[float, ...]:
        return (
            float(timeline.setpoint[k] - timeline.calibration[k]),
            float(timeline.outdoor[k]),
            float(timeline.gain[k]),
            float(timeline.flow_temperature[k]),
            float(timeline.window_open[k]),
            float(timeline.delivered[k]),
        )

    def _needs_plan(self, k: int, timeline: _Timeline) -> bool:
        """Return whether to plan at step ``k``.

        Every :data:`REPLAN_S`, and as soon as a window opens or closes or
        the heat source pauses or resumes, so that no block of the plan
        straddles a step in the heat the radiators can take. The
        ``tracking`` run also plans again as soon as any other input it
        holds has moved, since it cannot see that coming.
        """
        if self._plan is None or k - self._plan_step >= self._replan_steps:
            return True
        setpoint, outdoor, gain, flow, window, delivered = self._planned_inputs
        now = self._inputs(k, timeline)
        if now[4] != window or now[5] != delivered:
            return True
        if self.objective != "tracking":
            return False
        assert self._scenario is not None
        sun_step = _REPLAN_SUN * self._scenario.solar_max_K_per_min
        return (
            abs(now[0] - setpoint) > _REPLAN_SETPOINT_K
            or abs(now[1] - outdoor) > _REPLAN_OUTDOOR_K
            or abs(now[2] - gain) > sun_step
            or abs(now[3] - flow) > _REPLAN_FLOW_K
        )

    def _step_rows(
        self, free: FloatArray, available: FloatArray
    ) -> tuple[FloatArray, FloatArray]:
        """Return the state and its gains at the end of each inner step.

        ``free`` holds the state without heat input after each step of the
        first rows, ``available`` whether each step's heat reaches the
        radiators; the gains are the state change per unit of each heat
        input, ordered by block, then radiator.
        """
        count = self._b.shape[1]
        inputs = len(self._block_len) * count
        steps = len(self._heat_block)
        gains = np.zeros((steps, len(self._a), inputs))
        g = np.zeros((len(self._a), inputs))
        for j in range(steps):
            g = self._a @ g
            first = self._heat_block[j] * count
            g[:, first : first + count] += self._b * available[j]
            gains[j] = g
        rows = self._step_ends - 1
        return free[rows], np.transpose(gains[rows], (0, 2, 1))

    def _advance_through_pipe(
        self, x: FloatArray, k: int, timeline: _Timeline
    ) -> FloatArray:
        """Return the state when the next command reaches the radiator."""
        assert self._run is not None and self._model is not None
        plant = self._run.plant
        assert isinstance(plant, TwoStatePlant)
        gain = self._model.gain
        free = timeline.free_response
        for j, u in enumerate(plant.flows_in_transit(self._step_s)):
            i = k + j
            heat = (
                gain * u * (timeline.flow_temperature[i] - x[: len(gain)])
                if timeline.delivered[i]
                else np.zeros(len(gain))
            )
            # The free response advances by A·Z + w, so w = Z[i+1] − A·Z[i].
            x = self._a @ (x - free[i]) + self._b @ heat + free[i + 1]
        return x

    def _clairvoyant_outlook(
        self, x0: FloatArray, origin: int, timeline: _Timeline
    ) -> _Outlook:
        """Return the outlook from ``origin`` with the run's whole future known."""
        n = len(self._block_len)
        ends = origin + self._block_end
        starts = ends - self._block_len
        free = (
            np.einsum("ikl,l->ik", self._to_end, x0 - timeline.free_response[origin])
            + timeline.free_response[ends]
        )
        mask = timeline.heat_available
        g = np.empty((n, *self._b.shape))
        for b in range(n):
            g[b] = np.einsum(
                "mkj,m->kj",
                self._a_m_b[self._block_len[b] - 1 :: -1],
                mask[starts[b] : ends[b]],
            )
        idle = np.array(
            [not mask[s:e].any() for s, e in zip(starts, ends, strict=True)]
        )
        steps = len(self._heat_block)
        zero_state = timeline.free_response[origin]
        step_free = np.empty((steps, len(x0)))
        departure = x0 - zero_state
        for j in range(steps):
            departure = self._a @ departure
            step_free[j] = departure + timeline.free_response[origin + j + 1]
        step_free, step_gain = self._step_rows(step_free, mask[origin : origin + steps])
        at = origin + self._step_ends
        return _Outlook(
            free=free,
            gain=self._per_heat(self._between, g),
            setpoint=timeline.setpoint[ends],
            flow_end=timeline.flow_temperature[ends],
            flow_start=timeline.flow_temperature[starts],
            idle=idle,
            scored=timeline.scored[ends],
            t_end=timeline.t_s[ends],
            step_free=step_free,
            step_gain=step_gain,
            step_setpoint=timeline.setpoint[at],
            step_scored=timeline.scored[at],
            step_t=timeline.t_s[at],
        )

    def _held_outlook(
        self, x0: FloatArray, k: int, origin: int, timeline: _Timeline
    ) -> _Outlook:
        """Return the outlook from ``origin`` with every input held at step ``k``."""
        n = len(self._block_len)
        w = self._disturbance(float(timeline.outdoor[k]), float(timeline.gain[k]))
        free = np.einsum("ikl,l->ik", self._to_end, x0) + np.einsum(
            "ikl,l->ik", self._sum_to_end, w
        )
        available = bool(timeline.delivered[k] and not timeline.window_open[k])
        flow = np.full(n, float(timeline.flow_temperature[k]))
        steps = len(self._heat_block)
        step_free = np.empty((steps, len(x0)))
        x = x0
        for j in range(steps):
            x = self._a @ x + w
            step_free[j] = x
        step_free, step_gain = self._step_rows(
            step_free, np.full(steps, float(available))
        )
        setpoint = float(timeline.setpoint[k] - timeline.calibration[k])
        return _Outlook(
            free=free,
            gain=self._steady_gain if available else np.zeros_like(self._steady_gain),
            # It holds the room where the sensor reads the setpoint, as a
            # controller must that cannot see the sensor's calibration error.
            setpoint=np.full(n, setpoint),
            flow_end=flow,
            flow_start=flow,
            idle=np.full(n, not available),
            # Without foresight there is no scored phase to aim at.
            scored=np.zeros(n, dtype=bool),
            t_end=timeline.t_s[origin] + self._block_end * self._step_s,
            step_free=step_free,
            step_gain=step_gain,
            step_setpoint=np.full(len(self._step_ends), setpoint),
            step_scored=np.zeros(len(self._step_ends), dtype=bool),
            step_t=timeline.t_s[origin] + self._step_ends * self._step_s,
        )

    def _band_weights(
        self, t: FloatArray, hours: FloatArray, scored: BoolArray
    ) -> FloatArray:
        """Return the weight of a K outside the band in states at times ``t``.

        Each state stands for ``hours`` of the discomfort integral.
        """
        weights = W_DISCOMFORT * hours
        if self.objective == "tracking":
            return weights
        weights = weights * np.where(scored, 1.0, W_BEFORE_SCORED)
        if self.objective != "settling":
            return weights
        assert self._scenario is not None
        start = self._scenario.transient_start_s
        # The share of the window gone by, the settling metric's weight.
        elapsed = (t - start) / max(self._settling_end_s - start, self._step_s)
        # A state reached as the setpoint moves is held to the new one.
        in_window = scored & (t < self._settling_end_s)
        # Scored states after the window weigh as the unscored ones do;
        # those already carry that weight.
        after = scored & (t >= self._settling_end_s)
        return weights * np.where(
            in_window,
            np.maximum(W_SETTLING * elapsed, W_DISCOMFORT),
            np.where(after, W_BEFORE_SCORED, 1.0),
        )

    def _solve(self, x0: FloatArray, outlook: _Outlook) -> _Plan:
        """Return the plan from state ``x0`` under ``outlook``.

        Where a valve has a deadband, the plan is solved once without it,
        then again with each block of that valve held shut or at least at
        its least opening, whichever the first plan was nearer; if that
        second programme has no solution, the first plan stands and
        :meth:`step` rounds what falls inside the deadband.
        """
        plan = self._solve_with(x0, outlook, None)
        if not self._floors.any():
            return plan
        assert self._model is not None
        # The heat each valve gives at its least opening, at each block's end.
        least = (
            self._floors
            * self._model.gain
            * np.maximum(outlook.flow_end[:, None] - plan.rad_end, 0.0)
        )
        has_floor = (self._floors > 0.0)[None, :] & ~outlook.idle[:, None]
        shut = has_floor & (plan.heat < least / 2.0)
        floored = has_floor & ~shut
        try:
            return self._solve_with(x0, outlook, (shut, floored))
        except RuntimeError:
            return plan

    def _solve_with(
        self,
        x0: FloatArray,
        outlook: _Outlook,
        pattern: tuple[BoolArray, BoolArray] | None,
    ) -> _Plan:
        """Return the plan from state ``x0`` under ``outlook``.

        ``pattern`` holds, per block and radiator, which valves stay shut
        and which open at least to their least opening; ``None`` leaves
        every heat input free between zero and a full valve.
        """
        assert self._model is not None
        model = self._model
        gain = model.gain
        count = model.count
        n = len(self._block_len)
        inputs = n * count
        gains = outlook.gain
        room_gain = gains[:, :, self._room]
        rad_free = outlook.free[:, :count]
        error_free = outlook.free[:, self._room] - outlook.setpoint
        hours = self._block_hours
        scored = outlook.scored
        n_scored = int(scored.sum())
        any_scored = n_scored > 0 or bool(outlook.step_scored.any())
        overshoot_weight = (
            W_OVERSHOOT_FIRST if self.objective == "overshoot" else W_OVERSHOOT_TIE
        )

        step_gain = outlook.step_gain[:, :, self._room]
        step_error = outlook.step_free[:, self._room] - outlook.step_setpoint
        step_scored = outlook.step_scored
        m = len(step_error)
        m_scored = int(step_scored.sum())

        # Variables: heat per block and radiator, slack beyond the band at
        # each block's end and at each inner step, and the scored overshoot.
        nv = inputs + n + m + 1
        hessian = np.zeros((nv, nv))
        linear = np.zeros(nv)
        weighted = room_gain.T * hours
        hessian[:inputs, :inputs] = (
            2.0 * W_TRACKING * weighted @ room_gain + self._move_hessian
        )
        linear[:inputs] = 2.0 * W_TRACKING * weighted @ error_free + (
            W_HEAT * self._heat_hours
        )
        linear[:count] -= 2.0 * W_MOVE * self._heat_applied
        band_weights = np.concatenate(
            [
                self._band_weights(outlook.t_end, self._slack_hours, scored),
                self._band_weights(
                    outlook.step_t, np.full(m, self._step_s / 3600.0), step_scored
                ),
            ]
        )
        linear[inputs:-1] = band_weights
        hessian[inputs:-1, inputs:-1] = np.diag(2.0 * _SLACK_CURVATURE * band_weights)
        linear[-1] = overshoot_weight if any_scored else 0.0
        hessian[-1, -1] = 2.0 * _SLACK_CURVATURE * overshoot_weight

        eye = np.eye(n)
        step_eye = np.eye(m)
        band = COMFORT_BAND_K - _BAND_MARGIN_K
        zeros_nm = np.zeros((n, m))
        zeros_mn = np.zeros((m, n))
        # Row b of select[j] picks radiator j's heat in block b.
        select = [np.kron(eye, np.eye(count)[j : j + 1]) for j in range(count)]
        others = nv - inputs
        heat_rows: list[FloatArray] = []
        heat_upper_rows: list[FloatArray] = []
        heat_lower_rows: list[FloatArray] = []
        # heat_b <= gain * (T_water - T_rad) at each block's end and, after
        # the first, its start. A radiator left hotter than the flow, as
        # under a sun held for the whole horizon, takes no heat: zero, not
        # a bound nothing could meet.
        for j in range(count):
            heat_rows.append(gain[j] * gains[:, :, j] + select[j])
            heat_upper_rows.append(
                gain[j] * np.maximum(outlook.flow_end - rad_free[:, j], 0.0)
            )
        for j in range(count):
            heat_rows.append(gain[j] * gains[:-1, :, j] + select[j][1:])
            heat_upper_rows.append(
                gain[j] * np.maximum(outlook.flow_start[1:] - rad_free[:-1, j], 0.0)
            )
        heat_lower_rows = [np.full(len(u), -_INF) for u in heat_upper_rows]
        heat_upper = np.full((n, count), _INF)
        heat_upper[0] = np.maximum(0.0, gain * (outlook.flow_start[0] - x0[:count]))
        heat_upper[outlook.idle] = 0.0
        if pattern is not None:
            shut, floored = pattern
            heat_upper[shut] = 0.0
            for j in range(count):
                on = floored[:, j]
                if not on.any():
                    continue
                # heat_b >= floor * gain * (T_water - T_rad) at the block's end.
                least = self._floors[j] * gain[j]
                heat_rows.append(select[j][on] + least * gains[on, :, j])
                heat_lower_rows.append(least * (outlook.flow_end[on] - rad_free[on, j]))
                heat_upper_rows.append(np.full(int(on.sum()), _INF))
        rows = np.vstack(
            [
                # e_i - s_i <= band and e_i + s_i >= -band, at block ends
                # and at the inner steps.
                np.hstack([room_gain, -eye, zeros_nm, np.zeros((n, 1))]),
                np.hstack([room_gain, eye, zeros_nm, np.zeros((n, 1))]),
                np.hstack([step_gain, zeros_mn, -step_eye, np.zeros((m, 1))]),
                np.hstack([step_gain, zeros_mn, step_eye, np.zeros((m, 1))]),
                # e_i <= z in the scored phase.
                np.hstack(
                    [
                        room_gain[scored],
                        np.zeros((n_scored, n + m)),
                        -np.ones((n_scored, 1)),
                    ]
                ),
                np.hstack(
                    [
                        step_gain[step_scored],
                        np.zeros((m_scored, n + m)),
                        -np.ones((m_scored, 1)),
                    ]
                ),
                *(
                    np.hstack([heat_row, np.zeros((len(heat_row), others))])
                    for heat_row in heat_rows
                ),
            ]
        )
        upper = np.concatenate(
            [
                band - error_free,
                np.full(n, _INF),
                band - step_error,
                np.full(m, _INF),
                -error_free[scored],
                -step_error[step_scored],
                *heat_upper_rows,
            ]
        )
        lower = np.concatenate(
            [
                np.full(n, -_INF),
                -band - error_free,
                np.full(m, -_INF),
                -band - step_error,
                np.full(n_scored + m_scored, -_INF),
                *heat_lower_rows,
            ]
        )
        # The overshoot starts at zero rather than at a peak the run has
        # already reached: a peak let rise up to an earlier one could still
        # have been kept lower.
        upper_all = np.concatenate([heat_upper.ravel(), np.full(others, _INF), upper])
        lower_all = np.concatenate([np.zeros(nv), lower])
        # The largest weight sets the scale, so the solver sees weights of
        # order one whatever the objective.
        scale = float(np.max(np.abs(linear)))
        solution = self._solve_scaled(
            hessian / scale,
            linear / scale,
            rows,
            upper_all,
            lower_all,
            self._warm_start(
                outlook, room_gain, error_free, step_gain, step_error, heat_upper
            ),
        )
        flat = np.maximum(solution[:inputs], 0.0)
        heat = flat.reshape(n, count)
        rad_end = rad_free + np.einsum("ihk,h->ik", gains[:, :, :count], flat)
        return _Plan(heat=heat, t_end=outlook.t_end, rad_end=rad_end)

    def _warm_start(
        self,
        outlook: _Outlook,
        room_gain: FloatArray,
        error_free: FloatArray,
        step_gain: FloatArray,
        step_error: FloatArray,
        heat_upper: FloatArray,
    ) -> FloatArray | None:
        """Return the previous plan on the new blocks, to start the solver from.

        Each new block takes the heat the previous plan has at its middle,
        and the slacks and overshoot follow from it; a plan solved from
        there needs a fraction of the iterations.
        """
        previous = self._plan
        if previous is None:
            return None
        middle = outlook.t_end - 0.5 * self._block_hours * 3600.0
        index = np.minimum(
            np.searchsorted(previous.t_end, middle, side="right"),
            len(previous.heat) - 1,
        )
        heat = np.minimum(previous.heat[index], heat_upper).ravel()
        error = error_free + room_gain @ heat
        inner = step_error + step_gain @ heat
        slack = np.maximum(np.abs(np.concatenate([error, inner])) - COMFORT_BAND_K, 0.0)
        overshoot = max(
            0.0,
            float(np.max(error[outlook.scored], initial=0.0)),
            float(np.max(inner[outlook.step_scored], initial=0.0)),
        )
        return np.concatenate([heat, slack, [overshoot]])

    def _solve_scaled(
        self,
        hessian: FloatArray,
        linear: FloatArray,
        rows: FloatArray,
        upper: FloatArray,
        lower: FloatArray,
        start: FloatArray | None,
    ) -> FloatArray:
        """Solve the programme; on a degenerate cycle, again with other settings.

        ``start`` is a guess of the solution the solver starts from.

        Raises
        ------
        RuntimeError
            If no solve finds the optimum.
        """
        sense = np.zeros(len(upper), dtype=np.int32)
        exitflag = 0
        warm: dict[str, Any] = {} if start is None else {"primal_start": start}
        # A degenerate programme can make the active set cycle: proximal
        # steps, and then a longer tolerance of cycling, get it through.
        for settings in (warm, {"eps_prox": 1e-6}, {"cycle_tol": 50}):
            solution, _cost, exitflag, _info = self._daqp.solve(
                hessian, linear, rows, upper, lower, sense.copy(), **settings
            )
            if exitflag in (1, 2):
                return np.asarray(solution, dtype=np.float64)
        raise RuntimeError(f"the oracle's plan failed (daqp exit flag {exitflag})")

    def export_state(self) -> dict[str, Any]:
        """Return an empty state: the reference keeps nothing worth persisting."""
        return {}


def _output(commands: list[float], diagnostics: dict[str, Any]) -> BenchmarkOutput:
    """Return one command per TRV; a single TRV's as the valve command."""
    if len(commands) == 1:
        return BenchmarkOutput(valve_percent=commands[0], diagnostics=diagnostics)
    return BenchmarkOutput(
        valve_percent=sum(commands) / len(commands),
        valve_percent_per_trv=tuple(commands),
        diagnostics=diagnostics,
    )
