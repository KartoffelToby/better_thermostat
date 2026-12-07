"""Oscillation margin: how much faster than its prior a room may be.

The step scenario, the rooms and the criterion are defined in the section
"Oscillation margin" of ``tests/benchmark/README.md``. The margin is reported
apart from the benchmark score. Run with
``uv run python -m tests.benchmark.stability``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
import sys

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    PlantParams as PriorPlant,
    make_plant_prior,
)

from . import schedules
from .actuator import Actuator, ActuatorParams
from .adapters.base import ControllerAdapter
from .adapters.mpc_v2_adapter import MpcV2Adapter
from .metrics import TimeSeries
from .plant import PlantParams, PlantState, TwoStatePlant
from .runner import (
    ADAPTER_FACTORIES,
    PLANT_AWARE_FACTORIES,
    _drive_adapter,
    _SingleTrvFacade,
    mpc_v2_prior_tau_factories,
)
from .scenarios import InitialConditions, ScenarioConfig
from .sensor import SensorParams

#: Room-faster-than-prior ratios measured by default.
DEFAULT_RATIOS = (1.0, 2.0, 3.0, 4.0, 6.0)
#: Rows measured when no row is named.
DEFAULT_CONTROLLERS = ("mpc_v2", "mpc_v2+cold_start")

SETPOINT_BEFORE = 19.0
SETPOINT_AFTER = 21.0
OUTDOOR_TEMPERATURE = 5.0
SETPOINT_STEP_SECONDS = 4 * 3600.0
DURATION_SECONDS = 20 * 3600.0
JUDGE_FROM_SECONDS = 12 * 3600.0

#: A room move of at least this between two turning points is a swing; a
#: smaller wobble is settled.
ROOM_SWING_THRESHOLD_KELVIN = 0.04
#: A valve move of at least this many percentage points between two turning
#: points is a swing; a smaller one is dither around the holding position.
VALVE_SWING_THRESHOLD_PERCENT = 4.0
#: Reversals of direction a limit cycle shows in the window, in the room and
#: in the valve alike: two full cycles.
MIN_REVERSALS = 4
#: The mean room swing of the second half of the window over that of the
#: first half; a cycle that keeps at least this share is sustained, not
#: decaying.
SUSTAINED_SWING_SHARE = 0.8


def turning_points(values: Sequence[float], hysteresis: float) -> list[int]:
    """Return the indices where ``values`` reverses by at least ``hysteresis``.

    An index is a turning point once the series has moved at least
    ``hysteresis`` past it in the new direction; the extreme the first trend
    starts from is not a reversal.
    """
    points: list[int] = []
    direction = 0
    high = low = 0
    for i, value in enumerate(values):
        if value > values[high]:
            high = i
        if value < values[low]:
            low = i
        if direction >= 0 and values[high] - value >= hysteresis:
            if direction > 0:
                points.append(high)
            direction = -1
            low = i
        elif direction <= 0 and value - values[low] >= hysteresis:
            if direction < 0:
                points.append(low)
            direction = 1
            high = i
    return points


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


@dataclass(frozen=True)
class LateWindow:
    """What the room and valve do in the judged window.

    Attributes
    ----------
    room_swing_kelvin : float
        Highest minus lowest true room temperature in the window.
    early_room_swing_kelvin : float
        Mean room move between successive turning points that end in the
        first half of the window; ``0`` without one.
    late_room_swing_kelvin : float
        The same for the second half of the window.
    room_reversals : int
        Room turning points of at least :data:`ROOM_SWING_THRESHOLD_KELVIN`.
    valve_swing_percent : float
        Widest minus narrowest valve command in the window.
    valve_reversals : int
        Valve turning points of at least :data:`VALVE_SWING_THRESHOLD_PERCENT`.
    valve_travel_percent_per_hour : float
        Summed absolute valve moves per hour of the window.
    """

    room_swing_kelvin: float
    early_room_swing_kelvin: float
    late_room_swing_kelvin: float
    room_reversals: int
    valve_swing_percent: float
    valve_reversals: int
    valve_travel_percent_per_hour: float


def measure_late_window(
    series: TimeSeries, start_seconds: float, end_seconds: float
) -> LateWindow:
    """Measure room and valve over ``start_seconds <= t <= end_seconds``.

    Raises
    ------
    ValueError
        If the window holds fewer than two samples in either half.
    """
    middle_seconds = (start_seconds + end_seconds) / 2.0
    samples = [
        (t, room, valve)
        for t, room, valve in zip(
            series.t_s, series.T_room, series.valve_percent, strict=True
        )
        if start_seconds <= t <= end_seconds
    ]
    if (
        sum(t < middle_seconds for t, _, _ in samples) < 2
        or sum(t >= middle_seconds for t, _, _ in samples) < 2
    ):
        raise ValueError("the window needs at least two samples in each half")
    times = [t for t, _, _ in samples]
    rooms = [room for _, room, _ in samples]
    valves = [valve for _, _, valve in samples]
    room_points = turning_points(rooms, ROOM_SWING_THRESHOLD_KELVIN)
    swings = [
        (times[b], abs(rooms[b] - rooms[a]))
        for a, b in zip(room_points, room_points[1:])
    ]
    hours = (times[-1] - times[0]) / 3600.0
    travel = sum(abs(b - a) for a, b in zip(valves, valves[1:]))
    return LateWindow(
        room_swing_kelvin=max(rooms) - min(rooms),
        early_room_swing_kelvin=_mean([s for t, s in swings if t < middle_seconds]),
        late_room_swing_kelvin=_mean([s for t, s in swings if t >= middle_seconds]),
        room_reversals=len(room_points),
        valve_swing_percent=max(valves) - min(valves),
        valve_reversals=len(turning_points(valves, VALVE_SWING_THRESHOLD_PERCENT)),
        valve_travel_percent_per_hour=travel / hours,
    )


def is_sustained_oscillation(window: LateWindow) -> bool:
    """Return whether the window shows a sustained limit cycle.

    The room and the valve each reverse at least :data:`MIN_REVERSALS`
    times by more than their swing threshold, and the room swings of the
    second half keep at least :data:`SUSTAINED_SWING_SHARE` of those of the
    first half. A monotonic settle has no reversal and a decaying cycle
    loses its swing; valve travel is not part of the test.
    """
    return (
        window.room_reversals >= MIN_REVERSALS
        and window.valve_reversals >= MIN_REVERSALS
        and window.early_room_swing_kelvin > 0.0
        and window.late_room_swing_kelvin
        >= SUSTAINED_SWING_SHARE * window.early_room_swing_kelvin
    )


def room_faster_than(prior: PriorPlant, ratio: float) -> PlantParams:
    """Return the clean RC2 room whose time constant is the prior's / ratio."""
    return PlantParams(
        tau_room_min=prior.tau_room_min / ratio,
        tau_rad_min=prior.tau_rad_min,
        gain_heater=prior.gain_heater,
        coupling_rad_room=prior.coupling_rad_room,
        T_water=prior.T_water,
    )


