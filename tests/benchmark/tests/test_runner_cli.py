"""CLI-level tests for ``runner.main``.

These exercise the argparse paths and the orchestration loop —
single controller, single scenario combinations — keeping wall-clock
manageable by restricting the controller/scenario set.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
import io
from pathlib import Path

import pytest

from tests.benchmark import cell_cache, runner
from tests.benchmark.actuator import ActuatorParams
from tests.benchmark.adapters.base import ControllerAdapter
from tests.benchmark.adapters.baselines import LinearPAdapter
from tests.benchmark.metrics import MetricValues
from tests.benchmark.plant import PROFILE_MEASURED_P50, PlantParams
from tests.benchmark.reporter import ScenarioResult
from tests.benchmark.runner import main, run_scenario
from tests.benchmark.scenarios import (
    ALL_SCENARIOS,
    S01_SETPOINT_STEP_SMALL,
    ScenarioConfig,
    realised,
)
from tests.benchmark.sensor import REALISTIC_SENSOR_PARAMS, SensorParams

_FLAT_METRICS = MetricValues(
    max_overshoot_K=0.2,
    max_undershoot_K=0.1,
    settling_time_min=10.0,
    steady_state_error_K=0.05,
    rmse_tracking_K=0.1,
    valve_cycle_count=10,
    integral_valve_percent_minutes=100.0,
    delivered_heat_K=0.1,
    heat_per_kelvin_K=0.1,
    total_valve_travel_percent=500.0,
    motor_start_count=0.0,
    motor_starts_per_day=0.0,
    radio_write_count=0,
    radio_writes_per_day=0.0,
    time_above_setpoint_K_h=0.1,
    time_below_setpoint_K_h=0.1,
    valve_sweet_spot_residency_percent=50.0,
    settling_scored=True,
    settling_window_min=24.0 * 60.0,
    settling_error_K_h=0.0,
    held_offset_K=0.0,
    discomfort_K_h=0.0,
    transient_duration_h=2.0,
    run_duration_h=3.0,
)


def _run(argv: list[str]) -> tuple[int, str]:
    """Run ``main`` in one process, on the gate's five rooms unless told otherwise."""
    rooms = [] if {"--plant", "--rooms"} & set(argv) else ["--rooms", "gate"]
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        rc = main([*argv, *rooms, "--jobs", "1"])
    return rc, buf_out.getvalue() + buf_err.getvalue()


