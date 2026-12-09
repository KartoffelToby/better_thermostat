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
comfort, valve travel or energy fails the build. The floors ratchet: a
floor more than 0.04 below the measured mean fails too, so an
improvement has to be recorded before the margin it opened can be spent
again. A candidate that beats the reference in a comfort component fails
the ceiling check: the reference is a bound, so that is a reference or
scoring bug.

The sensor noise of every scenario is seeded, so the gate stays stable
run to run.
"""

from __future__ import annotations

import math
import os
import statistics

import pytest

from tests.benchmark import runner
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
    "mpc": {"overall": 0.57, "comfort": 0.76, "actuator": 0.00, "energy": 0.97},
    "mpc_v2": {"overall": 0.66, "comfort": 0.80, "actuator": 0.22, "energy": 0.96},
    # The same controller on the fixed 480 min prior without the learning
    # around it, so a change to the controller cannot hide behind the prior.
    "mpc_v2+prior480": {
        "overall": 0.80,
        "comfort": 0.91,
        "actuator": 0.49,
        "energy": 0.97,
    },
    "pid": {"overall": 0.73, "comfort": 0.78, "actuator": 0.48, "energy": 0.97},
    "tpi": {"overall": 0.69, "comfort": 0.80, "actuator": 0.33, "energy": 0.93},
    "default": {"overall": 0.64, "comfort": 0.50, "actuator": 0.64, "energy": 0.98},
}

# A floor further than this below the measured mean is stale and has to
# be raised, so the gate keeps following the controllers upward.
_MAX_FLOOR_SLACK = 0.04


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