def prior_of(adapter: ControllerAdapter) -> PriorPlant | None:
    """Return the adapter's MPC v2 prior, or ``None`` without one."""
    if isinstance(adapter, MpcV2Adapter):
        return adapter.prior_plant
    return None


STEP_SCENARIO = ScenarioConfig(
    name="stability_margin",
    description="Setpoint step 19 → 21 °C after 4 h, 5 °C outdoors, clean room",
    duration_minutes=int(DURATION_SECONDS / 60.0),
    initial=InitialConditions(T_room=SETPOINT_BEFORE, T_rad=SETPOINT_BEFORE),
    plant=PlantParams(),
    setpoint_schedule=schedules.step(
        SETPOINT_STEP_SECONDS, SETPOINT_BEFORE, SETPOINT_AFTER
    ),
    outdoor_schedule=schedules.constant(OUTDOOR_TEMPERATURE),
    transient_start_s=SETPOINT_STEP_SECONDS,
    sensor_params=SensorParams(),
    trv_sensor_rad_fraction=1.0,
    actuator_params=ActuatorParams(),
)


def run_step(
    adapter: ControllerAdapter, room: PlantParams, step_s: float
) -> TimeSeries:
    """Drive the adapter through the setpoint step in ``room``."""
    initial = STEP_SCENARIO.initial
    plant = TwoStatePlant(room, PlantState(T_room=initial.T_room, T_rad=initial.T_rad))
    facade = _SingleTrvFacade(plant, Actuator(ActuatorParams()))
    return _drive_adapter(
        adapter,
        facade,
        STEP_SCENARIO,
        step_s,
        DURATION_SECONDS,
        handle_controller_restart=False,
        nominal_flow_temperature=room.T_water,
    )


@dataclass(frozen=True)
class RatioResult:
    """One room of the margin: its ratio, time constant and late window."""

    ratio: float
    tau_room_minutes: float
    window: LateWindow

    @property
    def oscillates(self) -> bool:
        """Whether the late window shows a sustained limit cycle."""
        return is_sustained_oscillation(self.window)


@dataclass(frozen=True)
class MarginResult:
    """The margin of one controller row."""

    controller: str
    prior_tau_room_minutes: float
    ratios: tuple[RatioResult, ...]
    #: Whether the row has an MPC v2 prior of its own; a row without one is
    #: measured in rooms scaled from the default prior.
    has_own_prior: bool = True

    @property
    def stable_up_to(self) -> float | None:
        """Largest tested ratio up to which no room oscillates.

        ``None`` when the slowest tested room already oscillates.
        """
        stable: float | None = None
        for result in sorted(self.ratios, key=lambda r: r.ratio):
            if result.oscillates:
                break
            stable = result.ratio
        return stable


