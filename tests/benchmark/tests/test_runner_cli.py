"""CLI-level tests for ``runner.main``.

These exercise the argparse paths and the orchestration loop —
single controller, single scenario combinations — keeping wall-clock
manageable by restricting the controller/scenario set.
"""

from __future__ import annotations

from collections.abc import Mapping
import contextlib
from dataclasses import replace
import io

import pytest

from tests.benchmark import runner
from tests.benchmark.adapters.base import ControllerAdapter
from tests.benchmark.adapters.baselines import LinearPAdapter
from tests.benchmark.metrics import MetricValues
from tests.benchmark.plant import PlantParams
from tests.benchmark.reporter import ScenarioResult, ScoredResult
from tests.benchmark.runner import main, run_scenario
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL, ScenarioConfig
from tests.benchmark.scoring import UserProfile
from tests.benchmark.sensor import REALISTIC_SENSOR_PARAMS, SensorParams


def _run(argv: list[str]) -> tuple[int, str]:
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        rc = main(argv)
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
            "realistic",
            "--stabilisation-min",
            "0",
            "--step-s",
            "60",
        ]
    )
    # We assert rc=0 — the plant label only surfaces under --plant-sweep.
    assert rc == 0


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
    # Per-plant labels appear.
    assert "plant=realistic" in out
    # All five DOE / realistic plants are represented.
    for p in (
        "realistic",
        "doe_sfd_pre1980",
        "doe_sfd_2004",
        "doe_sfd_2010",
        "doe_midrise_apt",
    ):
        assert p in out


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


@pytest.mark.parametrize("extra", [["--seeds", "0"], ["--seeds", "2", "--multi-trv"]])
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
    # One oracle and one controller run per seed.
    assert seen == [(expected, False), (expected, True)] * int(seeds)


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


def test_main_plant_sweep_rooms_set_runs_on_the_fitted_rooms():
    """``--plant-sweep-set rooms`` sweeps the rooms and flags the RC3 ones."""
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
            "--plant-sweep-set",
            "rooms",
        ]
    )
    assert rc == 0
    for name in runner.PLANT_SWEEP_SETS["rooms"]:
        assert f"[plant={name}]" in out
    assert "[plant=doe_sfd_2004]" not in out
    assert "standard_rc3 (assumed)" in out
    assert "real_living_room_rc3 (assumed)" in out
    assert "Rooms at weight 0" in out
    assert "tpi and pid ran as the regret reference only" in out


@pytest.mark.parametrize(
    ("extra", "expected_overlay"),
    [
        pytest.param([], True, id="doe-default-realistic"),
        pytest.param(["--plant-sweep-set", "rooms"], False, id="rooms-default-clean"),
        pytest.param(
            ["--plant-sweep-set", "rooms", "--room-overlay", "realistic"],
            True,
            id="rooms-realistic",
        ),
        pytest.param(["--room-overlay", "clean"], False, id="doe-clean"),
    ],
)
def test_main_room_overlay_picks_the_sensor_and_actuator(
    monkeypatch: pytest.MonkeyPatch, extra: list[str], expected_overlay: bool
) -> None:
    """The realistic overlay replaces every run's sensor and actuator; clean keeps them."""
    seen: list[bool] = []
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
        seen.append(
            scenario.sensor_params is REALISTIC_SENSOR_PARAMS
            and scenario.actuator_params is not None
        )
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
            "240",
            "--plant-sweep",
            *extra,
        ]
    )
    assert rc == 0
    assert seen
    assert set(seen) == {expected_overlay}


def test_main_plant_list_ends_with_the_cross_plant_summary():
    """Several ``--plant`` names print one matrix each, then the summary."""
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
            "--plant",
            "standard",
            "--plant",
            "standard_rc3",
        ]
    )
    assert rc == 0
    assert out.index("[plant=standard_rc3]") < out.index("Cross-plant")
    assert "standard_rc3 (assumed)" in out


