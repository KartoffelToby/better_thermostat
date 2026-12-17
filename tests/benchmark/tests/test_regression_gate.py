"""Regression gate over the scored controller matrix.

The benchmark's headline output is a 0..1 score matrix. Beyond the unit
tests of individual components, this test turns the matrix itself into a
guard: it runs the production controllers over a representative
scenario set in five training rooms, one from each fifth of the split
rooms by ``t50`` (``rooms.GATE_ROOMS``), each with its seeded sensor
noise, and asserts the invariants that must always hold if the plant,
metrics, scoring and controllers are wired up correctly. A controller's
score is the mean over the rooms of its mean over the scenarios, as in
the default matrix. The gate never runs a holdout room: its floors are
what a change is held to, and a change held to a room has been tuned
against it.

Each controller holds a recorded floor per dimension, about 0.02 below
its current mean, so a controller change that costs a few hundredths of
comfort, actuator wear or energy fails the build. The floors ratchet: a
floor more than 0.04 below the measured mean fails too, so an
improvement has to be recorded before the margin it opened can be spent
again. A candidate that beats the reference in a comfort component fails
the ceiling check: the reference is a bound, so that is a reference or
scoring bug.

The sensor noise of every scenario is seeded, so the gate stays stable
run to run.
"""

from __future__ import annotations

from dataclasses import replace
import math
import os
import statistics
from typing import override

import pytest

from tests.benchmark import runner
from tests.benchmark.adapters.base import BenchmarkContext, BenchmarkOutput
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.metrics import MetricValues
from tests.benchmark.runner import ORACLE_RUNS, ROOM_SETS, reference_metrics
from tests.benchmark.scenarios import (
    S01_SETPOINT_STEP_SMALL,
    S02_SETPOINT_STEP_LARGE,
    S03_FROST_TO_COMFORT,
    S07_OUTDOOR_STEP_COLD,
    S08_OUTDOOR_RAMP_WARM,
)
from tests.benchmark.scoring import (
    PROFILES,
    DimensionScores,
    beaten_components,
    compute_scores,
    energy_score,
    reference_settling_is_scored,
    settling_penalty,
)

_SCENARIOS = [
    S01_SETPOINT_STEP_SMALL,
    S02_SETPOINT_STEP_LARGE,
    S03_FROST_TO_COMFORT,
    S07_OUTDOOR_STEP_COLD,
    S08_OUTDOOR_RAMP_WARM,
]

_DIMENSIONS = ("overall", "comfort", "actuator", "energy")

_ROOMS = ROOM_SETS["gate"]

# Mean balanced score per dimension over _SCENARIOS and _ROOMS,
# recorded about 0.02 below the measured value and rounded down to the
# hundredth.
_FLOORS: dict[str, dict[str, float]] = {
    "mpc": {"overall": 0.72, "comfort": 0.86, "actuator": 0.33, "energy": 0.95},
    "mpc_v2": {"overall": 0.84, "comfort": 0.90, "actuator": 0.67, "energy": 0.94},
    "pid": {"overall": 0.92, "comfort": 0.93, "actuator": 0.91, "energy": 0.94},
    "tpi": {"overall": 0.73, "comfort": 0.69, "actuator": 0.65, "energy": 0.94},
    "default": {"overall": 0.64, "comfort": 0.35, "actuator": 0.91, "energy": 0.98},
}

# A floor further than this below the measured mean is stale and has to
# be raised, so the gate keeps following the controllers upward.
_MAX_FLOOR_SLACK = 0.04

# Every test here reads the score matrices, which take about a minute to simulate.
pytestmark = pytest.mark.slow


_Run = tuple[str, str]


def _cell(controller: str, room: str, scenario: str) -> runner._Cell:
    """Return the runner's cell of one gate run: default sensor, seed 0."""
    return runner._Cell(
        controller=controller,
        scenario=scenario,
        plant=room,
        realisation=0,
        overlay=False,
        sensor_overrides=(),
        step_s=30.0,
        learned_sensor=False,
    )


