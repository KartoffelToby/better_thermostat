"""Service runs: one controller kept for days, scored day by day.

A scenario run starts every controller after a single day of holding the
room and scores one event, so it scores what a thermostat does in its
first days. A service run keeps one adapter for the whole horizon, as a
room keeps its thermostat: what MPC v2 learns on one day (the heat-loss
rate, a re-identified plant, one controller state per target bucket)
shapes the next. Each day is scored against the reference on the same
day, and the days are reported in periods, so the score after a week of
service sits next to the first day.

Usage::

    uv run python -m tests.benchmark.service_runner \\
        --scenario setback_sine --days 14 --rooms train \\
        --controller mpc_v2 --controller mpc_v2+prior480 --seeds 3 \\
        [--per-day] [--ladder] [--restart-at-day N] [--compare A B] [--jobs N]

The headline is the mean of the last period's score over the measured
rooms, with its interval from a bootstrap over the rooms (seeds averaged
in each room) and each room's regret against the better of TPI and PID
in that room; any other room requested with ``--plant`` (underfloor
heating) is reported beside it as "(assumed)" and ranks nothing. TPI and
PID run in every service run, requested or not, because the regret needs
them. The rooms are the training rooms unless ``--rooms`` or ``--plant``
names others; the holdout rooms only confirm a change decided on the
training rooms.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
import logging
import math
import os
import statistics
import sys

from custom_components.better_thermostat.utils.calibration.mpc_v2.params import (
    make_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.plant import (
    GAIN_HEATER_BOUNDS,
    TAU_ROOM_BOUNDS_MIN,
)

from .adapters.base import ControllerAdapter
from .adapters.mpc_v2_production_adapter import (
    LearningTracePoint,
    MpcV2ProductionAdapter,
)
from .adapters.oracle import IdealOracleAdapter
from .bootstrap import CONFIDENCE, ClusteredBootstrap
from .metrics import MetricValues, TimeSeries, compute_metrics
from .plant import PlantParams
from .reporter import render_comparison
from .runner import (
    ADAPTER_FACTORIES,
    DEFAULT_ROOM_SET,
    FITTED_PLANTS,
    HOLDOUT_RULE,
    ORACLE,
    ORACLE_RUNS,
    PLANT_PROFILES,
    REALISATION_BASE,
    ROOM_HOMES,
    ROOM_SETS,
    _drive_adapter,
    is_measured,
    oracle_objective,
    plant_named,
    reference_metrics,
    start_holding,
)
from .scenarios import ScenarioConfig
from .scoring import PROFILES, DimensionScores, UserProfile, compute_scores
from .service_scenarios import SECONDS_PER_DAY, SERVICE_SCENARIOS

#: The simulator step, in seconds, as in the single-scenario runs.
STEP_SECONDS = 30.0

#: The hours of each day the room is in use and the 10–22 h view covers.
VIEW_START_HOUR = 10.0
VIEW_END_HOUR = 22.0

#: The controllers each room's regret is measured against.
REFERENCE_CONTROLLERS = ("tpi", "pid")

#: A room whose regret exceeds this is flagged with "!".
DEFAULT_REGRET_THRESHOLD = 0.05

#: The rungs of ``--ladder``, from MPC v2 on the input-free prior to MPC v2
#: as it ships; each rung adds one production element to the one before.
LADDER: dict[str, Callable[[], ControllerAdapter]] = {
    "mpc_v2+prior480": ADAPTER_FACTORIES["mpc_v2+prior480"],
    "mpc_v2+cold_start": ADAPTER_FACTORIES["mpc_v2+cold_start"],
    "mpc_v2+bucketed": lambda: MpcV2ProductionAdapter(
        heat_loss_learning=False, reid=False
    ),
    "mpc_v2+bucketed+heat_loss": lambda: MpcV2ProductionAdapter(reid=False),
    "mpc_v2": ADAPTER_FACTORIES["mpc_v2"],
}

SERVICE_FACTORIES: dict[str, Callable[[], ControllerAdapter]] = {
    **ADAPTER_FACTORIES,
    **LADDER,
}


@dataclass(frozen=True)
class DayView:
    """What one day's in-use hours looked like in the room.

    Attributes
    ----------
    mean_abs_error_kelvin : float
        Mean of |room − setpoint| over the hours, in K.
    swing_kelvin : float
        Largest minus smallest room − setpoint over the hours, in K.
    valve_travel_percent : float
        Sum of the valve's moves over the hours, in percentage points.
    """

    mean_abs_error_kelvin: float
    swing_kelvin: float
    valve_travel_percent: float


@dataclass(frozen=True)
class LearningSummary:
    """What MPC v2 learned over the service.

    Attributes
    ----------
    first_accepted_fit_day : float | None
        The day, counted from 0 at the start, of the first accepted
        re-identification; ``None`` when none was accepted.
    tau_room_minutes, gain_heater : float | None
        The plant the last accepted fit adopted.
    clamped : bool
        Whether that fit sits on a bound of the fit range.
    accepted, rejected, insufficient_data : int
        How many fits ended each way.
    heat_loss_rate_per_day : tuple[float, ...]
        The learned heat-loss rate at the end of each day, in K/min.
    """

    first_accepted_fit_day: float | None
    tau_room_minutes: float | None
    gain_heater: float | None
    clamped: bool
    accepted: int
    rejected: int
    insufficient_data: int
    heat_loss_rate_per_day: tuple[float, ...]


@dataclass(frozen=True)
class ServiceResult:
    """One controller's service in one room under one noise seed."""

    controller: str
    plant: str
    seed: int
    day_metrics: tuple[MetricValues, ...]
    day_views: tuple[DayView, ...]
    learning: LearningSummary | None