@pytest.mark.parametrize(
    ("plant_args", "controller_count"),
    [
        pytest.param(["--plant", "standard"], 1, id="one-plant"),
        # Several plants add tpi and pid as the regret reference.
        pytest.param(["--plant", "standard", "--plant", "fast_small"], 3, id="plants"),
        pytest.param(["--plant-sweep", "--plant-sweep-set", "rooms"], 3, id="sweep"),
    ],
)
def test_main_seeds_average_each_plant(
    monkeypatch: pytest.MonkeyPatch, plant_args: list[str], controller_count: int
) -> None:
    """``--seeds`` reruns every plant on each further seed and averages per plant."""
    seen: list[tuple[int, PlantParams | None]] = []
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
        seen.append((scenario.noise_seed, plant_params))
        return real_run(
            adapter,
            scenario,
            step_s=step_s,
            plant_params=plant_params,
            stabilisation_min=stabilisation_min,
            learned_sensor=learned_sensor,
        )

    monkeypatch.setattr(runner, "run_scenario", _record)
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--stabilisation-min",
            "0",
            "--step-s",
            "240",
            "--seeds",
            "2",
            *plant_args,
        ]
    )
    assert rc == 0
    assert "mean of 2 noise seeds" in out
    plants_by_seed = {seed: {id(p) for s, p in seen if s == seed} for seed in (0, 1)}
    assert plants_by_seed[1] == plants_by_seed[0]
    # One oracle and one run per controller, plant and seed.
    assert len(seen) == 2 * (1 + controller_count) * len(plants_by_seed[0])


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--plant-sweep-set", "rooms"], id="set-without-sweep"),
        pytest.param(["--room-overlay", "clean"], id="overlay-without-sweep"),
    ],
)
def test_main_rejects_sweep_flags_without_plant_sweep(extra: list[str]) -> None:
    """The plant set and the overlay apply to --plant-sweep only."""
    rc, out = _run(["--controller", "linear_p", *extra])
    assert rc == 2
    assert "need --plant-sweep" in out


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--plant-sweep-set", "nope"], id="unknown-set"),
        pytest.param(["--room-overlay", "noisy"], id="unknown-overlay"),
    ],
)
def test_main_rejects_unknown_sweep_choices(extra: list[str]) -> None:
    """An unknown plant set or overlay is an argparse error."""
    with pytest.raises(SystemExit) as excinfo:
        _run(["--controller", "linear_p", "--plant-sweep", *extra])
    assert excinfo.value.code == 2


_SWEEP_ARGS = [
    "--controller",
    "linear_p",
    "--scenario",
    "S01_setpoint_step_small",
    "--stabilisation-min",
    "0",
    "--step-s",
    "240",
]


@pytest.mark.parametrize(
    "plant_args",
    [
        pytest.param(["--plant", "standard", "--plant", "fast_small"], id="plants"),
        pytest.param(["--plant-sweep", "--plant-sweep-set", "rooms"], id="sweep"),
    ],
)
def test_main_seed_means_reach_the_plant_matrices_and_the_summary(
    monkeypatch: pytest.MonkeyPatch, plant_args: list[str]
) -> None:
    """Each plant's cells and the summary's mean are the seed means."""
    real_score_results = runner.score_results
    calls: list[int] = []

    def _seed_dependent(
        results: Mapping[str, list[ScenarioResult]],
        oracle: Mapping[tuple[str, str], MetricValues],
        profile: UserProfile,
    ) -> list[ScoredResult]:
        # Seed 0 scores overall 0.2 everywhere, seed 1 scores 0.6.
        overall = 0.2 + 0.4 * len(calls)
        calls.append(len(calls))
        return [
            replace(sr, scores=replace(sr.scores, overall=overall))
            for sr in real_score_results(results, oracle, profile)
        ]

    monkeypatch.setattr(runner, "score_results", _seed_dependent)
    rc, out = _run([*_SWEEP_ARGS, "--seeds", "2", "--per-scenario", *plant_args])
    assert rc == 0
    assert len(calls) == 2
    summary = out[out.index("Cross-plant") :]
    header = next(
        line for line in summary.splitlines() if line.split()[:1] == ["controller"]
    )
    # controller, ranked rooms, mean, min, worst regret, room, !, cov
    ranked_count = len(header.split()) - 8
    row = next(
        line for line in summary.splitlines() if line.split()[:1] == ["linear_p"]
    )
    cells = row.split()
    assert cells[-1] == f"{ranked_count}/{ranked_count}"
    plant_count = int(summary.split(" plants × ")[0].rsplit("(", 1)[1])
    assert cells[1 : 1 + ranked_count] == ["0.400"] * ranked_count
    assert cells[1 + ranked_count : 4 + ranked_count] == ["0.400", "0.400", "+0.000"]
    matrices = out[: out.index("Cross-plant")]
    assert matrices.count("mean of 2 noise seeds") == plant_count
    assert matrices.count("Per-scenario spread (max − min) over 2 seeds") == (
        plant_count
    )