@pytest.fixture(scope="module")
def run_metrics() -> dict[str, dict[_Run, MetricValues]]:
    """Per-(controller, room, scenario) metrics, the reference's under ``reference``.

    The runs go through the runner's cells, spread over one worker process
    per CPU as the default matrix is.
    """
    runs = [(room, s.name) for room in _ROOMS for s in _SCENARIOS]
    labels = [*ORACLE_RUNS.values(), *_FLOORS]
    cells = {
        (label, room, s): _cell(label, room, s) for label in labels for room, s in runs
    }
    results = runner._run_cells(list(cells.values()), os.cpu_count() or 1)
    metrics = {key: results[cell].metrics for key, cell in cells.items()}
    out: dict[str, dict[_Run, MetricValues]] = {
        "reference": {
            run: reference_metrics(
                metrics[(label, *run)] for label in ORACLE_RUNS.values()
            )
            for run in runs
        }
    }
    for name in ["ideal_oracle", *_FLOORS]:
        out[name] = {run: metrics[(name, *run)] for run in runs}
    return out


@pytest.fixture(scope="module")
def scenario_scores(
    run_metrics: dict[str, dict[_Run, MetricValues]],
) -> dict[str, dict[_Run, DimensionScores]]:
    """Per-(controller, room, scenario) balanced scores against the reference.

    Retained per run (not just the mean) so the checks can catch a
    controller that beats the reference in an individual run while losing
    on average.
    """
    profile = PROFILES["balanced"]
    reference = run_metrics["reference"]
    return {
        name: {
            run: compute_scores(metrics, reference[run], profile)
            for run, metrics in per_run.items()
        }
        for name, per_run in run_metrics.items()
        if name != "reference"
    }


def _mean(
    scores: dict[str, dict[_Run, DimensionScores]], name: str, dimension: str
) -> float:
    return statistics.mean(getattr(s, dimension) for s in scores[name].values())


@pytest.mark.parametrize("name", ["ideal_oracle", *_FLOORS])
def test_the_reference_is_the_ceiling(
    name: str, run_metrics: dict[str, dict[_Run, MetricValues]]
) -> None:
    """No controller beats the reference's comfort in any room and scenario."""
    for run, reference in run_metrics["reference"].items():
        assert beaten_components(run_metrics[name][run], reference) == [], (
            f"{name} beat the reference on {run}"
        )


def test_the_tracking_run_sets_the_actuator_and_energy_yardsticks(
    scenario_scores: dict[str, dict[_Run, DimensionScores]],
) -> None:
    """The run without foresight scores 1.0 on the dimensions it is the yardstick of.

    The gate's scenarios keep its valve travel below the actuator ceiling,
    above which the ceiling is the yardstick instead.
    """
    for scores in scenario_scores["ideal_oracle"].values():
        assert scores.actuator == pytest.approx(1.0)
        assert scores.energy == pytest.approx(1.0)


_GATED = [(name, dimension) for name in _FLOORS for dimension in _DIMENSIONS]


@pytest.mark.parametrize(("name", "dimension"), _GATED)
def test_controller_holds_its_floor(
    name: str, dimension: str, scenario_scores: dict[str, dict[_Run, DimensionScores]]
) -> None:
    """Each gated controller stays at or above its recorded floor."""
    score = _mean(scenario_scores, name, dimension)
    floor = _FLOORS[name][dimension]
    assert score >= floor, (
        f"{name} {dimension} fell to {score:.4f} (floor {floor:.2f}) — "
        f"a controller regression."
    )


@pytest.mark.parametrize(("name", "dimension"), _GATED)
def test_floor_follows_the_controller(
    name: str, dimension: str, scenario_scores: dict[str, dict[_Run, DimensionScores]]
) -> None:
    """A floor that trails the measured mean by too much has to be raised."""
    score = _mean(scenario_scores, name, dimension)
    floor = _FLOORS[name][dimension]
    raised = math.floor((score - 0.02) * 100.0) / 100.0
    assert score - floor <= _MAX_FLOOR_SLACK, (
        f"{name} {dimension} now scores {score:.4f}; raise its floor in "
        f"_FLOORS from {floor:.2f} to {raised:.2f}."
    )


#: Gated controllers that bring the room into the band; ``default`` leaves
#: it cold and fails comfort outright.
_SETTLING_CONTROLLERS = [name for name in _FLOORS if name != "default"]