def simulate_service(
    adapter: ControllerAdapter,
    plant: PlantParams,
    scenario: ScenarioConfig,
    *,
    days: int,
    seed: int,
    restart_at_day: float | None = None,
) -> TimeSeries:
    """Run one adapter through ``days`` of ``scenario`` and return the series.

    The adapter is reset once and kept for the whole horizon, starting from
    the steady state that holds the scenario's first setpoint. A day is
    86400 s on every plant. ``restart_at_day`` restarts the controller from
    what it persists at that day.

    Raises
    ------
    ValueError
        If ``days`` is not positive or the scenario is shorter than ``days``.
    """
    if days < 1:
        raise ValueError(f"days must be at least 1, got {days}")
    if scenario.duration_minutes < days * 24 * 60:
        raise ValueError(
            f"{scenario.name} lasts {scenario.duration_minutes} min, "
            f"shorter than {days} d"
        )
    run_scenario = replace(
        scenario,
        plant=plant,
        noise_seed=seed,
        controller_restart_t_s=(
            None if restart_at_day is None else restart_at_day * SECONDS_PER_DAY
        ),
    )
    facade, holding_valve_percent = start_holding(run_scenario, plant)
    # The last sample sits just before the end, so every day holds the same
    # number of samples.
    return _drive_adapter(
        adapter,
        facade,
        run_scenario,
        STEP_SECONDS,
        days * SECONDS_PER_DAY - STEP_SECONDS,
        handle_controller_restart=restart_at_day is not None,
        nominal_flow_temperature=plant.T_water,
        holding_valve_percent=holding_valve_percent,
    )


def day_metrics(series: TimeSeries, days: int) -> list[MetricValues]:
    """Return each day's metrics, every day scored as a run of its own.

    A day opens at midnight, between the setpoint's moves, so it scores no
    settling.
    """
    out: list[MetricValues] = []
    for day in range(days):
        start = day * SECONDS_PER_DAY
        out.append(
            compute_metrics(
                series.window(start, start + SECONDS_PER_DAY),
                start,
                scores_settling=False,
            )
        )
    return out


def day_views(series: TimeSeries, days: int) -> list[DayView]:
    """Return the 10–22 h view of each day."""
    out: list[DayView] = []
    for day in range(days):
        start = day * SECONDS_PER_DAY
        hours = series.window(
            start + VIEW_START_HOUR * 3600.0, start + VIEW_END_HOUR * 3600.0
        )
        errors = [
            room - setpoint
            for room, setpoint in zip(hours.T_room, hours.T_setpoint, strict=True)
        ]
        valve = hours.valve_percent
        out.append(
            DayView(
                mean_abs_error_kelvin=statistics.fmean(abs(e) for e in errors),
                swing_kelvin=max(errors) - min(errors),
                valve_travel_percent=sum(
                    abs(b - a) for a, b in zip(valve, valve[1:], strict=False)
                ),
            )
        )
    return out


def _on_bound(value: float, bounds: tuple[float, float]) -> bool:
    return any(math.isclose(value, bound, abs_tol=1e-6) for bound in bounds)