def measure_margin(
    factory: Callable[[], ControllerAdapter],
    ratios: Sequence[float] = DEFAULT_RATIOS,
    step_s: float = 30.0,
    plant_aware_factory: Callable[[PlantParams], ControllerAdapter] | None = None,
) -> MarginResult:
    """Measure one controller row over the rooms ``prior τ / ratio``.

    A row without an MPC v2 prior is measured against ``make_plant_prior()``.
    With ``plant_aware_factory`` every room gets an adapter built for that
    room, as the runner builds the plant-aware rows.
    """
    probe = factory()
    own_prior = prior_of(probe)
    prior = own_prior if own_prior is not None else make_plant_prior()
    results = []
    for ratio in ratios:
        room = room_faster_than(prior, ratio)
        adapter = (
            plant_aware_factory(room) if plant_aware_factory is not None else factory()
        )
        series = run_step(adapter, room, step_s)
        window = measure_late_window(series, JUDGE_FROM_SECONDS, DURATION_SECONDS)
        results.append(RatioResult(ratio, room.tau_room_min, window))
    return MarginResult(
        probe.name, prior.tau_room_min, tuple(results), own_prior is not None
    )


def _format_ratio(ratio: float) -> str:
    return f"{ratio:g}×"


def render_margin(results: Sequence[MarginResult]) -> str:
    """Render the per-room table and the margin of every row."""
    lines = [
        "controller | prior τ | ratio | room τ | room span K | "
        "room swing K (early/late) | room reversals | valve span % | "
        "valve reversals | valve travel %/h | oscillates",
        "---|---|---|---|---|---|---|---|---|---|---",
    ]
    for margin in results:
        for r in margin.ratios:
            w = r.window
            lines.append(
                f"{margin.controller} | {margin.prior_tau_room_minutes:g} | "
                f"{_format_ratio(r.ratio)} | {r.tau_room_minutes:g} | "
                f"{w.room_swing_kelvin:.2f} | {w.early_room_swing_kelvin:.2f}/"
                f"{w.late_room_swing_kelvin:.2f} | {w.room_reversals} | "
                f"{w.valve_swing_percent:.0f} | {w.valve_reversals} | "
                f"{w.valve_travel_percent_per_hour:.1f} | "
                f"{'yes' if r.oscillates else 'no'}"
            )
    lines.append("")
    for margin in results:
        stable = margin.stable_up_to
        tested = max(r.ratio for r in margin.ratios)
        if stable is None:
            verdict = "oscillates at every tested ratio"
        elif stable >= tested:
            verdict = f"stable up to at least {_format_ratio(stable)}"
        else:
            verdict = f"stable up to {_format_ratio(stable)}"
        prior = (
            f"prior τ {margin.prior_tau_room_minutes:g} min"
            if margin.has_own_prior
            else "no prior; rooms scaled from the default "
            f"{margin.prior_tau_room_minutes:g} min"
        )
        lines.append(f"{margin.controller} ({prior}): {verdict}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Measure and print the oscillation margin; return the exit code."""
    parser = argparse.ArgumentParser(
        description=(
            "Largest room-faster-than-prior ratio a controller holds without "
            "a sustained limit cycle."
        )
    )
    parser.add_argument(
        "--controller",
        action="append",
        default=[],
        help=(
            "Registered controller row to measure. Repeat for several. Omit for "
            f"{', '.join(DEFAULT_CONTROLLERS)}, or for none when "
            "--mpc-v2-prior-tau is given."
        ),
    )
    parser.add_argument(
        "--mpc-v2-prior-tau",
        action="append",
        type=float,
        default=[],
        metavar="MINUTES",
        help="Add the row mpc_v2@tau<MINUTES>. Repeat for several.",
    )
    parser.add_argument(
        "--ratio",
        action="append",
        type=float,
        default=[],
        help=(
            "Room-faster-than-prior ratio to measure. Repeat for several. "
            f"Default: {', '.join(f'{r:g}' for r in DEFAULT_RATIOS)}."
        ),
    )
    parser.add_argument("--step-s", type=float, default=30.0, help="Simulator step.")
    args = parser.parse_args(argv)

    values = [*args.mpc_v2_prior_tau, *args.ratio, args.step_s]
    if any(not math.isfinite(v) or v <= 0.0 for v in values):
        print(
            "--mpc-v2-prior-tau, --ratio and --step-s must be finite and > 0",
            file=sys.stderr,
        )
        return 2
    factories = {
        **ADAPTER_FACTORIES,
        **mpc_v2_prior_tau_factories(args.mpc_v2_prior_tau),
    }
    names: list[str] = list(args.controller)
    if not names and not args.mpc_v2_prior_tau:
        names = list(DEFAULT_CONTROLLERS)
    for name in names:
        if name not in ADAPTER_FACTORIES:
            print(f"Unknown controller: {name}", file=sys.stderr)
            return 2
    names.extend(n for n in factories if n not in ADAPTER_FACTORIES and n not in names)
    ratios = tuple(args.ratio) or DEFAULT_RATIOS
    results = [
        measure_margin(factories[n], ratios, args.step_s, PLANT_AWARE_FACTORIES.get(n))
        for n in names
    ]
    print(render_margin(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
