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
    next moves: inside that window, being outside the band weighs the more
    the later it is, so the run enters the band early and keeps it there
    to the window's end; after the window comfort only breaks ties.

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

The band and the overshoot hold at the end of every block, and at every
simulator step the plan runs before its next solve or reaches soon after
(:data:`STEP_ROWS_S`): the room keeps warming for a while after the valve
closes, and a peak between two block ends would otherwise go unseen.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal, Protocol

import numpy as np
from numpy.typing import NDArray

from ..actuator import Actuator
from ..metrics import COMFORT_BAND_K
from ..plant import PlantParams, TwoStatePlant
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
#: window, relative to discomfort, at the window's start; it doubles by the
#: window's end, so a late exit from the band costs more than an early one.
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

    The end of the run when it never does; settling is measured up to then.
    """
    start = scenario.transient_start_s
    end = scenario.duration_minutes * 60.0
    setpoint = scenario.setpoint_schedule(start)
    t = start + step_s
    while t <= end:
        if scenario.setpoint_schedule(t) != setpoint:
            return t
        t += step_s
    return end


class ObservedRun(Protocol):
    """The simulation a reference reads its state from."""

    @property
    def plant(self) -> TwoStatePlant:
        """The simulated room and radiator."""
        ...

    @property
    def actuator(self) -> Actuator:
        """The simulated valve."""
        ...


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
    """The heat input per block, and whether it is all a full valve gives."""

    heat: FloatArray
    full: BoolArray
    # When each block ends, in seconds of the run.
    t_end: FloatArray


class IdealOracleAdapter:
    """Receding-horizon optimiser on the true plant; see the module docstring.

    The runner hands it the simulation through :meth:`observe_run` before
    the first step; it holds no history of its own, so it needs no day of
    holding before a scenario.
    """

    family: ControllerFamily = "valve"

    def __init__(
        self, plant_params: PlantParams | None = None, objective: Objective = "tracking"
    ) -> None:
        # The plant the reference is built for; the run it observes must
        # simulate the same one.
        self._params = plant_params
        self.objective: Objective = objective
        self.name: str = (
            "ideal_oracle" if objective == "tracking" else f"ideal_oracle:{objective}"
        )
        self._run: ObservedRun | None = None
        self._scenario: ScenarioConfig | None = None
        self._step_s = 30.0
        self._delay_steps = 0
        self._timeline: _Timeline | None = None
        self._plan: _Plan | None = None
        self._plan_step = 0
        self._planned_inputs: tuple[float, ...] = ()
        self._heat_applied = 0.0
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
            If the simulated plant is not the one the reference was built for.
        """
        params = run.plant.params
        if self._params is not None and self._params != params:
            raise ValueError("the oracle observes a plant it was not built for")
        self._params = params
        self._run = run
        self._scenario = scenario
        self._step_s = step_s
        self._delay_steps = len(run.plant.flows_in_transit(step_s))
        self._build_model(params, step_s)
        self._timeline = None
        self._plan = None
        self._settling_end_s = _settling_end(scenario, step_s)
        state = run.plant.state
        flow_temperature = (
            params.T_water
            if scenario.flow_temperature_schedule is None
            else scenario.flow_temperature_schedule(0.0)
        )
        self._heat_applied = (
            params.gain_heater
            * run.actuator.flow_for(run.actuator.applied_percent)
            * (flow_temperature - state.T_rad)
        )

    # --- Model ---

    def _build_model(self, p: PlantParams, step_s: float) -> None:
        """Build the exact one-step matrices of the explicit-Euler plant."""
        dt = step_s / 60.0
        a = np.zeros((3, 3))
        a[0, 0] = 1.0 - dt / p.tau_rad_min
        a[0, 1] = dt / p.tau_rad_min
        a[1, 0] = dt * p.coupling_rad_room / p.tau_room_min
        if p.tau_wall_min > 0.0:
            a[1, 1] = 1.0 - dt * (p.coupling_rad_room + p.r_room_wall) / p.tau_room_min
            a[1, 2] = dt * p.r_room_wall / p.tau_room_min
            a[2, 1] = dt * p.r_room_wall / p.tau_wall_min
            a[2, 2] = 1.0 - dt * (p.r_room_wall + 1.0) / p.tau_wall_min
        else:
            # RC2: the room loses to outdoor directly; the wall row idles.
            a[1, 1] = 1.0 - dt * (p.coupling_rad_room + 1.0) / p.tau_room_min
            a[2, 2] = 1.0
        self._a = a
        self._b = np.array([dt / p.tau_rad_min, 0.0, 0.0])
        self._dt_min = dt

        lengths = [
            max(1, round(block_s / step_s))
            for block_s, count in PLAN_BLOCKS_S
            for _ in range(count)
        ]
        n = len(lengths)
        self._block_len = np.array(lengths)
        self._block_end = np.cumsum(lengths)
        self._block_hours = self._block_len * step_s / 3600.0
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
            acc = np.zeros((3, 3))
            term = np.eye(3)
            for _ in range(length):
                acc += term
                term = a @ term
            summed[length] = acc
        # A^m·B for every m inside the longest block, the oldest step last.
        longest = max(lengths)
        a_m_b = np.zeros((longest, 3))
        vec = self._b.copy()
        for m in range(longest):
            a_m_b[m] = vec
            vec = a @ vec
        self._a_m_b = a_m_b
        # A^(end_i), the sum of A^j below end_i, and A^(end_i - end_b).
        to_end = np.zeros((n, 3, 3))
        sum_to_end = np.zeros((n, 3, 3))
        between = np.zeros((n, n, 3, 3))
        acc = np.eye(3)
        total = np.zeros((3, 3))
        for i, length in enumerate(lengths):
            total = total + acc @ summed[length]
            acc = power[length] @ acc
            to_end[i] = acc
            sum_to_end[i] = total
            between[i, i] = np.eye(3)
            if i:
                between[i, :i] = np.einsum(
                    "kl,blm->bkm", power[length], between[i - 1, :i]
                )
        self._to_end = to_end
        self._sum_to_end = sum_to_end
        self._between = between
        # What a constant unit heat input in every block gives at each end.
        full_blocks = np.array([summed[length] @ self._b for length in lengths])
        self._steady_gain = np.einsum("ibkl,bl->ibk", between, full_blocks)
        # Differences between consecutive blocks, the first against the
        # heat input applied before the plan.
        diff = np.eye(n) - np.eye(n, k=-1)
        self._move_hessian = 2.0 * W_MOVE * diff.T @ diff

    def _disturbance(self, outdoor: float, gain: float) -> FloatArray:
        """Return the one-step state change the outdoor and the room's gains add."""
        assert self._params is not None
        p = self._params
        dt = self._dt_min
        if p.tau_wall_min > 0.0:
            return np.array([0.0, dt * gain, dt * outdoor / p.tau_wall_min])
        return np.array([0.0, dt * (gain + outdoor / p.tau_room_min), 0.0])

    def _timeline_through(self, last_step: int) -> _Timeline:
        """Return the run's inputs from step 0 through ``last_step``."""
        if self._timeline is not None and len(self._timeline.setpoint) > last_step:
            return self._timeline
        assert self._scenario is not None and self._params is not None
        scenario = self._scenario
        p = self._params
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
        free = np.empty((count, 3))
        for k in range(count):
            t = float(t_s[k])
            setpoint[k] = scenario.setpoint_schedule(t)
            outdoor[k] = scenario.outdoor_schedule(t)
            flow[k] = (
                p.T_water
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
        rad = room = wall = 0.0
        rc3 = p.tau_wall_min > 0.0
        for k in range(count):
            free[k] = (rad, room, wall)
            if rc3:
                rad, room, wall = (
                    a[0, 0] * rad + a[0, 1] * room,
                    a[1, 0] * rad + a[1, 1] * room + a[1, 2] * wall + dt * gain[k],
                    a[2, 1] * room + a[2, 2] * wall + dt * outdoor[k] / p.tau_wall_min,
                )
            else:
                rad, room = (
                    a[0, 0] * rad + a[0, 1] * room,
                    a[1, 0] * rad
                    + a[1, 1] * room
                    + dt * (gain[k] + outdoor[k] / p.tau_room_min),
                )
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
            scored=t_s >= scenario.transient_start_s,
            t_s=t_s,
        )
        return self._timeline

    # --- Control ---

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Apply the plan, solving it again every :data:`REPLAN_S`."""
        run = self._run
        params = self._params
        if run is None or params is None:
            raise RuntimeError("the oracle runs only on a simulation it observes")
        k = round(ctx.t / self._step_s)
        d = self._delay_steps
        timeline = self._timeline_through(k + d + self._horizon + 1)
        state = run.plant.state
        wall = state.T_wall if state.T_wall is not None else state.T_room
        x = np.array([state.T_rad, state.T_room, wall])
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
        heat = float(plan.heat[block])
        if ctx.window_open or not timeline.heat_available[arrival]:
            # The radiator takes no heat from this command: keep the valve.
            return BenchmarkOutput(valve_percent=run.actuator.applied_percent)
        self._heat_applied = heat
        headroom = params.gain_heater * (timeline.flow_temperature[arrival] - x[0])
        if headroom <= 0.0 or plan.full[block]:
            # The block's constant heat is what a full valve still gives at
            # its end, so a block planned at it opens the valve fully.
            flow = 1.0
        else:
            flow = max(0.0, min(1.0, heat / headroom))
        return BenchmarkOutput(
            valve_percent=run.actuator.command_for_flow(flow),
            diagnostics={"heat_plan": round(heat, 3), "flow": round(flow, 4)},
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

        Every :data:`REPLAN_S`, and for the ``tracking`` run also as soon
        as an input it holds has moved, since it cannot see that coming.
        """
        if self._plan is None or k - self._plan_step >= self._replan_steps:
            return True
        if self.objective != "tracking":
            return False
        setpoint, outdoor, gain, flow, window, delivered = self._planned_inputs
        now = self._inputs(k, timeline)
        assert self._scenario is not None
        sun_step = _REPLAN_SUN * self._scenario.solar_max_K_per_min
        return (
            abs(now[0] - setpoint) > _REPLAN_SETPOINT_K
            or now[4] != window
            or now[5] != delivered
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
        radiator; the gains are the state change per unit of heat in each
        block.
        """
        n = len(self._block_len)
        steps = len(self._heat_block)
        gains = np.zeros((steps, 3, n))
        g = np.zeros((3, n))
        for j in range(steps):
            g = self._a @ g
            g[:, self._heat_block[j]] += self._b * available[j]
            gains[j] = g
        rows = self._step_ends - 1
        return free[rows], np.transpose(gains[rows], (0, 2, 1))

    def _advance_through_pipe(
        self, x: FloatArray, k: int, timeline: _Timeline
    ) -> FloatArray:
        """Return the state when the next command reaches the radiator."""
        assert self._run is not None and self._params is not None
        gain = self._params.gain_heater
        free = timeline.free_response
        for j, u in enumerate(self._run.plant.flows_in_transit(self._step_s)):
            i = k + j
            heat = (
                gain * u * (timeline.flow_temperature[i] - x[0])
                if timeline.delivered[i]
                else 0.0
            )
            # The free response advances by A·Z + w, so w = Z[i+1] − A·Z[i].
            x = self._a @ (x - free[i]) + self._b * heat + free[i + 1]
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
        g = np.empty((n, 3))
        for b in range(n):
            g[b] = (
                self._a_m_b[self._block_len[b] - 1 :: -1].T @ mask[starts[b] : ends[b]]
            )
        idle = np.array(
            [not mask[s:e].any() for s, e in zip(starts, ends, strict=True)]
        )
        steps = len(self._heat_block)
        zero_state = timeline.free_response[origin]
        step_free = np.empty((steps, 3))
        departure = x0 - zero_state
        for j in range(steps):
            departure = self._a @ departure
            step_free[j] = departure + timeline.free_response[origin + j + 1]
        step_free, step_gain = self._step_rows(step_free, mask[origin : origin + steps])
        at = origin + self._step_ends
        return _Outlook(
            free=free,
            gain=np.einsum("ibkl,bl->ibk", self._between, g),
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
        step_free = np.empty((steps, 3))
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
        # The share of the window gone by, so the weight at most doubles.
        elapsed = (t - start) / max(self._settling_end_s - start, self._step_s)
        # A state reached as the setpoint moves is held to the new one.
        in_window = scored & (t < self._settling_end_s)
        after = t >= self._settling_end_s
        return weights * np.where(
            in_window,
            W_SETTLING * (1.0 + elapsed),
            np.where(after, W_BEFORE_SCORED, 1.0),
        )

    def _solve(self, x0: FloatArray, outlook: _Outlook) -> _Plan:
        """Return the plan from state ``x0`` under ``outlook``."""
        assert self._params is not None
        gain = self._params.gain_heater
        n = len(self._block_len)
        room_gain = outlook.gain[:, :, 1]
        rad_gain = outlook.gain[:, :, 0]
        rad_free = outlook.free[:, 0]
        error_free = outlook.free[:, 1] - outlook.setpoint
        hours = self._block_hours
        scored = outlook.scored
        n_scored = int(scored.sum())
        any_scored = n_scored > 0 or bool(outlook.step_scored.any())
        overshoot_weight = (
            W_OVERSHOOT_FIRST if self.objective == "overshoot" else W_OVERSHOOT_TIE
        )

        step_gain = outlook.step_gain[:, :, 1]
        step_error = outlook.step_free[:, 1] - outlook.step_setpoint
        step_scored = outlook.step_scored
        m = len(step_error)
        m_scored = int(step_scored.sum())

        # Variables: heat per block, slack beyond the band at each block's
        # end and at each inner step, and the scored overshoot.
        nv = 2 * n + m + 1
        hessian = np.zeros((nv, nv))
        linear = np.zeros(nv)
        weighted = room_gain.T * hours
        hessian[:n, :n] = 2.0 * W_TRACKING * weighted @ room_gain + self._move_hessian
        linear[:n] = 2.0 * W_TRACKING * weighted @ error_free + W_HEAT * hours
        linear[0] -= 2.0 * W_MOVE * self._heat_applied
        band_weights = np.concatenate(
            [
                self._band_weights(outlook.t_end, self._slack_hours, scored),
                self._band_weights(
                    outlook.step_t, np.full(m, self._step_s / 3600.0), step_scored
                ),
            ]
        )
        linear[n:-1] = band_weights
        hessian[n:-1, n:-1] = np.diag(2.0 * _SLACK_CURVATURE * band_weights)
        linear[-1] = overshoot_weight if any_scored else 0.0
        hessian[-1, -1] = 2.0 * _SLACK_CURVATURE * overshoot_weight

        eye = np.eye(n)
        step_eye = np.eye(m)
        band = COMFORT_BAND_K - _BAND_MARGIN_K
        zeros_nm = np.zeros((n, m))
        zeros_mn = np.zeros((m, n))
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
                # heat_b <= gain * (T_water - T_rad) at each block's end and,
                # after the first, its start.
                np.hstack([gain * rad_gain + eye, np.zeros((n, n + m + 1))]),
                np.hstack(
                    [gain * rad_gain[:-1] + eye[1:], np.zeros((n - 1, n + m + 1))]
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
                # A radiator left hotter than the flow, as under a sun held
                # for the whole horizon, takes no heat: zero, not a bound
                # nothing could meet.
                gain * np.maximum(outlook.flow_end - rad_free, 0.0),
                gain * np.maximum(outlook.flow_start[1:] - rad_free[:-1], 0.0),
            ]
        )
        lower = np.concatenate(
            [
                np.full(n, -_INF),
                -band - error_free,
                np.full(m, -_INF),
                -band - step_error,
                np.full(len(upper) - 2 * (n + m), -_INF),
            ]
        )
        heat_upper = np.full(n, _INF)
        heat_upper[0] = max(0.0, gain * (outlook.flow_start[0] - x0[0]))
        heat_upper[outlook.idle] = 0.0
        # The overshoot starts at zero rather than at a peak the run has
        # already reached: a peak let rise up to an earlier one could still
        # have been kept lower.
        upper_all = np.concatenate([heat_upper, np.full(n + m + 1, _INF), upper])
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
        heat = np.maximum(solution[:n], 0.0)
        # A block planned at what a full valve gives opens the valve fully.
        rad_end = rad_free + rad_gain @ heat
        rad_start = np.concatenate([[x0[0]], rad_end[:-1]])
        limit = gain * np.minimum(
            outlook.flow_end - rad_end, outlook.flow_start - rad_start
        )
        full = (heat >= limit - 1e-6 * np.maximum(limit, 1.0)) & ~outlook.idle
        return _Plan(heat=heat, full=full, t_end=outlook.t_end)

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
        heat = np.minimum(previous.heat[index], heat_upper)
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