def learning_summary(
    trace: Sequence[LearningTracePoint], persisted: dict[str, object], days: int
) -> LearningSummary:
    """Summarise a production adapter's learning trace and persisted fit.

    ``persisted`` is what the adapter exports; the adopted fit is read
    from it, since a fit accepted on the last cycle never reaches a trace
    point of its own.
    """
    statuses = [p.fit_status for p in trace]
    first_accepted = next(
        (p.t / SECONDS_PER_DAY for p in trace if p.fit_status == "accepted"), None
    )
    tau: float | None = None
    gain: float | None = None
    stored_fit = persisted.get("mpc_v2_reid")
    if isinstance(stored_fit, dict):
        tau = float(stored_fit["tau_room_min"])
        gain = float(stored_fit["gain_heater"])
    rates: list[float] = []
    index = 0
    rate = trace[0].heat_loss_rate if trace else math.nan
    for day in range(days):
        end = (day + 1) * SECONDS_PER_DAY
        while index < len(trace) and trace[index].t < end:
            rate = trace[index].heat_loss_rate
            index += 1
        rates.append(rate)
    return LearningSummary(
        first_accepted_fit_day=first_accepted,
        tau_room_minutes=tau,
        gain_heater=gain,
        clamped=(
            tau is not None
            and gain is not None
            and (
                _on_bound(tau, TAU_ROOM_BOUNDS_MIN)
                or _on_bound(gain, GAIN_HEATER_BOUNDS)
            )
        ),
        accepted=statuses.count("accepted"),
        rejected=statuses.count("rejected"),
        insufficient_data=statuses.count("insufficient_data"),
        heat_loss_rate_per_day=tuple(rates),
    )


def run_service(
    adapter_factory: Callable[[], ControllerAdapter],
    plant: PlantParams,
    scenario: ScenarioConfig,
    *,
    days: int,
    seed: int,
    restart_at_day: float | None = None,
    controller: str = "",
    plant_name: str = "",
) -> ServiceResult:
    """Run one controller's service in one room and measure each day.

    Parameters
    ----------
    adapter_factory : Callable[[], ControllerAdapter]
        Builds the controller, once for the whole service.
    plant : PlantParams
        The room.
    scenario : ScenarioConfig
        The schedule, at least ``days`` long.
    days : int
        Days of service.
    seed : int
        Realisation of the room sensor's noise.
    restart_at_day : float | None
        Day at which the controller restarts from what it persists.
    controller, plant_name : str
        The labels the result carries.

    Returns
    -------
    ServiceResult
        The metrics and the 10–22 h view of each day, and what MPC v2
        learned when the controller is the production adapter.
    """
    adapter = adapter_factory()
    series = simulate_service(
        adapter, plant, scenario, days=days, seed=seed, restart_at_day=restart_at_day
    )
    learning: LearningSummary | None = None
    if isinstance(adapter, MpcV2ProductionAdapter):
        learning = learning_summary(
            adapter.learning_trace(), adapter.export_state(), days
        )
    return ServiceResult(
        controller=controller or adapter.name,
        plant=plant_name,
        seed=seed,
        day_metrics=tuple(day_metrics(series, days)),
        day_views=tuple(day_views(series, days)),
        learning=learning,
    )


def score_days(
    result: ServiceResult, oracle: ServiceResult, profile: UserProfile
) -> list[DimensionScores]:
    """Score each day of a service against the oracle's same day."""
    return [
        compute_scores(metrics, reference, profile)
        for metrics, reference in zip(
            result.day_metrics, oracle.day_metrics, strict=True
        )
    ]


def reference_days(results: Sequence[ServiceResult]) -> dict[str, ServiceResult]:
    """Return each room's reference service, day by day, from its reference runs.

    Each day takes every comfort component from the reference run best at
    it that day, as :func:`runner.reference_metrics` does for a run, and
    valve travel and energy from the run without foresight. The
    clairvoyant runs bound the service as a whole; a single day of it they
    bound only as far as it is that day the plan works for.
    """
    runs: dict[str, dict[str, ServiceResult]] = {}
    for r in results:
        if oracle_objective(r.controller) is not None:
            runs.setdefault(r.plant, {})[r.controller] = r
    out: dict[str, ServiceResult] = {}
    for plant, by_run in runs.items():
        ordered = [by_run[label] for label in ORACLE_RUNS.values()]
        first = ordered[0]
        out[plant] = replace(
            first,
            controller=ORACLE,
            day_metrics=tuple(
                reference_metrics(day)
                for day in zip(*(r.day_metrics for r in ordered), strict=True)
            ),
        )
    return out


