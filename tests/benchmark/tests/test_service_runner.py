"""Service runs: multi-day scenarios, per-day scoring and the headline."""

from __future__ import annotations

from dataclasses import replace
import logging
from typing import Any, override

import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
    ReidConfig,
    ReidFit,
    ReidOutcome,
    ReidSample,
    ReidStatus,
)
from tests.benchmark import service_runner
from tests.benchmark.adapters.base import BenchmarkContext, BenchmarkOutput
from tests.benchmark.adapters.mpc_v2_production_adapter import (
    ReidAttempt,
    _longest_heating_run,
    describe_reid_attempt,
)
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.adapters.tpi_adapter import TpiAdapter
from tests.benchmark.metrics import TimeSeries
from tests.benchmark.plant import PROFILE_MEASURED_P50, PROFILE_MEASURED_P90
from tests.benchmark.runner import (
    ADAPTER_FACTORIES,
    HOLDOUT_RULE,
    MEASURED_ROOMS,
    REALISATION_BASE,
    ROOM_SETS,
)
from tests.benchmark.scenarios import ALL_SCENARIOS
from tests.benchmark.service_runner import (
    STEP_SECONDS,
    day_metrics,
    headline,
    periods,
    run_service,
    simulate_service,
)
from tests.benchmark.service_scenarios import (
    COMFORT_TEMPERATURE,
    SECONDS_PER_DAY,
    SERVICE_SCENARIOS,
    SETBACK_TEMPERATURE,
    daily_airing,
    daily_setback,
    setback_sine,
    winter_weather,
)

HOUR = 3600.0


def _series(times: list[float]) -> TimeSeries:
    zeros = [0.0] * len(times)
    return TimeSeries(
        t_s=times,
        T_room=zeros,
        T_setpoint=zeros,
        valve_percent=zeros,
        heat_to_room_K_per_min=zeros,
    )


def test_window_includes_the_start_and_excludes_the_end() -> None:
    """Adjacent windows share no sample and together hold every one."""
    series = _series([0.0, 30.0, 60.0, 90.0])
    assert list(series.window(0.0, 60.0).t_s) == [0.0, 30.0]
    assert list(series.window(60.0, 120.0).t_s) == [60.0, 90.0]


def test_window_without_a_sample_raises() -> None:
    """An empty window is an error, not an empty series."""
    with pytest.raises(ValueError, match="no sample"):
        _series([0.0, 30.0]).window(40.0, 50.0)


def test_daily_setback_switches_at_six_and_at_twenty_two() -> None:
    """The comfort hours are 06:00 up to 22:00 on every day."""
    for day in (0, 3):
        base = day * SECONDS_PER_DAY
        assert daily_setback(base + 6 * HOUR - 1) == SETBACK_TEMPERATURE
        assert daily_setback(base + 6 * HOUR) == COMFORT_TEMPERATURE
        assert daily_setback(base + 22 * HOUR - 1) == COMFORT_TEMPERATURE
        assert daily_setback(base + 22 * HOUR) == SETBACK_TEMPERATURE


def test_daily_airing_lasts_a_quarter_hour_from_eight() -> None:
    """The window opens at 08:00 for 15 minutes, every day."""
    base = 2 * SECONDS_PER_DAY
    assert not daily_airing(base + 8 * HOUR - 1)
    assert daily_airing(base + 8 * HOUR)
    assert daily_airing(base + 8.25 * HOUR - 1)
    assert not daily_airing(base + 8.25 * HOUR)


def test_service_scenarios_stay_out_of_the_single_scenario_registry() -> None:
    """The scenario library holds no service scenario."""
    for build in SERVICE_SCENARIOS.values():
        assert build(1, 0).name not in ALL_SCENARIOS


def test_scenarios_last_the_requested_days() -> None:
    """Both scenarios are built for the horizon asked for."""
    assert setback_sine(5).duration_minutes == 5 * 24 * 60
    assert winter_weather(3).duration_minutes == 3 * 24 * 60
    assert winter_weather(3).window_open_schedule is daily_airing


def test_periods_cut_to_the_service() -> None:
    """Day 1, days 2–3, days 4–7 and days 8 to the end."""
    assert periods(14) == [(1, 1), (2, 3), (4, 7), (8, 14)]
    assert periods(10) == [(1, 1), (2, 3), (4, 7), (8, 10)]
    assert periods(5) == [(1, 1), (2, 3), (4, 5)]
    assert periods(1) == [(1, 1)]