@pytest.mark.slow
def test_main_single_controller_single_scenario():
    """Main single controller single scenario."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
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


@pytest.mark.slow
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
            "--step-s",
            "60",
            "--per-scenario",
        ]
    )
    assert rc == 0
    assert "Per-scenario" in out
    assert "S01_setpoint_step_small" in out
    assert "S02_setpoint_step_large" in out
    assert "Motor starts per day per TRV" in out
    assert "Radio writes per day per TRV" in out


@pytest.mark.slow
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
            "--step-s",
            "120",
        ]
    )
    assert rc == 0
    assert "[plant=measured_p10 (measured)]" in out
    assert "rank no controller" not in out
    assert " *linear_p" in out


@pytest.mark.slow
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
            "--step-s",
            "60",
        ]
    )
    assert rc == 0
    assert profile_name in out


@pytest.mark.slow
def test_main_multi_trv_block_runs(monkeypatch: pytest.MonkeyPatch):
    """--multi-trv prints a matrix and a headline per layout over the room set."""
    monkeypatch.setitem(runner.ROOM_SETS, "gate", runner.ROOM_SETS["gate"][:1])
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S07_outdoor_step_cold",
            "--step-s",
            "120",
            "--multi-trv",
        ]
    )
    assert rc == 0
    for layout in runner.MULTI_TRV_LAYOUTS:
        assert f"[multi-TRV {layout}, mean over the 1 gate rooms]" in out
    assert out.count("Headline") == 1 + len(runner.MULTI_TRV_LAYOUTS)
    assert runner.MULTI_TRV_NOTE in out


@pytest.mark.slow
def test_main_plant_sweep_prints_cross_plant_summary():
    """Main plant sweep prints cross plant summary."""
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--step-s",
            "120",
            "--plant-sweep",
        ]
    )
    assert rc == 0
    assert "Cross-plant" in out
    # Every room of the set gets its own labelled matrix.
    for room in runner.ROOM_SETS["gate"]:
        assert f"[{room}]" in out


@pytest.mark.slow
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


@pytest.mark.slow
def test_main_multi_trv_runs_restart_scenarios(monkeypatch: pytest.MonkeyPatch):
    """A restart scenario runs on a TRV group as on a single radiator."""
    monkeypatch.setitem(runner.ROOM_SETS, "gate", runner.ROOM_SETS["gate"][:1])
    rc, out = _run(
        [
            "--multi-trv",
            "--scenario",
            "S24_controller_restart",
            "--controller",
            "linear_p",
            "--step-s",
            "120",
        ]
    )
    assert rc == 0
    assert "[multi-TRV symmetric" in out


@pytest.mark.parametrize(
    "extra", [["--plant", "measured_p50"], ["--plant-sweep"]], ids=["plant", "sweep"]
)
def test_main_multi_trv_needs_a_room_set(extra: list[str]):
    """A TRV group splits the radiator of each room in a room set."""
    rc, out = _run(["--controller", "linear_p", "--multi-trv", *extra])
    assert rc == 2
    assert "--multi-trv needs a room set" in out


@pytest.mark.slow
def test_main_seeds_prints_the_mean_and_the_spread():
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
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
    assert "Motor starts per day per TRV, mean of 2 noise seeds" in out
    assert "Radio writes per day per TRV, mean of 2 noise seeds" in out


@pytest.mark.parametrize(
    "extra",
    [
        ["--seeds", "0"],
        ["--seeds", "2", "--plant", "measured_p50"],
        # Realisation 1000 is the first holdout room's.
        ["--seeds", "1001"],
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


def _window_opening_minutes(scenario: ScenarioConfig) -> list[float]:
    schedule = scenario.window_open_schedule
    assert schedule is not None
    return [
        minute
        for minute in range(scenario.duration_minutes)
        if schedule(minute * 60.0) and not schedule((minute - 1) * 60.0)
    ]


def test_a_realisation_draws_its_own_windows_and_weather():
    """Realisation 0 is the scenario as listed; another draws new events."""
    windows = ALL_SCENARIOS["S21_stochastic_windows"]
    assert realised(windows, 0) is windows
    openings = {
        realisation: _window_opening_minutes(realised(windows, realisation))
        for realisation in (0, 1, 1000)
    }
    assert len({tuple(minutes) for minutes in openings.values()}) == 3
    assert all(len(minutes) == 3 for minutes in openings.values())
    assert realised(windows, 1000).noise_seed == 1000

    hours = [h * 3600.0 for h in range(168)]
    for name in ("S37_winter_week_humid_continental", "S38_winter_week_semi_arid"):
        week = ALL_SCENARIOS[name]
        own = [week.outdoor_schedule(t) for t in hours]
        other = [realised(week, 1000).outdoor_schedule(t) for t in hours]
        assert other != own
    # S40 is S39 with hot-water pauses in every realisation.
    curve, hot_water = (
        realised(ALL_SCENARIOS[name], 1000)
        for name in ("S39_heat_pump_heating_curve", "S40_heat_pump_hot_water")
    )
    assert [curve.outdoor_schedule(t) for t in hours] == [
        hot_water.outdoor_schedule(t) for t in hours
    ]
    flow = curve.flow_temperature_schedule
    own_flow = ALL_SCENARIOS["S39_heat_pump_heating_curve"].flow_temperature_schedule
    assert flow is not None and own_flow is not None
    assert [flow(t) for t in hours] != [own_flow(t) for t in hours]


@pytest.mark.slow
@pytest.mark.parametrize("seeds", ["1", "2"])
def test_main_hands_the_sensor_flags_to_every_run(
    monkeypatch: pytest.MonkeyPatch, seeds: str
) -> None:
    """Every controller run gets the overridden sensor and ``learned_sensor``.

    The reference runs read the true room, so they run once, with the
    scenario's own sensor, and serve every seed.
    """
    seen: list[tuple[SensorParams | None, bool]] = []
    real_run = runner.run_scenario

    def _record(
        adapter: ControllerAdapter,
        scenario: ScenarioConfig,
        *,
        step_s: float,
        plant_params: PlantParams | None = None,
        learned_sensor: bool = False,
    ) -> ScenarioResult:
        seen.append((scenario.sensor_params, learned_sensor))
        return real_run(
            adapter,
            scenario,
            step_s=step_s,
            plant_params=plant_params,
            learned_sensor=learned_sensor,
        )

    monkeypatch.setattr(runner, "run_scenario", _record)
    rc, _ = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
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
    # The reference runs per room, then one controller run per
    # room and seed.
    first_seed = [(None, False)] * len(runner.ORACLE_RUNS) + [(expected, True)]
    rooms = len(runner.ROOM_SETS["gate"])
    assert seen == first_seed * rooms + [(expected, True)] * (rooms * (int(seeds) - 1))


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--sensor-noise", "-0.01"], id="negative-noise"),
        pytest.param(["--sensor-noise", "nan"], id="nan-noise"),
        pytest.param(["--heartbeat-s", "inf"], id="infinite-heartbeat"),
        pytest.param(["--report-threshold", "-0.1"], id="negative-threshold"),
        pytest.param(["--heartbeat-s", "-1"], id="negative-heartbeat"),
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


@pytest.mark.slow
def test_workers_change_nothing() -> None:
    """The default matrix in worker processes prints what one process prints."""
    argv = [
        "--controller",
        "linear_p",
        "--scenario",
        "S01_setpoint_step_small",
        "--scenario",
        "S05_slow_radiator",
        "--step-s",
        "120",
        "--rooms",
        "gate",
        "--per-room",
        # Every run simulated, so the worker processes compute what they print.
        "--no-cache",
    ]
    outputs = []
    for jobs in ("1", "2"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main([*argv, "--jobs", jobs]) == 0
        outputs.append(buf.getvalue())
    assert outputs[0] == outputs[1]
    assert "mean over the 5 gate rooms" in outputs[0]
    assert "Per room" in outputs[0]
    # S05 pins its own plant: it runs apart and stays out of the headline.
    assert "Headline: overall mean over 5 rooms × 1 scenarios" in outputs[0]
    assert runner.OWN_PLANTS_NOTE in outputs[0]


def test_main_runs_the_training_rooms_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without --rooms or --plant the matrix runs every training room."""
    seen: list[str | None] = []

    def _record(cell: runner._Cell) -> ScenarioResult:
        seen.append(cell.plant)
        return ScenarioResult(cell.controller, cell.scenario, _FLAT_METRICS)

    monkeypatch.setattr(runner, "_run_cell", _record)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert (
            main(
                [
                    "--controller",
                    "linear_p",
                    "--scenario",
                    "S01_setpoint_step_small",
                    "--jobs",
                    "1",
                ]
            )
            == 0
        )
    assert set(seen) == set(runner.ROOM_SETS["train"])
    assert "mean over the 26 training rooms" in buf.getvalue()


