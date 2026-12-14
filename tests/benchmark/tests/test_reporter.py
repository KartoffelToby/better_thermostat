"""Reporter rendering tests."""

from __future__ import annotations

import math
import re

import pytest

from tests.benchmark.metrics import MetricValues
from tests.benchmark.reporter import (
    ScenarioResult,
    ScoredResult,
    _mean,
    _stdev,
    average_over_seeds,
    format_metric,
    render_daily_counts,
    render_per_scenario,
    render_plant_sweep,
    render_score_matrix,
    score_results,
)
from tests.benchmark.scoring import PROFILES, DimensionScores


def _m(
    rmse: float = 0.1,
    integral: float = 100.0,
    cycles: int = 10,
    writes_per_day: float = 0.0,
    starts_per_day: float = 0.0,
) -> MetricValues:
    return MetricValues(
        max_overshoot_K=0.2,
        max_undershoot_K=0.1,
        settling_time_min=10.0,
        steady_state_error_K=0.05,
        rmse_tracking_K=rmse,
        valve_cycle_count=cycles,
        integral_valve_percent_minutes=integral,
        delivered_heat_K=integral / 1000.0,
        heat_per_kelvin_K=1.0,
        total_valve_travel_percent=500.0,
        motor_start_count=0.0,
        motor_starts_per_day=starts_per_day,
        radio_write_count=0,
        radio_writes_per_day=writes_per_day,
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


def _scored(
    controller: str,
    scenario: str,
    overall: float,
    comfort: float = 0.9,
    actuator: float = 0.7,
    energy: float = 0.85,
    block_label: str = "",
    writes_per_day: float = 0.0,
    starts_per_day: float = 0.0,
) -> ScoredResult:
    return ScoredResult(
        controller=controller,
        scenario=scenario,
        metrics=_m(writes_per_day=writes_per_day, starts_per_day=starts_per_day),
        scores=DimensionScores(
            overall=overall, comfort=comfort, actuator=actuator, energy=energy
        ),
        block_label=block_label,
    )


def test_format_metric_renders_finite():
    """Format metric renders finite."""
    assert format_metric(1.234567, decimals=2) == "1.23"
    assert format_metric(0.0, decimals=3) == "0.000"


def test_format_metric_handles_inf_and_nan():
    """Format metric handles inf and nan."""
    assert format_metric(float("inf"), 2).strip() == "inf"
    assert format_metric(float("nan"), 2).strip() == "NaN"


def test_mean_empty_is_zero():
    """Mean empty is zero."""
    assert _mean([]) == 0.0


def test_mean_filters_nan():
    """Mean filters nan."""
    assert _mean([1.0, float("nan"), 3.0]) == 2.0


def test_stdev_one_value_is_zero():
    """Stdev one value is zero."""
    assert _stdev([0.5]) == 0.0


def test_stdev_empty_is_zero():
    """Stdev empty is zero."""
    assert _stdev([]) == 0.0


def test_stdev_two_values():
    """Stdev two values."""
    # pstdev of [1, 2] is 0.5 (population).
    assert abs(_stdev([1.0, 2.0]) - 0.5) < 1e-9


def test_score_results_joins_on_block_label():
    """Score results joins on block label."""
    results = {
        "block_a": [
            ScenarioResult(controller="pid", scenario="S01", metrics=_m()),
            ScenarioResult(controller="pid", scenario="S02", metrics=_m()),
        ]
    }
    oracle = {("block_a", "S01"): _m(), ("block_a", "S02"): _m()}
    scored = score_results(results, oracle, PROFILES["balanced"])
    assert len(scored) == 2
    assert {s.scenario for s in scored} == {"S01", "S02"}


def test_score_results_skips_when_oracle_missing():
    """Score results skips when oracle missing."""
    results = {
        "block_a": [
            ScenarioResult(controller="pid", scenario="S01", metrics=_m()),
            ScenarioResult(controller="pid", scenario="missing", metrics=_m()),
        ]
    }
    oracle = {("block_a", "S01"): _m()}  # no entry for "missing"
    scored = score_results(results, oracle, PROFILES["balanced"])
    assert len(scored) == 1
    assert scored[0].scenario == "S01"


def test_render_score_matrix_orders_by_overall_descending():
    """Render score matrix orders by overall descending."""
    items = [
        _scored("a", "S01", overall=0.7),
        _scored("a", "S02", overall=0.9),
        _scored("b", "S01", overall=0.95),
        _scored("b", "S02", overall=0.85),
    ]
    out = render_score_matrix(items, PROFILES["balanced"])
    # Header bits.
    assert "Score matrix" in out
    assert "comfort" in out
    assert "σ" in out
    # The higher-mean controller (b, mean 0.9) outranks a (mean 0.8) and
    # gets the * marker. Body rows start with a two-character marker
    # column followed by the controller name.
    lines = out.splitlines()
    a_idx = next(i for i, line in enumerate(lines) if re.match(r"^(  | \*)a\s", line))
    b_idx = next(i for i, line in enumerate(lines) if re.match(r"^(  | \*)b\s", line))
    assert b_idx < a_idx
    assert lines[b_idx].startswith(" *")


def test_render_score_matrix_handles_single_run():
    """Render score matrix handles single run."""
    items = [_scored("only", "S01", overall=0.8)]
    out = render_score_matrix(items, PROFILES["balanced"])
    assert "only" in out
    # σ = 0 for n = 1
    assert "0.000" in out


def test_render_per_scenario_lists_each_scenario_row():
    """Render per scenario lists each scenario row."""
    items = [
        _scored("pid", "S01", overall=0.8),
        _scored("pid", "S02", overall=0.7),
        _scored("mpc", "S01", overall=0.9),
        _scored("mpc", "S02", overall=0.6),
    ]
    out = render_per_scenario(items, PROFILES["balanced"])
    assert "S01" in out and "S02" in out
    assert "pid" in out and "mpc" in out


def test_render_plant_sweep_columns_and_cross_mean():
    """Render plant sweep columns and cross mean."""
    block_a = [_scored("pid", "S01", 0.8), _scored("pid", "S02", 0.7)]
    block_b = [_scored("pid", "S01", 0.85), _scored("pid", "S02", 0.75)]
    out = render_plant_sweep(
        {"plant=alpha": block_a, "plant=beta": block_b}, PROFILES["balanced"]
    )
    assert "Cross-plant" in out
    assert "plant=alpha" in out or "alpha" in out
    assert "plant=beta" in out or "beta" in out
    assert "mean" in out
    assert "±σ" in out


def test_render_plant_sweep_sorts_controllers_by_cross_mean():
    """Render plant sweep sorts controllers by cross mean."""
    block_a = [_scored("strong", "S01", 0.95), _scored("weak", "S01", 0.40)]
    block_b = [_scored("strong", "S01", 0.90), _scored("weak", "S01", 0.50)]
    out = render_plant_sweep(
        {"plant=a": block_a, "plant=b": block_b}, PROFILES["balanced"]
    )
    assert out.index("strong") < out.index("weak")


def test_score_results_threads_block_label():
    """score_results carries the block label into ScoredResult."""
    results = {"plant=a": [ScenarioResult("pid", "S01", _m())]}
    oracle = {("plant=a", "S01"): _m()}
    scored = score_results(results, oracle, PROFILES["balanced"])
    assert scored[0].block_label == "plant=a"


def test_per_scenario_qualifies_rows_per_block_label():
    """Same-named scenarios from different blocks render as separate rows."""
    scored = [
        _scored("pid", "S01", 0.9, block_label="plant=a"),
        _scored("pid", "S01", 0.5, block_label="plant=b"),
    ]
    out = render_per_scenario(scored, PROFILES["balanced"])
    assert "S01 [plant=a]" in out
    assert "S01 [plant=b]" in out


def test_plant_sweep_ranks_full_coverage_first():
    """A partially-covered controller sorts below full-sweep controllers."""
    scored_per_plant = {
        "plant=a": [
            _scored("low_full", "S01", 0.2),
            _scored("high_partial", "S01", 0.99),
        ],
        "plant=b": [_scored("low_full", "S01", 0.2)],
    }
    out = render_plant_sweep(scored_per_plant, PROFILES["balanced"])
    lines = out.splitlines()
    row_low = next(i for i, line in enumerate(lines) if "low_full" in line)
    row_high = next(i for i, line in enumerate(lines) if "high_partial" in line)
    assert row_low < row_high
    assert "2/2" in lines[row_low]
    assert "1/2" in lines[row_high]


def test_average_over_seeds_takes_the_mean_and_spread_per_cell():
    """Each cell's scores average over the seeds; the spread is max − min."""
    seed0 = [_scored("pid", "S01", 0.8, comfort=0.9), _scored("tpi", "S01", 0.6)]
    seed1 = [_scored("pid", "S01", 0.6, comfort=0.7), _scored("tpi", "S01", 0.6)]
    means, spreads = average_over_seeds([seed0, seed1])
    mean = {sr.controller: sr.scores for sr in means}
    spread = {sr.controller: sr.scores for sr in spreads}
    assert mean["pid"].overall == pytest.approx(0.7)
    assert mean["pid"].comfort == pytest.approx(0.8)
    assert spread["pid"].overall == pytest.approx(0.2)
    assert spread["tpi"].overall == pytest.approx(0.0)


def test_render_per_scenario_takes_a_title():
    out = render_per_scenario(
        [_scored("pid", "S01", 0.1)], PROFILES["balanced"], title="Spread"
    )
    assert "Spread — profile: balanced" in out


def test_average_over_seeds_keeps_plant_blocks_apart():
    """The same controller and scenario under two plant blocks stay two cells."""
    seed0 = [
        _scored("pid", "S01", 0.8, block_label="plant=a"),
        _scored("pid", "S01", 0.4, block_label="plant=b"),
    ]
    means, _ = average_over_seeds([seed0])
    by_block = {sr.block_label: sr.scores.overall for sr in means}
    assert by_block == {"plant=a": pytest.approx(0.8), "plant=b": pytest.approx(0.4)}


def test_average_over_seeds_keeps_cells_with_the_same_label_apart():
    """Two vendor presets share a controller label and stay two cells."""
    seed0 = [
        _scored("tpi+indirect_trv", "S01", 0.9),
        _scored("tpi+indirect_trv", "S01", 0.7),
    ]
    seed1 = [
        _scored("tpi+indirect_trv", "S01", 0.7),
        _scored("tpi+indirect_trv", "S01", 0.7),
    ]
    means, spreads = average_over_seeds([seed0, seed1])
    assert [sr.scores.overall for sr in means] == pytest.approx([0.8, 0.7])
    assert [sr.scores.overall for sr in spreads] == pytest.approx([0.2, 0.0])


def test_average_over_seeds_rejects_seeds_that_list_different_cells():
    with pytest.raises(ValueError, match="different cells"):
        average_over_seeds([[_scored("pid", "S01", 0.8)], [_scored("tpi", "S01", 0.8)]])


def test_an_assumed_plant_matrix_marks_no_best_row():
    out = render_score_matrix(
        [_scored("pid", "S01", 0.8), _scored("tpi", "S01", 0.6)],
        PROFILES["balanced"],
        ranks=False,
    )
    assert " *pid" not in out
    assert "rank no controller" in out


def test_average_over_seeds_takes_the_mean_of_the_daily_counts():
    """Starts and writes per day are per-seed counts, so the cell carries their mean."""
    seed0 = [_scored("pid", "S01", 0.8, writes_per_day=100.0, starts_per_day=10.0)]
    seed1 = [_scored("pid", "S01", 0.8, writes_per_day=50.0, starts_per_day=30.0)]
    means, _ = average_over_seeds([seed0, seed1])
    assert means[0].metrics.radio_writes_per_day == pytest.approx(75.0)
    assert means[0].metrics.motor_starts_per_day == pytest.approx(20.0)


def test_render_daily_counts_lists_cells_and_summary_rows():
    """Each scenario row holds writes per day; median, p90 and max summarise."""
    scored = [
        _scored("pid", f"S{i:02d}", 0.5, writes_per_day=float(10 * i))
        for i in range(1, 11)
    ] + [_scored("tpi", "S01", 0.5, writes_per_day=4.0)]
    out = render_daily_counts(scored, "radio_writes_per_day")
    lines = out.splitlines()
    assert "Radio writes per day per TRV" in out
    header = next(line for line in lines if line.strip().startswith("scenario"))
    assert header.split()[1:] == ["pid", "tpi"]
    assert (
        next(line for line in lines if line.strip().startswith("S10 ")).split()[1]
        == "100.0"
    )
    summary = {
        line.split()[0]: line.split()[1:]
        for line in lines
        if line.strip().split()[:1] in (["median"], ["p90"], ["max"])
    }
    assert summary["median"] == ["55.0", "4.0"]
    assert summary["p90"] == ["91.0", "4.0"]
    assert summary["max"] == ["100.0", "4.0"]


def test_render_daily_counts_summarises_only_the_recorded_cells():
    """A mode without recorded radio writes shows NaN, and its summary too."""
    scored = [
        _scored("default", "S01", 0.5, writes_per_day=math.nan),
        _scored("pid", "S01", 0.5, writes_per_day=8.0),
        _scored("pid", "S02", 0.5, writes_per_day=math.nan),
    ]
    out = render_daily_counts(scored, "radio_writes_per_day")
    summary = {
        line.split()[0]: line.split()[1:]
        for line in out.splitlines()
        if line.strip().split()[:1] in (["median"], ["max"])
    }
    assert summary["median"] == ["nan", "8.0"]
    assert summary["max"] == ["nan", "8.0"]


def test_render_daily_counts_rejects_an_unknown_count():
    with pytest.raises(ValueError, match="unknown count"):
        render_daily_counts([_scored("pid", "S01", 0.5)], "valve_cycle_count")


def test_the_scenario_tables_average_the_presets_of_one_label():
    """Two vendor presets in one cell show their mean, not the last one."""
    scored = [
        _scored("tpi+indirect_trv", "S01", 0.9, writes_per_day=100.0),
        _scored("tpi+indirect_trv", "S01", 0.7, writes_per_day=50.0),
    ]
    writes = render_daily_counts(scored, "radio_writes_per_day")
    scores = render_per_scenario(scored, PROFILES["balanced"])

    row = next(line for line in writes.splitlines() if line.strip().startswith("S01"))
    assert row.split()[1] == "75.0"
    row = next(line for line in scores.splitlines() if line.strip().startswith("S01"))
    assert row.split()[1] == "0.800"