def test_a_day_is_a_day_on_a_slow_room() -> None:
    """A day of service is a calendar day in the slowest measured room as well."""
    series = simulate_service(
        TpiAdapter(), PROFILE_MEASURED_P90, setback_sine(1), days=1, seed=0
    )
    assert series.t_s[0] == 0.0
    assert series.t_s[-1] == SECONDS_PER_DAY - STEP_SECONDS
    assert len(series.t_s) == SECONDS_PER_DAY / STEP_SECONDS


def test_days_split_at_midnight_with_equal_samples() -> None:
    """Every day is scored on its own samples, all days the same count."""
    series = simulate_service(
        TpiAdapter(), PROFILE_MEASURED_P50, setback_sine(2), days=2, seed=0
    )
    first, second = (
        series.window(d * SECONDS_PER_DAY, (d + 1) * SECONDS_PER_DAY) for d in range(2)
    )
    assert len(first.t_s) == len(second.t_s)
    assert second.t_s[0] == SECONDS_PER_DAY
    assert len(day_metrics(series, 2)) == 2


def test_a_scenario_shorter_than_the_service_raises() -> None:
    """The weather slice ends with the scenario, so no run outlasts it."""
    with pytest.raises(ValueError, match="shorter"):
        simulate_service(
            TpiAdapter(), PROFILE_MEASURED_P50, setback_sine(1), days=2, seed=0
        )


def test_two_days_in_the_median_room_score_each_day_and_repeat() -> None:
    """A two-day service measures both days and runs the same twice."""
    result = run_service(
        PidAdapter, PROFILE_MEASURED_P50, setback_sine(2), days=2, seed=0
    )
    assert len(result.day_metrics) == len(result.day_views) == 2
    again = run_service(
        PidAdapter, PROFILE_MEASURED_P50, setback_sine(2), days=2, seed=0
    )
    assert again == result


class _RecordingTpi(TpiAdapter):
    """TPI that records every reset, every export and the time of every step."""

    def __init__(self) -> None:
        super().__init__()
        self.resets: list[dict[str, Any] | None] = []
        self.exports: list[dict[str, Any]] = []
        self.step_times: list[float] = []

    @override
    def reset(self, prior: dict[str, Any] | None = None) -> None:
        self.resets.append(prior)
        super().reset(prior)

    @override
    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        self.step_times.append(ctx.t)
        return super().step(ctx)

    @override
    def export_state(self) -> dict[str, Any]:
        state = super().export_state()
        self.exports.append(state)
        return state


def test_one_adapter_serves_every_day() -> None:
    """The adapter is reset once and steps on through midnight into day 2."""
    adapter = _RecordingTpi()
    simulate_service(adapter, PROFILE_MEASURED_P50, setback_sine(2), days=2, seed=0)
    assert adapter.resets == [None]
    assert adapter.step_times[0] < SECONDS_PER_DAY <= adapter.step_times[-1]


def test_a_restart_rehydrates_from_what_the_adapter_exported() -> None:
    """At the restart day the adapter is reset once more, from its own export."""
    adapter = _RecordingTpi()
    simulate_service(
        adapter,
        PROFILE_MEASURED_P50,
        setback_sine(2),
        days=2,
        seed=0,
        restart_at_day=1.0,
    )
    assert len(adapter.exports) == 1
    assert adapter.exports[0]
    assert adapter.resets == [None, adapter.exports[0]]
    assert adapter.step_times[-1] >= SECONDS_PER_DAY


def _scores(**by_room: tuple[float, float, float]) -> dict[tuple[str, str], float]:
    """Return (controller, room) scores for a candidate, tpi and pid per room."""
    out: dict[tuple[str, str], float] = {}
    for room, (candidate, tpi, pid) in by_room.items():
        out[("candidate", room)] = candidate
        out[("tpi", room)] = tpi
        out[("pid", room)] = pid
    return out