def periods(days: int) -> list[tuple[int, int]]:
    """Return the reporting periods as 1-based inclusive day ranges.

    Day 1, days 2–3, days 4–7 and days 8 to the end, cut to ``days``.
    """
    out: list[tuple[int, int]] = []
    for first, last in ((1, 1), (2, 3), (4, 7), (8, days)):
        if first <= days:
            out.append((first, min(last, days) if first < 8 else days))
    return out


def period_label(period: tuple[int, int]) -> str:
    """Return ``"day 1"`` or ``"days 8–14"``."""
    first, last = period
    return f"day {first}" if first == last else f"days {first}–{last}"


def period_mean(values: Sequence[float], period: tuple[int, int]) -> float:
    """Return the mean of the daily values within ``period``."""
    first, last = period
    return statistics.fmean(values[first - 1 : last])


@dataclass(frozen=True)
class _Unit:
    controller: str
    plant: str
    scenario: str
    days: int
    seed: int
    restart_at_day: float | None
    # The realisation the scenario's random events are drawn from.
    events: int = 0


def _run_unit(unit: _Unit) -> ServiceResult:
    """Run one unit of a sweep; module level so worker processes can run it."""
    logging.disable(logging.CRITICAL)
    plant = plant_named(unit.plant)
    objective = oracle_objective(unit.controller)
    factory: Callable[[], ControllerAdapter] = (
        SERVICE_FACTORIES[unit.controller]
        if objective is None
        else (lambda: IdealOracleAdapter(plant_params=plant, objective=objective))
    )
    return run_service(
        factory,
        plant,
        SERVICE_SCENARIOS[unit.scenario](unit.days, unit.events),
        days=unit.days,
        seed=unit.seed,
        restart_at_day=None if objective is not None else unit.restart_at_day,
        controller=unit.controller,
        plant_name=unit.plant,
    )


def is_assumed(plant_name: str) -> bool:
    """Return whether a room is assumed rather than fitted to measured data."""
    return not is_measured(plant_name)


@dataclass(frozen=True)
class HeadlineRow:
    """One controller's headline over a set of rooms.

    Attributes
    ----------
    controller : str
        The controller.
    mean : float
        Mean last-period score over the rooms, equal weights.
    worst_regret : float
        The largest regret over the rooms: the better of TPI and PID in a
        room minus the controller's score there.
    worst_regret_room : str
        The room of that regret.
    flagged : bool
        Whether the worst regret exceeds the threshold.
    """

    controller: str
    mean: float
    worst_regret: float
    worst_regret_room: str
    flagged: bool


def headline(
    scores: dict[tuple[str, str], float],
    controllers: Sequence[str],
    rooms: Sequence[str],
    regret_threshold: float = DEFAULT_REGRET_THRESHOLD,
) -> list[HeadlineRow]:
    """Rank controllers by their mean score over ``rooms``, with their regret.

    ``scores`` maps (controller, room) to the score; it must hold TPI and
    PID in every room. The flag never changes the order.
    """
    rows: list[HeadlineRow] = []
    for controller in controllers:
        regrets = {
            room: max(scores[(ref, room)] for ref in REFERENCE_CONTROLLERS)
            - scores[(controller, room)]
            for room in rooms
        }
        worst_room = max(rooms, key=lambda room: regrets[room])
        rows.append(
            HeadlineRow(
                controller=controller,
                mean=statistics.fmean(scores[(controller, room)] for room in rooms),
                worst_regret=regrets[worst_room],
                worst_regret_room=worst_room,
                flagged=regrets[worst_room] > regret_threshold,
            )
        )
    rows.sort(key=lambda row: -row.mean)
    return rows


# -----------------------------------------------------------------------------
# Report
# -----------------------------------------------------------------------------


def _seed_mean(values: list[list[float]]) -> list[float]:
    """Average per-day series over seeds."""
    return [statistics.fmean(day) for day in zip(*values, strict=True)]


