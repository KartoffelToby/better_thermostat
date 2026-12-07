"""Oscillation margin: how much faster than its prior a room may be.

Each controller row runs against a clean RC2 room of the model class of the
MPC v2 prior: the room takes the prior's radiator time constant, heater gain,
coupling and flow temperature, and only its room time constant is the
prior's divided by a ratio. The sensor reports every minute without noise,
the TRV reports its radiator, and the valve is linear. The setpoint steps
from 19 to 21 °C after 4 h at 5 °C outdoors; hours 12 to 20 are judged.

A row without an MPC v2 prior is measured against the default prior
``make_plant_prior()``.

The margin is reported apart from the benchmark score. Run with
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

#: A late window whose room swing reaches this is moving, not settled.
ROOM_SWING_THRESHOLD_KELVIN = 0.04
#: A valve that spans this many percentage points is cycling, not dithering
#: by one whole percent around its holding position.
VALVE_SWING_THRESHOLD_PERCENT = 4.0
#: The room swing of the second half of the window over that of the first
#: half; a cycle that keeps at least this share is sustained, not decaying.
SUSTAINED_SWING_SHARE = 0.5


@dataclass(frozen=True)
class LateWindow:
    """What the room and valve do in the judged window.

    Attributes
    ----------
    room_swing_kelvin : float
        Highest minus lowest true room temperature in the window.
    early_room_swing_kelvin : float
        The same over the first half of the window.
    late_room_swing_kelvin : float
        The same over the second half of the window.
    valve_swing_percent : float
        Widest minus narrowest valve command in the window.
    valve_travel_percent_per_hour : float
        Summed absolute valve moves per hour of the window.
    """

    room_swing_kelvin: float
    early_room_swing_kelvin: float
    late_room_swing_kelvin: float
    valve_swing_percent: float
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
    early = [room for t, room, _ in samples if t < middle_seconds]
    late = [room for t, room, _ in samples if t >= middle_seconds]
    if len(early) < 2 or len(late) < 2:
        raise ValueError("the window needs at least two samples in each half")
    rooms = [room for _, room, _ in samples]
    valves = [valve for _, _, valve in samples]
    hours = (samples[-1][0] - samples[0][0]) / 3600.0
    travel = sum(abs(b - a) for a, b in zip(valves, valves[1:]))
    return LateWindow(
        room_swing_kelvin=max(rooms) - min(rooms),
        early_room_swing_kelvin=max(early) - min(early),
        late_room_swing_kelvin=max(late) - min(late),
        valve_swing_percent=max(valves) - min(valves),
        valve_travel_percent_per_hour=travel / hours,
    )


def is_sustained_oscillation(window: LateWindow) -> bool:
    """Return whether the window shows a sustained limit cycle.

    All three must hold: the room swings by at least
    :data:`ROOM_SWING_THRESHOLD_KELVIN`, the valve spans at least
    :data:`VALVE_SWING_THRESHOLD_PERCENT`, and the second half of the window
    keeps at least :data:`SUSTAINED_SWING_SHARE` of the first half's room
    swing. Valve travel is not part of the test: a valve that alternates
    between two neighbouring whole percents travels several points an hour
    while the room stays settled.
    """
    return (
        window.room_swing_kelvin >= ROOM_SWING_THRESHOLD_KELVIN
        and window.valve_swing_percent >= VALVE_SWING_THRESHOLD_PERCENT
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


def prior_of(adapter: ControllerAdapter) -> PriorPlant:
    """Return the adapter's MPC v2 prior, or the default prior without one."""
    if isinstance(adapter, MpcV2Adapter):
        return adapter.prior_plant
    return make_plant_prior()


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
) -> MarginResult:
    """Measure one controller row over the rooms ``prior τ / ratio``."""
    probe = factory()
    prior = prior_of(probe)
    results = []
    for ratio in ratios:
        room = room_faster_than(prior, ratio)
        series = run_step(factory(), room, step_s)
        window = measure_late_window(series, JUDGE_FROM_SECONDS, DURATION_SECONDS)
        results.append(RatioResult(ratio, room.tau_room_min, window))
    return MarginResult(probe.name, prior.tau_room_min, tuple(results))


def _format_ratio(ratio: float) -> str:
    return f"{ratio:g}×"


def render_margin(results: Sequence[MarginResult]) -> str:
    """Render the per-room table and the margin of every row."""
    lines = [
        "controller | prior τ | ratio | room τ | room swing K (early/late) | "
        "valve swing % | valve travel %/h | oscillates",
        "---|---|---|---|---|---|---|---",
    ]
    for margin in results:
        for r in margin.ratios:
            w = r.window
            lines.append(
                f"{margin.controller} | {margin.prior_tau_room_minutes:g} | "
                f"{_format_ratio(r.ratio)} | {r.tau_room_minutes:g} | "
                f"{w.room_swing_kelvin:.2f} ({w.early_room_swing_kelvin:.2f}/"
                f"{w.late_room_swing_kelvin:.2f}) | {w.valve_swing_percent:.0f} | "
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
        lines.append(
            f"{margin.controller} (prior τ {margin.prior_tau_room_minutes:g} min): "
            f"{verdict}"
        )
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
    results = [measure_margin(factories[n], ratios, args.step_s) for n in names]
    print(render_margin(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