def test_settling_keeps_a_slope_in_every_gate_run(
    run_metrics: dict[str, dict[_Run, MetricValues]],
) -> None:
    """Settling neither saturates nor ties the reference where a controller settles.

    Settling scored as the time until the room enters the band to stay
    reached its failure in most of these runs; scored as a deviation it
    stays inside the scale, so a change to the controller moves it.
    """
    scored = 0
    for name in _SETTLING_CONTROLLERS:
        for run, reference in run_metrics["reference"].items():
            if not reference_settling_is_scored(reference):
                continue
            scored += 1
            penalty = settling_penalty(run_metrics[name][run], reference)
            assert 0.0 < penalty < 1.0, f"{name} settling {penalty} on {run}"
    assert scored >= len(_SETTLING_CONTROLLERS) * len(_ROOMS) * 3


def test_settling_saturates_only_where_discomfort_has_failed(
    run_metrics: dict[str, dict[_Run, MetricValues]],
) -> None:
    """A run that saturates settling has left the room far off the setpoint."""
    for name in _FLOORS:
        for run, reference in run_metrics["reference"].items():
            metrics = run_metrics[name][run]
            if (
                not reference_settling_is_scored(reference)
                or settling_penalty(metrics, reference) < 1.0
            ):
                continue
            duration_h = max(metrics.transient_duration_h, 4.0)
            excess = metrics.discomfort_K_h - reference.discomfort_K_h
            assert excess / duration_h >= 0.25, f"{name} on {run}"


#: How far above the target the over-heating stand-in regulates: half of
#: ``ENERGY_FAILURE_K``, so held over a run it costs about half the score.
_OVER_HEAT_K = 0.25

_OVER_HEATING = "pid:over_heating"


class _OverHeatingPid(PidAdapter):
    """The PID regulating ``_OVER_HEAT_K`` above every target it is given."""

    @override
    def _compute(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Run the PID's cycle with the target raised by ``_OVER_HEAT_K``."""
        warmer = replace(ctx, target_temperature=ctx.target_temperature + _OVER_HEAT_K)
        return super()._compute(warmer)


@pytest.fixture(scope="module")
def over_heating_energy(run_metrics: dict[str, dict[_Run, MetricValues]]) -> float:
    """Mean energy score of the over-heating stand-in over the gate's runs.

    Its runs go in-process: the stand-in is registered here only, so a
    worker process would not know it, and without a fingerprint its runs
    bypass the cache.
    """
    runner.ADAPTER_FACTORIES[_OVER_HEATING] = _OverHeatingPid
    try:
        cells = {run: _cell(_OVER_HEATING, *run) for run in run_metrics["reference"]}
        results = runner._run_cells(list(cells.values()), 1, cache=None)
    finally:
        del runner.ADAPTER_FACTORIES[_OVER_HEATING]
    return statistics.mean(
        energy_score(results[cell].metrics, run_metrics["reference"][run])
        for run, cell in cells.items()
    )


def test_energy_separates_a_controller_that_over_heats(
    scenario_scores: dict[str, dict[_Run, DimensionScores]], over_heating_energy: float
) -> None:
    """Energy marks a controller that holds the room warm, without pinning the others.

    The stand-in falls below every gated controller by at least twice the
    slack a floor may keep, so energy tells over-heating apart by more
    than the gate lets a controller drift. Few gated runs sit at 0.
    """
    means = [_mean(scenario_scores, name, "energy") for name in _FLOORS]
    assert min(means) - over_heating_energy >= 2.0 * _MAX_FLOOR_SLACK
    runs = [s.energy for name in _FLOORS for s in scenario_scores[name].values()]
    assert sum(1 for energy in runs if energy <= 0.0) <= 0.05 * len(runs)


def test_the_actuator_score_separates_the_controllers_without_pinning_them_at_0(
    scenario_scores: dict[str, dict[_Run, DimensionScores]],
) -> None:
    """The actuator score spreads the gated controllers and keeps a slope for each run.

    The spread is at least twice the slack a floor may keep, so the score
    tells the gated controllers apart by more than the gate lets one of
    them drift; a run pinned at 0 would hide a controller that halves its
    wear, so few runs may sit there.
    """
    means = [_mean(scenario_scores, name, "actuator") for name in _FLOORS]
    assert max(means) - min(means) >= 2.0 * _MAX_FLOOR_SLACK
    runs = [s.actuator for name in _FLOORS for s in scenario_scores[name].values()]
    assert sum(1 for actuator in runs if actuator <= 0.0) <= 0.05 * len(runs)