def test_main_plain_plant_sweep_prints_the_compact_mean_summary() -> None:
    """Without another cross-plant flag, the summary has no regret columns."""
    rc, out = _run([*_SWEEP_ARGS, "--plant-sweep"])
    assert rc == 0
    summary = out[out.index("Cross-plant") :]
    assert "regret" not in summary
    assert "regret reference" not in out
    assert "incomplete rows rank below complete ones" in summary
    assert "plant=realist" in summary


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--plant-sweep-set", "doe"], id="set"),
        pytest.param(["--room-weights", "realistic=2"], id="weights"),
        pytest.param(["--regret-threshold", "0.1"], id="threshold"),
    ],
)
def test_main_cross_plant_flags_switch_to_the_regret_summary(extra: list[str]) -> None:
    """Any cross-plant flag ranks by the room mean and adds the regret."""
    rc, out = _run([*_SWEEP_ARGS, "--plant-sweep", *extra])
    assert rc == 0
    summary = out[out.index("Cross-plant") :]
    assert "worst regret" in summary
    assert "realistic (assumed)" in summary
    assert "tpi and pid ran as the regret reference only" in summary


def test_main_requested_references_are_not_called_implicit() -> None:
    """A requested tpi stays a normal row; only the missing pid is implicit."""
    rc, out = _run(
        [
            *_SWEEP_ARGS,
            "--controller",
            "tpi",
            "--plant",
            "standard",
            "--plant",
            "fast_small",
        ]
    )
    assert rc == 0
    assert "pid ran as the regret reference only" in out
    assert "tpi and pid ran" not in out


def test_main_room_weights_reach_the_summary() -> None:
    """--room-weights names the weights the ranking mean uses."""
    rc, out = _run(
        [
            *_SWEEP_ARGS,
            "--plant",
            "standard",
            "--plant",
            "fast_small",
            "--room-weights",
            "fast_small=2",
        ]
    )
    assert rc == 0
    assert "weights standard=1, fast_small=2" in out


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        pytest.param(
            ["--room-weights", "standard"], "NAME=W pairs", id="weights-no-value"
        ),
        pytest.param(
            ["--room-weights", "standard=-1"], "NAME=W pairs", id="weights-negative"
        ),
        pytest.param(
            ["--room-weights", "standard=x"], "NAME=W pairs", id="weights-not-number"
        ),
        pytest.param(
            ["--room-weights", "standard=nan"], "NAME=W pairs", id="weights-nan"
        ),
        pytest.param(
            ["--room-weights", "large_slow=2"],
            "does not cover: large_slow",
            id="weights-unknown-room",
        ),
        pytest.param(
            ["--room-weights", "standard=0,fast_small=0"],
            "leaves no room above 0",
            id="weights-all-zero",
        ),
        pytest.param(
            ["--regret-threshold", "inf"], "must be finite", id="threshold-inf"
        ),
    ],
)
def test_main_rejects_bad_regret_flags(extra: list[str], message: str) -> None:
    rc, out = _run(
        [*_SWEEP_ARGS, "--plant", "standard", "--plant", "fast_small", *extra]
    )
    assert rc == 2
    assert message in out


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--room-weights", "standard=2"], id="weights"),
        pytest.param(["--regret-threshold", "0.1"], id="threshold"),
    ],
)
def test_main_rejects_regret_flags_on_one_plant(extra: list[str]) -> None:
    """The regret flags need a cross-plant summary to act on."""
    rc, out = _run([*_SWEEP_ARGS, "--plant", "standard", *extra])
    assert rc == 2
    assert "need --plant-sweep or several --plant names" in out