def _prior_tau_label(heat_loss_rate: float) -> str:
    """Return the prior τ a heat-loss rate gives, clamped as the prior is."""
    if not heat_loss_rate > 0.0:
        return "-"
    return f"{make_plant_prior(heat_loss_rate=heat_loss_rate).tau_room_min:.0f}"


#: The one scenario column of a service run's bootstrap grid.
_SERVICE_COLUMN = "service"


def _room_label(room: str) -> str:
    return f"{room} (assumed)" if is_assumed(room) else room


def render_report(
    results: Sequence[ServiceResult],
    controllers: Sequence[str],
    rooms: Sequence[str],
    *,
    days: int,
    profile: UserProfile,
    per_day: bool = False,
    implicit: Sequence[str] = (),
    regret_threshold: float = DEFAULT_REGRET_THRESHOLD,
    compare: Sequence[tuple[str, str]] = (),
) -> str:
    """Render the tables of a service sweep.

    The measured rooms' headline gives each controller's interval from a
    bootstrap over those rooms, compares each controller with the one
    ranked next below it, and then every pair in ``compare``.
    """
    oracle = reference_days(results)
    daily: dict[tuple[str, str], list[list[float]]] = {}
    views: dict[tuple[str, str], list[tuple[DayView, ...]]] = {}
    learned: dict[tuple[str, str], list[tuple[int, LearningSummary]]] = {}
    for r in results:
        if oracle_objective(r.controller) is not None:
            continue
        key = (r.controller, r.plant)
        day_scores = score_days(r, oracle[r.plant], profile)
        daily.setdefault(key, []).append([s.overall for s in day_scores])
        views.setdefault(key, []).append(r.day_views)
        if r.learning is not None:
            learned.setdefault(key, []).append((r.seed, r.learning))
    mean_daily = {key: _seed_mean(v) for key, v in daily.items()}
    spans = periods(days)
    last = spans[-1]
    shown = [*controllers, *(c for c in implicit if c not in controllers)]

    lines: list[str] = []
    width = max(len(c) for c in [*shown, "controller"]) + 2
    room_width = max(len(_room_label(r)) for r in rooms) + 2

    lines.append(f"Service score per period — profile {profile.name}, overall 0..1")
    lines.append(
        f"{'controller':<{width}}{'room':<{room_width}}"
        + "".join(f"{period_label(p):>12}" for p in spans)
    )
    for controller in shown:
        for room in rooms:
            values = mean_daily[(controller, room)]
            lines.append(
                f"{controller:<{width}}{_room_label(room):<{room_width}}"
                + "".join(f"{period_mean(values, p):>12.3f}" for p in spans)
            )

    if per_day:
        lines.append("")
        lines.append("Score per day")
        lines.append(
            f"{'controller':<{width}}{'room':<{room_width}}"
            + "".join(f"{f'd{d + 1}':>7}" for d in range(days))
        )
        for controller in shown:
            for room in rooms:
                lines.append(
                    f"{controller:<{width}}{_room_label(room):<{room_width}}"
                    + "".join(f"{v:>7.3f}" for v in mean_daily[(controller, room)])
                )

    lines.append("")
    lines.append(
        "10–22 h view: mean |error| K / swing K / valve travel %-points per 12 h"
    )
    lines.append(
        f"{'controller':<{width}}{'room':<{room_width}}"
        + "".join(f"{period_label(p):>20}" for p in spans)
    )
    for controller in shown:
        for room in rooms:
            seeds = views[(controller, room)]
            cells = []
            for p in spans:
                in_period = [v for s in seeds for v in s[p[0] - 1 : p[1]]]
                cells.append(
                    f"{statistics.fmean(v.mean_abs_error_kelvin for v in in_period):.2f}"
                    f"/{statistics.fmean(v.swing_kelvin for v in in_period):.2f}"
                    f"/{statistics.fmean(v.valve_travel_percent for v in in_period):.0f}"
                )
            lines.append(
                f"{controller:<{width}}{_room_label(room):<{room_width}}"
                + "".join(f"{c:>20}" for c in cells)
            )

    if learned:
        lines.append("")
        lines.append(
            "Learning: first accepted fit (day), adopted τ min / gain, "
            "fits accepted/rejected/insufficient_data, heat-loss rate K/min "
            "(the prior τ min it gives, clamped to the fit range) at the end "
            "of day 1 and of the last day"
        )
        for controller in shown:
            for room in rooms:
                for seed, summary in learned.get((controller, room), []):
                    first = (
                        "-"
                        if summary.first_accepted_fit_day is None
                        else f"{summary.first_accepted_fit_day:.2f}"
                    )
                    fit = (
                        "no fit"
                        if summary.tau_room_minutes is None
                        or summary.gain_heater is None
                        else f"{summary.tau_room_minutes:.0f} / {summary.gain_heater:.2f}"
                        + (" clamped" if summary.clamped else "")
                    )
                    rates = summary.heat_loss_rate_per_day
                    lines.append(
                        f"{controller:<{width}}{_room_label(room):<{room_width}}"
                        f"seed {seed}  first {first:>5}  {fit:<20}"
                        f"{summary.accepted}/{summary.rejected}/"
                        f"{summary.insufficient_data:<6}"
                        f"{rates[0]:.4f} ({_prior_tau_label(rates[0])}) → "
                        f"{rates[-1]:.4f} ({_prior_tau_label(rates[-1])})"
                    )
                    if per_day:
                        lines.append(
                            " " * (width + room_width)
                            + "rate per day: "
                            + " ".join(f"{r:.4f}" for r in rates)
                        )

    scores = {key: period_mean(v, last) for key, v in mean_daily.items()}
    measured = [room for room in rooms if not is_assumed(room)]
    assumed = [room for room in rooms if is_assumed(room)]
    # The assumed rooms rank nothing: they keep the measured order, or the
    # requested order when no measured room ran.
    ranking: list[str] = list(shown)
    bootstrap = (
        ClusteredBootstrap(measured, [_SERVICE_COLUMN], homes=ROOM_HOMES)
        if measured
        else None
    )
    grids = {
        controller: {
            (room, _SERVICE_COLUMN): scores[(controller, room)] for room in measured
        }
        for controller in shown
    }
    lines.append("")
    lines.append(
        f"Headline, {period_label(last)}: mean score with its {CONFIDENCE * 100:.0f} % interval from "
        "a bootstrap over the measured rooms' homes, worst regret against the "
        f"better of TPI and PID per room, '!' above {regret_threshold:.2f}"
    )
    if implicit:
        lines.append(f"({', '.join(implicit)} run for the regret, not requested)")
    for title, block in (
        ("Measured rooms, ranked by the mean", measured),
        (
            "Assumed rooms, "
            + ("in the measured order" if measured else "in the requested order"),
            assumed,
        ),
    ):
        if not block:
            continue
        lines.append("")
        lines.append(title)
        lines.append(
            f"{'controller':<{width}}{'mean':>8}{'interval':>18}{'regret':>9}  "
            f"{'room':<{room_width}}"
        )
        rows = headline(scores, shown, block, regret_threshold)
        if block is measured:
            ranking = [row.controller for row in rows]
        else:
            rows.sort(key=lambda row: ranking.index(row.controller))
        for row in rows:
            interval = ""
            if block is measured and bootstrap is not None:
                i = bootstrap.interval(grids[row.controller])
                interval = f"[{i.low:.3f}, {i.high:.3f}]"
            lines.append(
                f"{row.controller:<{width}}{row.mean:>8.3f}{interval:>18}"
                f"{row.worst_regret:>+9.3f}  "
                f"{_room_label(row.worst_regret_room):<{room_width}}"
                + ("!" if row.flagged else "")
            )
    if bootstrap is not None and len(ranking) > 1:
        lines.append("")
        lines.append(
            "Adjacent ranks over the measured rooms: difference in mean score, "
            "its interval, and whether the first is better, worse or not "
            "distinguishable"
        )
        lines.extend(
            render_comparison(bootstrap.compare(first, second, grids))
            for first, second in zip(ranking, ranking[1:], strict=False)
        )
        if compare:
            lines.append("")
            lines.append("Requested comparisons")
            lines.extend(
                render_comparison(bootstrap.compare(first, second, grids))
                for first, second in compare
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run a service sweep and print its report."""
    parser = argparse.ArgumentParser(
        description="Score controllers over days of service, day by day."
    )
    parser.add_argument(
        "--scenario", choices=sorted(SERVICE_SCENARIOS), default="setback_sine"
    )
    parser.add_argument("--days", type=int, default=14, help="Days of service.")
    parser.add_argument(
        "--rooms",
        choices=list(ROOM_SETS),
        default=None,
        help=(
            "Run every room of this set; the default without --plant is "
            f"{DEFAULT_ROOM_SET}. 'holdout' only confirms a change decided "
            "on 'train', never tunes."
        ),
    )
    parser.add_argument(
        "--plant",
        action="append",
        default=[],
        choices=sorted([*PLANT_PROFILES, *FITTED_PLANTS]),
        metavar="PLANT",
        help=(
            "A room to run; repeatable. A named profile "
            f"({', '.join(sorted(PLANT_PROFILES))}) or a fitted room "
            "(ideal_<home>_<room>, see rooms.py)."
        ),
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        action="append",
        default=[],
        metavar=("A", "B"),
        help=(
            "Print A's mean score minus B's over the measured rooms with its "
            "interval and a verdict. Repeatable; both run."
        ),
    )
    parser.add_argument(
        "--controller",
        action="append",
        default=[],
        help=f"Controller to run; repeatable. Default mpc_v2. Choices: "
        f"{', '.join(sorted(SERVICE_FACTORIES))}.",
    )
    parser.add_argument(
        "--ladder",
        action="store_true",
        help="Add MPC v2 step by step: " + " → ".join(LADDER) + ".",
    )
    parser.add_argument("--seeds", type=int, default=1, help="Noise seeds per room.")
    parser.add_argument(
        "--restart-at-day",
        type=float,
        default=None,
        help="Restart each controller from what it persists at this day.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 1,
        help="Worker processes (default: one per CPU).",
    )
    parser.add_argument("--per-day", action="store_true", help="Print every day.")
    parser.add_argument("--profile", choices=sorted(PROFILES), default="balanced")
    parser.add_argument(
        "--regret-threshold", type=float, default=DEFAULT_REGRET_THRESHOLD
    )
    args = parser.parse_args(argv)

    if args.days < 1:
        parser.error(f"--days must be at least 1, got {args.days}")
    if args.seeds < 1:
        parser.error(f"--seeds must be at least 1, got {args.seeds}")
    if args.jobs < 1:
        parser.error(f"--jobs must be at least 1, got {args.jobs}")
    if args.restart_at_day is not None and not 0.0 < args.restart_at_day < args.days:
        parser.error("--restart-at-day must fall inside the service")
    compared = [name for pair in args.compare for name in pair]
    unknown = [c for c in [*args.controller, *compared] if c not in SERVICE_FACTORIES]
    if unknown:
        parser.error(f"unknown controller(s): {', '.join(unknown)}")

    requested = list(
        dict.fromkeys(
            [*args.controller, *compared] or ([] if args.ladder else ["mpc_v2"])
        )
    )
    if args.ladder:
        requested += [c for c in LADDER if c not in requested]
    implicit = [c for c in REFERENCE_CONTROLLERS if c not in requested]
    rooms = list(dict.fromkeys(args.plant))
    if args.rooms is not None or not rooms:
        room_set = ROOM_SETS[args.rooms or DEFAULT_ROOM_SET]
        rooms += [room for room in room_set if room not in rooms]

    # The reference reads the true room and never the sensor, so one seed
    # serves every seed. A room set draws its noise and events from its own
    # realisations, so a holdout run never replays a training one.
    base = REALISATION_BASE[args.rooms or DEFAULT_ROOM_SET]
    units = [
        _Unit(controller, room, args.scenario, args.days, base, None, base)
        for controller in ORACLE_RUNS.values()
        for room in rooms
    ] + [
        _Unit(
            controller,
            room,
            args.scenario,
            args.days,
            base + seed,
            args.restart_at_day,
            base,
        )
        for controller in [*requested, *implicit]
        for room in rooms
        for seed in range(args.seeds)
    ]
    if args.jobs == 1:
        results = [_run_unit(unit) for unit in units]
    else:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(_run_unit, units))

    print(
        f"{args.scenario}: {SERVICE_SCENARIOS[args.scenario](args.days, 0).description}; "
        f"{args.seeds} seed(s)"
        + (
            ""
            if args.restart_at_day is None
            else f"; restart at day {args.restart_at_day:g}"
        )
    )
    if args.rooms == "holdout":
        print(HOLDOUT_RULE)
    print(
        render_report(
            results,
            requested,
            rooms,
            days=args.days,
            profile=PROFILES[args.profile],
            per_day=args.per_day,
            implicit=implicit,
            regret_threshold=args.regret_threshold,
            compare=[(first, second) for first, second in args.compare],
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