def test_headline_ranks_by_mean_and_flags_without_reordering() -> None:
    """The mean ranks; the regret flag only marks a room."""
    scores = _scores(a=(0.95, 0.70, 0.60), b=(0.50, 0.62, 0.65))
    rows = headline(scores, ["candidate", "tpi", "pid"], ["a", "b"])
    assert [row.controller for row in rows] == ["candidate", "tpi", "pid"]
    candidate = rows[0]
    assert candidate.mean == pytest.approx(0.725)
    assert candidate.worst_regret == pytest.approx(0.15)
    assert (candidate.worst_regret_room, candidate.flagged) == ("b", True)
    tpi = rows[1]
    assert tpi.worst_regret == pytest.approx(0.03)
    assert not tpi.flagged


def test_headline_threshold_is_configurable() -> None:
    """The regret threshold only moves the flag."""
    scores = _scores(a=(0.60, 0.70, 0.60))
    (strict,) = (r for r in headline(scores, ["candidate"], ["a"], 0.2))
    assert not strict.flagged


def test_measured_rooms_are_measured_and_the_rest_assumed() -> None:
    """The measured and fitted rooms rank; underfloor heating is reported apart."""
    for room in [*MEASURED_ROOMS, *ROOM_SETS["train"], *ROOM_SETS["holdout"]]:
        assert not service_runner.is_assumed(room)
    assert service_runner.is_assumed("underfloor")


