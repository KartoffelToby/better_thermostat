"""Regression gate over the scored controller matrix.

The benchmark's headline output is a 0..1 score matrix. Beyond the unit
tests of individual components, this test turns the matrix itself into a
guard: it runs the production controllers over a representative
scenario set in each of the five measured rooms, each with its seeded
sensor noise, and asserts the invariants that must always hold if the
plant, metrics, scoring and controllers are wired up correctly. A
controller's score is the mean over the rooms of its mean over the
scenarios, as in the default matrix.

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
import statistics

import pytest

from tests.benchmark.adapters.oracle import IdealOracleAdapter
from tests.benchmark.metrics import MetricValues
from tests.benchmark.runner import (
    MEASURED_ROOMS,
    PLANT_PROFILES,
    run_reference,
    run_scenario,
)
from tests.benchmark.scenarios import (
    S01_SETPOINT_STEP_SMALL,
    S02_SETPOINT_STEP_LARGE,
    S03_FROST_TO_COMFORT,
    S07_OUTDOOR_STEP_COLD,
    S08_OUTDOOR_RAMP_WARM,
    ScenarioConfig,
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

# Mean balanced score per dimension over _SCENARIOS and MEASURED_ROOMS,
# recorded about 0.02 below the measured value and rounded down to the
# hundredth.
_FLOORS: dict[str, dict[str, float]] = {
    # MPC v1 moves the valve more than four floors a day in every run, so
    # its actuator floor sits at 0 and cannot fall further.
    "mpc": {"overall": 0.62, "comfort": 0.86, "actuator": 0.0, "energy": 0.98},
    "mpc_v2": {"overall": 0.69, "comfort": 0.89, "actuator": 0.17, "energy": 0.97},
    # The same controller on the fixed 480 min prior without the learning
    # around it, so a change to the controller cannot hide behind the prior.
    "mpc_v2+prior480": {
        "overall": 0.79,
        "comfort": 0.91,
        "actuator": 0.48,
        "energy": 0.97,
    },
    "pid": {"overall": 0.79, "comfort": 0.89, "actuator": 0.52, "energy": 0.97},
    "tpi": {"overall": 0.69, "comfort": 0.79, "actuator": 0.34, "energy": 0.97},
    "default": {"overall": 0.54, "comfort": 0.30, "actuator": 0.66, "energy": 0.98},
}

# A floor further than this below the measured mean is stale and has to
# be raised, so the gate keeps following the controllers upward.
_MAX_FLOOR_SLACK = 0.04


def _make_adapter(name: str):
    """Build a fresh adapter by registry name (deferred imports keep it cheap)."""
    from tests.benchmark.adapters.mpc_adapter import MpcAdapter
    from tests.benchmark.adapters.mpc_v2_adapter import MpcV2Adapter
    from tests.benchmark.adapters.mpc_v2_production_adapter import (
        MpcV2ProductionAdapter,
    )
    from tests.benchmark.adapters.passive_modes import DefaultCalibrationAdapter
    from tests.benchmark.adapters.pid_adapter import PidAdapter
    from tests.benchmark.adapters.tpi_adapter import TpiAdapter

    factories = {
        "mpc": MpcAdapter,
        "mpc_v2": MpcV2ProductionAdapter,
        "mpc_v2+prior480": MpcV2Adapter,
        "pid": PidAdapter,
        "tpi": TpiAdapter,
        "default": DefaultCalibrationAdapter,
    }
    return factories[name]()


_Run = tuple[str, str]


@pytest.fixture(scope="module")
def run_metrics() -> dict[str, dict[_Run, MetricValues]]:
    """Per-(controller, room, scenario) metrics, the reference's under ``reference``."""
    controllers = ["ideal_oracle", *_FLOORS]
    runs = [(room, s) for room in MEASURED_ROOMS for s in _SCENARIOS]

    def _run(name: str, room: str, scenario: ScenarioConfig) -> MetricValues:
        plant = PLANT_PROFILES[room]
        adapter = (
            IdealOracleAdapter(plant_params=plant)
            if name == "ideal_oracle"
            else _make_adapter(name)
        )
        return run_scenario(adapter, scenario, plant_params=plant).metrics

    out: dict[str, dict[_Run, MetricValues]] = {
        "reference": {
            (room, s.name): run_reference(s, plant_params=PLANT_PROFILES[room])
            for room, s in runs
        }
    }
    for name in controllers:
        out[name] = {(room, s.name): _run(name, room, s) for room, s in runs}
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
    """The run without foresight scores 1.0 on the dimensions it is the yardstick of."""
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
