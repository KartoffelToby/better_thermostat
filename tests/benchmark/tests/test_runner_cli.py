"""CLI-level tests for ``runner.main``.

These exercise the argparse paths and the orchestration loop —
single controller, single scenario combinations — keeping wall-clock
manageable by restricting the controller/scenario set.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
import io

import pytest

from tests.benchmark import runner
from tests.benchmark.adapters.base import ControllerAdapter
from tests.benchmark.adapters.baselines import LinearPAdapter
from tests.benchmark.plant import PlantParams
from tests.benchmark.reporter import ScenarioResult
from tests.benchmark.runner import main, run_scenario
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL, ScenarioConfig
from tests.benchmark.sensor import REALISTIC_SENSOR_PARAMS, SensorParams


def _run(argv: list[str]) -> tuple[int, str]:
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        rc = main([*argv, "--jobs", "1"])
    return rc, buf_out.getvalue() + buf_err.getvalue()


def test_main_single_controller_single_scenario():
    """Main single controller single scenario."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
        ]
    )
    assert rc == 0
    assert "Score matrix" in out
    assert "linear_p" in out


def test_main_unknown_controller_exits_with_code_2():
    """Main unknown controller exits with code 2."""
    rc, out = _run(["--controller", "no_such_controller"])
    assert rc == 2
    assert "Unknown controller" in out


def test_main_unknown_scenario_exits_with_code_2():
    """Main unknown scenario exits with code 2."""
    rc, out = _run(["--scenario", "S99_does_not_exist"])
    assert rc == 2
    assert "Unknown scenario" in out


def test_main_unknown_plant_exits_with_code_2():
    """Main unknown plant exits with code 2."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--plant",
            "no_such_plant",
        ]
    )
    assert rc == 2
    assert "Unknown plant" in out


def test_main_per_scenario_flag_prints_detail_table():
    """Main per scenario flag prints detail table."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--scenario",
            "S02_setpoint_step_large",
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
            "--per-scenario",
        ]
    )
    assert rc == 0
    assert "Per-scenario" in out
    assert "S01_setpoint_step_small" in out
    assert "S02_setpoint_step_large" in out


def test_main_plant_override_runs_against_named_plant():
    """Main plant override runs against named plant."""
    rc, _out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--plant",
            "underfloor",
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
        ]
    )
    assert rc == 0
    assert "[plant=underfloor (assumed)]" in _out
    assert "Assumed plant: these rows rank no controller." in _out
    assert " *linear_p" not in _out


def test_main_labels_a_measured_plant_measured_and_ranks_it():
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--plant",
            "measured_p10",
            "--stabilisation-min",
            "0",
            "--step-s",
            "120",
        ]
    )
    assert rc == 0
    assert "[plant=measured_p10 (measured)]" in out
    assert "rank no controller" not in out
    assert " *linear_p" in out


@pytest.mark.parametrize(
    "profile_name", ["balanced", "comfort_first", "longevity_first", "energy_first"]
)
def test_main_accepts_each_user_profile(profile_name):
    """Main accepts each user profile."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--profile",
            profile_name,
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
        ]
    )
    assert rc == 0
    assert profile_name in out


def test_main_multi_trv_block_runs():
    """Main multi trv block runs."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--stabilisation-min",
            "0",
            "--step-s",
            "120",
            "--multi-trv",
        ]
    )
    assert rc == 0
    # Multi-TRV emits an additional matrix block with one of the multi profiles.
    assert "multi-symmetric" in out or "multi-asymmetric" in out


def test_main_plant_sweep_prints_cross_plant_summary():
    """Main plant sweep prints cross plant summary."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--stabilisation-min",
            "0",
            "--step-s",
            "120",
            "--plant-sweep",
        ]
    )
    assert rc == 0
    assert "Cross-plant" in out
    # Every measured room gets its own labelled matrix.
    for room in runner.MEASURED_ROOMS:
        assert f"[{room}]" in out


def test_main_plant_all_keyword_runs_full_sweep():
    """Main plant all keyword runs full sweep."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--plant",
            "all",
            "--stabilisation-min",
            "0",
            "--step-s",
            "120",
        ]
    )
    # The "all" keyword expands to every PLANT_PROFILE; runs to completion.
    assert rc == 0
    assert "Score matrix" in out
    # The expansion must have actually swept more than one plant — a broken
    # "all" that collapsed to a single plant would never print multiple labels.
    from tests.benchmark.runner import PLANT_PROFILES

    plant_labels = [name for name in PLANT_PROFILES if f"plant={name}" in out]
    assert len(plant_labels) >= 2, (
        f"'--plant all' did not expand to a multi-plant sweep: {plant_labels}"
    )
    # Each plant gets its own labelled matrix; the results must not collapse
    # into a single merged block that averages across unrelated plants.
    assert "[single-TRV]" not in out