@pytest.mark.slow
def test_main_reminds_a_holdout_run_of_its_rule() -> None:
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S07_outdoor_step_cold",
            "--step-s",
            "120",
            "--rooms",
            "holdout",
        ]
    )
    assert rc == 0
    assert runner.HOLDOUT_RULE in out
    assert "mean over the 26 holdout rooms" in out


@pytest.mark.slow
def test_main_compares_two_controllers() -> None:
    """--compare alone runs the pair and prints its difference and verdict."""
    rc, out = _run(
        [
            "--compare",
            "linear_p",
            "bangbang",
            "--scenario",
            "S07_outdoor_step_cold",
            "--step-s",
            "120",
        ]
    )
    assert rc == 0
    requested = out.split("Requested comparisons")[1].strip().splitlines()
    assert requested[0].startswith("linear_p − bangbang  ")
    assert requested[0].endswith(("better", "worse", "not distinguishable"))
    # Then the pair in each dimension, on the same draws.
    for line, dimension in zip(
        requested[1:4], ("comfort", "actuator", "energy"), strict=True
    ):
        assert line.strip().startswith(f"linear_p − bangbang ({dimension})  ")
    assert "default" not in out.split("Headline")[1]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        pytest.param(
            ["--rooms", "train", "--plant", "measured_p50"],
            "--rooms cannot be combined with --plant",
            id="rooms-and-plant",
        ),
        pytest.param(
            ["--compare", "pid", "tpi", "--plant", "measured_p50"],
            "--compare needs a room set",
            id="compare-on-a-plant",
        ),
        pytest.param(
            ["--compare", "pid+indirect_tado", "pid+indirect_bosch"],
            "both report as pid+indirect_trv",
            id="compare-one-row",
        ),
        pytest.param(
            ["--compare", "pid", "no_such_controller"],
            "Unknown controller",
            id="compare-unknown",
        ),
    ],
)
def test_main_rejects_unusable_room_and_compare_flags(
    argv: list[str], message: str
) -> None:
    rc, out = _run(argv)
    assert rc == 2
    assert message in out