@pytest.mark.slow
def test_cli_gives_the_room_set_an_interval_and_compares(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The headline over a room set carries intervals, ranks and comparisons."""
    argv = ["--days", "1", "--rooms", "gate", "--controller", "linear_p"]
    assert service_runner.main([*argv, "--compare", "pid", "tpi", "--jobs", "1"]) == 0
    out = capsys.readouterr().out
    for room in ROOM_SETS["gate"]:
        assert room in out
    title = "Measured rooms, ranked by the mean"
    assert set(_headline_controllers(out, title)) == {"linear_p", "pid", "tpi"}
    rows = out.split(title, 1)[1].split("\n\n", 1)[0].splitlines()[2:]
    assert rows and all(" [" in row for row in rows)
    assert "Adjacent ranks over the measured rooms" in out
    requested = out.split("Requested comparisons", 1)[1].strip().splitlines()
    assert requested[0].startswith("pid − tpi")


@pytest.mark.slow
def test_cli_reminds_a_holdout_run_of_its_rule(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A holdout run prints the rule and runs exactly the holdout rooms."""
    seen: set[str] = set()
    real = service_runner._run_unit
    first_room = ROOM_SETS["holdout"][0]
    runs: dict[str, service_runner.ServiceResult] = {}

    def _record(unit: service_runner._Unit) -> service_runner.ServiceResult:
        """Run each controller in the first room only and reuse it elsewhere."""
        seen.add(unit.plant)
        if unit.controller not in runs:
            runs[unit.controller] = real(replace(unit, plant=first_room))
        return replace(runs[unit.controller], plant=unit.plant)

    monkeypatch.setattr(service_runner, "_run_unit", _record)
    argv = ["--days", "1", "--rooms", "holdout", "--controller", "tpi", "--jobs", "1"]
    assert service_runner.main(argv) == 0
    assert seen == set(ROOM_SETS["holdout"])
    assert HOLDOUT_RULE in capsys.readouterr().out


@pytest.mark.slow
def test_cli_runs_references_and_splits_assumed_rooms(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TPI and PID run for the regret, and assumed rooms sit in their own block."""
    assert (
        service_runner.main(
            [
                "--days",
                "1",
                "--plant",
                "measured_p10",
                "--plant",
                "underfloor",
                "--controller",
                "linear_p",
                "--jobs",
                "1",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "(tpi, pid run for the regret, not requested)" in out
    assert out.count("(tpi, pid run for the regret, not requested)") == 1
    assert "Headline, day 1:" in out
    assert "Measured rooms, ranked by the mean" in out
    assert "Assumed rooms, in the measured order" in out
    assert "underfloor (assumed)" in out
    assert "measured_p10 (assumed)" not in out


def _headline_controllers(out: str, title: str) -> list[str]:
    """Return the controllers of one headline block, in printed order."""
    block = out.split(title, 1)[1].split("\n\n", 1)[0].splitlines()
    return [line.split()[0] for line in block[2:]]


@pytest.mark.slow
def test_assumed_rooms_alone_keep_the_requested_order(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Without a measured room the assumed rooms rank nothing either."""
    argv = ["--days", "1", "--plant", "underfloor", "--jobs", "1"]
    assert (
        service_runner.main([*argv, "--controller", "tpi", "--controller", "pid"]) == 0
    )
    out = capsys.readouterr().out
    assert "Measured rooms" not in out
    title = "Assumed rooms, in the requested order"
    assert _headline_controllers(out, title) == ["tpi", "pid"]
    assert (
        service_runner.main([*argv, "--controller", "pid", "--controller", "tpi"]) == 0
    )
    out = capsys.readouterr().out
    assert _headline_controllers(out, title) == ["pid", "tpi"]


@pytest.mark.slow
def test_cli_with_seeds_and_restart_matches_across_workers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every day, a restart and two seeds; workers change nothing."""
    argv = [
        "--days",
        "1",
        "--plant",
        "measured_p10",
        "--controller",
        "linear_p",
        "--per-day",
        "--restart-at-day",
        "0.5",
        "--seeds",
        "2",
        "--regret-threshold",
        "0.5",
    ]
    assert service_runner.main([*argv, "--jobs", "1"]) == 0
    serial = capsys.readouterr().out
    assert service_runner.main([*argv, "--jobs", "2"]) == 0
    assert capsys.readouterr().out == serial
    assert "2 seed(s); restart at day 0.5" in serial
    assert "'!' above 0.50" in serial
    assert "Score per day" in serial
    rows = _headline_controllers(serial, "Measured rooms, ranked by the mean")
    assert set(rows) == {"linear_p", "tpi", "pid"}


@pytest.mark.slow
def test_cli_without_a_controller_runs_tpi_and_pid(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no controller requested the service runs TPI and PID alone."""
    argv = ["--days", "1", "--plant", "measured_p10", "--jobs", "1"]
    assert service_runner.main(argv) == 0
    out = capsys.readouterr().out
    assert "run for the regret" not in out
    rows = _headline_controllers(out, "Measured rooms, ranked by the mean")
    assert set(rows) == {"tpi", "pid"}


@pytest.mark.parametrize(
    "argv",
    [
        ["--controller", "nope"],
        ["--days", "0"],
        ["--restart-at-day", "20"],
        # After the last control step at 86 370 s: the restart never fires.
        ["--days", "1", "--restart-at-day", "0.9999"],
        ["--jobs", "0"],
        # Realisation 1000 is the first holdout room's.
        ["--seeds", "1001"],
        # The reference runs on its own and is no candidate.
        ["--controller", "ideal_oracle"],
        ["--compare", "ideal_oracle", "pid"],
        # No measured room to compare over.
        ["--days", "1", "--plant", "underfloor", "--compare", "pid", "tpi"],
    ],
)
def test_cli_rejects_bad_arguments(argv: list[str]) -> None:
    """Bad arguments stop before anything runs."""
    with pytest.raises(SystemExit):
        service_runner.main(argv)


def test_a_holdout_room_runs_the_holdout_realisations_however_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A holdout room named with --plant draws the realisations --rooms holdout gives it."""
    seen: list[service_runner._Unit] = []

    class _UnitSeenError(Exception):
        """Stops the sweep once its first unit is scheduled."""

    def _record(unit: service_runner._Unit) -> service_runner.ServiceResult:
        seen.append(unit)
        raise _UnitSeenError

    monkeypatch.setattr(service_runner, "_run_unit", _record)
    holdout_room = ROOM_SETS["holdout"][0]
    with pytest.raises(_UnitSeenError):
        service_runner.main(
            [
                "--days",
                "1",
                "--plant",
                holdout_room,
                "--controller",
                "tpi",
                "--jobs",
                "1",
            ]
        )
    (unit,) = seen
    assert unit.plant == holdout_room
    assert unit.seed == unit.events == REALISATION_BASE["holdout"]


@pytest.mark.slow
def test_a_serial_sweep_leaves_logging_on(capsys: pytest.CaptureFixture[str]) -> None:
    """Silencing the controllers is the worker processes' business, not the caller's."""
    assert (
        service_runner.main(
            [
                "--days",
                "1",
                "--plant",
                "measured_p50",
                "--controller",
                "tpi",
                "--jobs",
                "1",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert logging.root.manager.disable == logging.NOTSET


def _sample(t_min: float, room: float, u: float, **kwargs: Any) -> ReidSample:
    return ReidSample(t_s=t_min * 60.0, T_room=room, u_frac=u, T_outdoor=5.0, **kwargs)


def test_the_longest_heating_run_is_cut_where_a_segment_is_cut() -> None:
    """A window, a valve below the threshold and a long gap each end a run."""
    samples = [
        *(_sample(m, 20.0 + 0.01 * m, 0.6) for m in range(0, 30, 5)),
        _sample(30, 20.3, 0.6, window_open=True),
        *(_sample(m, 20.0 + 0.02 * (m - 35), 0.8) for m in range(35, 80, 5)),
        _sample(80, 20.9, 0.2),
        _sample(85, 20.9, 0.6),
        _sample(200, 21.0, 0.6),
    ]

    minutes, rise = _longest_heating_run(samples, ReidConfig())

    assert minutes == pytest.approx(40.0)
    assert rise == pytest.approx(0.8)


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (ReidOutcome(status="insufficient_data", n_segments=1), "1 of 3 segments"),
        (
            ReidOutcome(
                status="rejected",
                n_segments=3,
                fit=ReidFit(
                    tau_room_min=900.0,
                    gain_heater=2.0,
                    rmse_prior_K=0.2,
                    rmse_fit_K=0.19,
                ),
            ),
            "fit does not beat the prior on the holdout",
        ),
    ],
)
def test_an_attempt_says_why_it_was_not_accepted(
    outcome: ReidOutcome, reason: str
) -> None:
    """A fit that was not adopted names its reason; a rejected one its fit."""
    attempt = describe_reid_attempt(
        60.0, [_sample(0, 20.0, 0.6)], outcome, on_start_model=True
    )

    assert attempt.reason == reason
    assert attempt.status == outcome.status
    assert attempt.tau_room_min == (900.0 if outcome.fit is not None else None)


def test_three_segments_without_a_heat_up_before_the_holdout_say_so() -> None:
    """Enough segments with the only heat-up last is a reason of its own."""
    samples = [
        *(_sample(m, 21.0 - 0.01 * m, 0.0) for m in range(0, 60, 5)),
        *(_sample(m, 21.0 - 0.01 * (m - 100), 0.0) for m in range(100, 160, 5)),
        *(_sample(m, 20.0 + 0.03 * (m - 200), 0.9) for m in range(200, 260, 5)),
    ]
    outcome = ReidOutcome(status="insufficient_data", n_segments=3)

    attempt = describe_reid_attempt(0.0, samples, outcome, on_start_model=True)

    assert (attempt.heatups, attempt.cooldowns) == (1, 2)
    assert attempt.reason == "no heat-up before the holdout"


def test_a_service_records_the_fits_mpc_v2_ran() -> None:
    """MPC v2 with re-identification runs fits during service; the result keeps them."""
    result = run_service(
        ADAPTER_FACTORIES["mpc_v2+reid"],
        PROFILE_MEASURED_P50,
        setback_sine(2),
        days=2,
        seed=0,
    )
    pid = run_service(PidAdapter, PROFILE_MEASURED_P50, setback_sine(2), days=2, seed=0)
    shipped = run_service(
        ADAPTER_FACTORIES["mpc_v2"],
        PROFILE_MEASURED_P50,
        setback_sine(2),
        days=2,
        seed=0,
    )

    assert result.reid_attempts
    assert all(0.0 < a.t_s < 2 * SECONDS_PER_DAY for a in result.reid_attempts)
    assert pid.reid_attempts == ()
    assert shipped.reid_attempts == ()
    first = next(
        (i for i, a in enumerate(result.reid_attempts) if a.status == "accepted"),
        len(result.reid_attempts),
    )
    assert all(a.on_start_model for a in result.reid_attempts[: first + 1])
    assert not any(a.on_start_model for a in result.reid_attempts[first + 1 :])


def _attempt(
    t_s: float,
    status: ReidStatus,
    reason: str = "",
    tau: float | None = None,
    *,
    heating_minutes: float = 24.0,
    on_start_model: bool = True,
) -> ReidAttempt:
    return ReidAttempt(
        t_s=t_s,
        status=status,
        reason=reason,
        heatups=1,
        cooldowns=2,
        longest_heating_minutes=heating_minutes,
        longest_heating_rise_kelvin=0.4,
        tau_room_min=tau,
        gain_heater=None if tau is None else 2.0,
        on_start_model=on_start_model,
    )


def _result(controller: str, room: str, seed: int, *attempts: ReidAttempt):
    return service_runner.ServiceResult(
        controller=controller,
        plant=room,
        seed=seed,
        day_metrics=(),
        day_views=(),
        reid_attempts=attempts,
    )


def test_the_reid_report_gives_each_room_its_first_fit_and_reason() -> None:
    """Accepted seeds, the first day, counts and the commonest reason per room."""
    results = [
        _result(
            "mpc_v2",
            "measured_p50",
            0,
            _attempt(HOUR, "insufficient_data", "1 of 3 segments"),
            _attempt(SECONDS_PER_DAY + 12 * HOUR, "accepted", tau=700.0),
        ),
        _result("mpc_v2", "measured_p50", 1, _attempt(HOUR, "rejected", "worse")),
        _result(
            "mpc_v2", "measured_p90", 0, _attempt(HOUR, "insufficient_data", "too few")
        ),
        _result("pid", "measured_p50", 0),
    ]

    lines = service_runner.render_reid(
        results, ["mpc_v2", "pid"], ["measured_p50", "measured_p90"]
    )

    row_a = next(
        line for line in lines if line.startswith("mpc_v2") and " measured_p50 " in line
    )
    row_b = next(
        line for line in lines if line.startswith("mpc_v2") and " measured_p90 " in line
    )
    assert row_a.split()[2:5] == ["1/2", "2.5", "1/1/1"]
    assert "700" in row_a
    assert row_b.split()[2:5] == ["0/1", "-", "0/0/1"]
    assert "too few" in row_b
    assert not any(line.startswith("pid") for line in lines)
    assert lines[-1] == "mpc_v2: an accepted fit in 1 of 2 rooms"


def test_the_reid_report_is_empty_without_a_fit() -> None:
    """A sweep without a re-identifying controller adds no re-identification table."""
    assert (
        service_runner.render_reid(
            [_result("pid", "measured_p50", 0)], ["pid"], ["measured_p50"]
        )
        == []
    )


def _row(lines: list[str], room: str) -> str:
    return next(
        line for line in lines if line.startswith("mpc_v2") and f" {room} " in line
    )


@pytest.mark.parametrize("order", [(0, 1), (1, 0)], ids=["seed-order", "reversed"])
def test_the_reid_report_takes_the_latest_acceptance_over_the_seeds(order) -> None:
    """The time constant shown is the latest accepted fit, whatever the seed order."""
    seeds = {
        0: _result(
            "mpc_v2",
            "measured_p50",
            0,
            _attempt(HOUR, "accepted", tau=500.0),
            _attempt(3 * SECONDS_PER_DAY, "accepted", tau=900.0, on_start_model=False),
        ),
        1: _result(
            "mpc_v2",
            "measured_p50",
            1,
            _attempt(2 * SECONDS_PER_DAY, "accepted", tau=700.0),
        ),
    }

    lines = service_runner.render_reid(
        [seeds[i] for i in order], ["mpc_v2"], ["measured_p50"]
    )

    cells = _row(lines, "measured_p50").split()
    assert cells[4] == "3/0/0"
    assert cells[5] == "900"


def test_the_reid_report_breaks_a_tie_between_reasons_alphabetically() -> None:
    """Two reasons given equally often show the same one in every process."""
    results = [
        _result(
            "mpc_v2",
            "measured_p50",
            0,
            _attempt(HOUR, "rejected", "fit does not beat the prior on the holdout"),
            _attempt(2 * HOUR, "insufficient_data", "1 of 3 segments"),
        )
    ]

    lines = service_runner.render_reid(results, ["mpc_v2"], ["measured_p50"])

    assert "1 of 3 segments" in _row(lines, "measured_p50")


def test_the_reid_report_measures_heating_runs_on_the_start_model_only() -> None:
    """A heating run a fit saw after the first adoption is left out."""
    results = [
        _result(
            "mpc_v2",
            "measured_p50",
            0,
            _attempt(HOUR, "accepted", tau=500.0, heating_minutes=30.0),
            _attempt(
                2 * HOUR,
                "rejected",
                "worse",
                tau=600.0,
                heating_minutes=800.0,
                on_start_model=False,
            ),
        )
    ]

    lines = service_runner.render_reid(results, ["mpc_v2"], ["measured_p50"])

    assert "30 min" in _row(lines, "measured_p50")
    assert "800 min" not in _row(lines, "measured_p50")