def test_main_rejects_non_positive_step_s():
    """Main rejects non positive step_s with exit code 2."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--step-s",
            "0",
        ]
    )
    assert rc == 2
    assert "--step-s" in out


def test_main_plant_sweep_with_unknown_scenario_exits_with_code_2():
    """Unknown scenarios are reported before --plant-sweep filtering."""
    rc, out = _run(["--plant-sweep", "--scenario", "S99_does_not_exist"])
    assert rc == 2
    assert "Unknown scenario" in out


def test_run_scenario_rejects_non_positive_step_s():
    """run_scenario rejects non positive step_s."""
    with pytest.raises(ValueError):
        run_scenario(LinearPAdapter(), S01_SETPOINT_STEP_SMALL, step_s=0.0)


def test_main_multi_trv_excludes_restart_scenarios():
    """The multi-TRV block skips scenarios whose restart cannot fire.

    The multi-TRV driver runs with ``handle_controller_restart=False``,
    so a restart scenario would silently measure a run without its
    defining event; the runner excludes it and says so.
    """
    rc, out = _run(
        [
            "--multi-trv",
            "--scenario",
            "S24_controller_restart",
            "--controller",
            "linear_p",
        ]
    )
    assert rc == 0
    assert "[multi-TRV]" not in out
    assert "no eligible scenarios" in out


def test_main_seeds_prints_the_mean_and_the_spread():
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
            "--seeds",
            "2",
            "--per-scenario",
        ]
    )
    assert rc == 0
    assert "mean of 2 noise seeds" in out
    assert "Per-scenario spread (max − min) over 2 seeds" in out


@pytest.mark.parametrize(
    "extra",
    [
        ["--seeds", "0"],
        ["--seeds", "2", "--plant", "measured_p50"],
        ["--seeds", "2", "--multi-trv"],
    ],
)
def test_main_rejects_unusable_seeds(extra: list[str]):
    rc, out = _run(["--controller", "linear_p", *extra])
    assert rc == 2
    assert "--seeds" in out


def test_a_noise_seed_draws_another_realisation():
    """Seed 0 is the scenario's own noise; another seed changes it."""
    base = run_scenario(LinearPAdapter(), S01_SETPOINT_STEP_SMALL, step_s=60.0)
    again = run_scenario(LinearPAdapter(), S01_SETPOINT_STEP_SMALL, step_s=60.0)
    other = run_scenario(
        LinearPAdapter(), replace(S01_SETPOINT_STEP_SMALL, noise_seed=1), step_s=60.0
    )
    assert again.metrics == base.metrics
    assert other.metrics != base.metrics


@pytest.mark.parametrize("seeds", ["1", "2"])
def test_main_hands_the_sensor_flags_to_every_run(
    monkeypatch: pytest.MonkeyPatch, seeds: str
) -> None:
    """Every controller and oracle run gets the overridden sensor.

    Controller runs also get ``learned_sensor``; the second seed takes the
    same path.
    """
    seen: list[tuple[SensorParams | None, bool]] = []
    real_run = runner.run_scenario

    def _record(
        adapter: ControllerAdapter,
        scenario: ScenarioConfig,
        *,
        step_s: float,
        stabilisation_min: float,
        plant_params: PlantParams | None = None,
        learned_sensor: bool = False,
    ) -> ScenarioResult:
        seen.append((scenario.sensor_params, learned_sensor))
        return real_run(
            adapter,
            scenario,
            step_s=step_s,
            plant_params=plant_params,
            stabilisation_min=stabilisation_min,
            learned_sensor=learned_sensor,
        )

    monkeypatch.setattr(runner, "run_scenario", _record)
    rc, _ = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
            "--seeds",
            seeds,
            "--sensor-noise",
            "0.05",
            "--report-threshold",
            "0.5",
            "--heartbeat-s",
            "1800",
            "--learned-sensor",
        ]
    )
    assert rc == 0
    expected = replace(
        REALISTIC_SENSOR_PARAMS,
        noise_std_K=0.05,
        report_threshold_K=0.5,
        heartbeat_s=1800.0,
    )
    # One oracle and one controller run per measured room and seed.
    assert seen == [(expected, False), (expected, True)] * (
        len(runner.MEASURED_ROOMS) * int(seeds)
    )


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--sensor-noise", "-0.01"], id="negative-noise"),
        pytest.param(["--sensor-noise", "nan"], id="nan-noise"),
        pytest.param(["--heartbeat-s", "inf"], id="infinite-heartbeat"),
        pytest.param(["--report-threshold", "-0.1"], id="negative-threshold"),
        pytest.param(["--heartbeat-s", "-1"], id="negative-heartbeat"),
        pytest.param(["--learned-sensor", "--multi-trv"], id="multi-trv"),
        pytest.param(["--report-threshold", "0.5", "--plant-sweep"], id="plant-sweep"),
    ],
)
def test_main_rejects_unusable_sensor_flags(extra: list[str]) -> None:
    """A negative sensor value or a run with its own sensors exits with code 2."""
    rc, out = _run(["--controller", "linear_p", *extra])
    assert rc == 2
    assert "--sensor-noise, --report-threshold" in out


def test_main_rejects_no_workers() -> None:
    """--jobs below one exits with code 2."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = main(["--controller", "linear_p", "--jobs", "0"])
    assert rc == 2
    assert "--jobs" in buf.getvalue()


def test_workers_change_nothing() -> None:
    """The default matrix in worker processes prints what one process prints."""
    argv = [
        "--controller",
        "linear_p",
        "--scenario",
        "S01_setpoint_step_small",
        "--scenario",
        "S05_slow_radiator",
        "--stabilisation-min",
        "0",
        "--step-s",
        "120",
    ]
    outputs = []
    for jobs in ("1", "2"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main([*argv, "--jobs", jobs]) == 0
        outputs.append(buf.getvalue())
    assert outputs[0] == outputs[1]
    assert "mean over the 5 measured rooms" in outputs[0]
    assert "Per room" in outputs[0]