def test_main_rejects_a_step_that_does_not_divide_the_day_of_holding():
    """The scenario starts on the controller's clock where its day of holding ended."""
    rc, out = _run(["--controller", "linear_p", "--step-s", "1000"])
    assert rc == 2
    assert "--step-s must divide the day of holding" in out


def test_run_scenario_rejects_a_step_that_does_not_divide_the_day_of_holding():
    with pytest.raises(ValueError, match="day of holding"):
        run_scenario(LinearPAdapter(), S01_SETPOINT_STEP_SMALL, step_s=1000.0)


def test_main_rejects_a_comparison_whose_label_another_preset_shares():
    """Tado and Bosch both report as pid+indirect_trv, so the pair would compare their mean."""
    rc, out = _run(
        ["--compare", "pid+indirect_tado", "tpi", "--controller", "pid+indirect_bosch"]
    )
    assert rc == 2
    assert "pid+indirect_bosch also report as pid+indirect_trv" in out


def test_main_rejects_a_comparison_without_a_scenario_in_the_rooms():
    rc, out = _run(["--compare", "pid", "tpi", "--scenario", "S23_boiler_limited"])
    assert rc == 2
    assert "--compare needs a scenario that runs in every room" in out


@pytest.mark.slow
def test_no_cache_leaves_the_environments_cache_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--no-cache reads and stores nothing, whatever BT_BENCHMARK_CACHE names."""
    monkeypatch.setenv(cell_cache.CACHE_DIR_ENV, str(tmp_path / "env-cache"))
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--step-s",
            "120",
            "--no-cache",
        ]
    )
    assert rc == 0
    assert not (tmp_path / "env-cache").exists()
    assert "runs read" not in out


@pytest.mark.parametrize("deadband", [40.0, 90.0])
def test_a_valve_that_cannot_give_the_holding_flow_starts_at_rest(
    deadband: float,
) -> None:
    """Below its deadband the valve holds shut or its least opening, and the room rests there."""
    scenario = replace(
        S01_SETPOINT_STEP_SMALL,
        actuator_params=ActuatorParams(deadband_percent=deadband),
    )
    plant = PROFILE_MEASURED_P50
    _state, needed = runner.holding_start(scenario, plant)
    assert 0.0 < needed < deadband / 100.0

    facade, command = runner.start_holding(scenario, plant)
    (actuator,) = facade.actuators
    flow = actuator.flow_for(command)
    assert flow in (0.0, deadband / 100.0)
    assert actuator.applied_percent == command
    before = facade.plant.state
    for _ in range(20):
        facade.apply(30.0, command, scenario.outdoor_schedule(0.0), 0.0, None, True)
    after = facade.plant.state
    assert after.T_room == pytest.approx(before.T_room, abs=1e-9)
    assert after.T_rad == pytest.approx(before.T_rad, abs=1e-9)


def test_a_quantised_valve_starts_at_its_least_kept_opening_when_that_is_nearer() -> (
    None
):
    """The deadband rounds down to a closed position; the first kept one above it holds."""
    scenario = replace(
        S01_SETPOINT_STEP_SMALL,
        actuator_params=ActuatorParams(deadband_percent=16.0, quantize_percent=15.0),
    )
    plant = PROFILE_MEASURED_P50
    _state, needed = runner.holding_start(scenario, plant)
    assert 0.15 < needed < 0.225

    facade, command = runner.start_holding(scenario, plant)
    (actuator,) = facade.actuators
    assert command == 30.0
    assert actuator.flow_for(command) == pytest.approx(0.3)
