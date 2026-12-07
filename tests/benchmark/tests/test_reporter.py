"""Reporter rendering tests."""

from __future__ import annotations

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
    render_per_scenario,
    render_plant_sweep,
    render_score_matrix,
    room_regrets,
    score_results,
)
from tests.benchmark.scoring import PROFILES, DimensionScores


def _m(rmse: float = 0.1, integral: float = 100.0, cycles: int = 10) -> MetricValues:
    return MetricValues(
        max_overshoot_K=0.2,
        max_undershoot_K=0.1,
        settling_time_min=10.0,
        steady_state_error_K=0.05,
        rmse_tracking_K=rmse,
        valve_cycle_count=cycles,
        integral_valve_percent_minutes=integral,
        delivered_heat_K=integral / 1000.0,
        total_valve_travel_percent=500.0,
        time_above_setpoint_K_h=0.1,
        time_below_setpoint_K_h=0.1,
        valve_sweet_spot_residency_percent=50.0,
        discomfort_K_h=0.0,
        transient_duration_h=2.0,
    )


def _scored(
    controller: str,
    scenario: str,
    overall: float,
    comfort: float = 0.9,
    actuator: float = 0.7,
    energy: float = 0.85,
    block_label: str = "",
) -> ScoredResult:
    return ScoredResult(
        controller=controller,
        scenario=scenario,
        metrics=_m(),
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
        {"plant=alpha": block_a, "plant=beta": block_b},
        PROFILES["balanced"],
        layout="compact",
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
        {"plant=a": block_a, "plant=b": block_b}, PROFILES["balanced"], layout="compact"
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


def _table(out: str, title: str | None = None) -> str:
    """Return the first table in ``out``, or the one after ``title``."""
    start = 0 if title is None else out.index(title)
    rest = out[start:]
    header = rest.index("  controller")
    end = rest.find("\n\n", header)
    return rest[header:] if end == -1 else rest[header:end]


def _row(table: str, controller: str) -> list[str]:
    """Return the cells of ``controller``'s row in ``table``."""
    line = next(line for line in table.splitlines() if line.split()[:1] == [controller])
    return line.split()


def _order(table: str) -> list[str]:
    """Return the controllers of ``table`` in row order."""
    return [line.split()[0] for line in table.splitlines()[2:]]


def test_plant_sweep_ranks_a_higher_mean_above_a_higher_minimum():
    """A controller with one weak room but the higher mean ranks first."""
    scored_per_plant = {
        "plant=x": [_scored("peaky", "S01", 0.99), _scored("steady", "S01", 0.70)],
        "plant=y": [_scored("peaky", "S01", 0.50), _scored("steady", "S01", 0.70)],
        "plant=z": [_scored("peaky", "S01", 0.99), _scored("steady", "S01", 0.70)],
    }
    out = render_plant_sweep(scored_per_plant, PROFILES["balanced"])
    assert _order(_table(out)) == ["peaky", "steady"]
    # controller, three rooms, mean, min, worst regret, room, (flag), cov
    cells = _row(_table(out), "peaky")
    assert cells[4] == f"{(0.99 + 0.50 + 0.99) / 3:.3f}"
    assert cells[5] == "0.500"


def test_plant_sweep_room_weights_change_the_mean():
    """--room-weights weighs the rooms in the ranking mean and is named."""
    scored_per_plant = {
        "plant=x": [_scored("a", "S01", 0.9), _scored("b", "S01", 0.6)],
        "plant=y": [_scored("a", "S01", 0.5), _scored("b", "S01", 0.75)],
    }
    equal = render_plant_sweep(scored_per_plant, PROFILES["balanced"])
    weighted = render_plant_sweep(
        scored_per_plant, PROFILES["balanced"], room_weights={"plant=y": 3.0}
    )
    assert _order(_table(equal)) == ["a", "b"]
    assert _order(_table(weighted)) == ["b", "a"]
    assert "equal weights" in equal
    assert "weights x=1, y=3" in weighted
    assert _row(_table(weighted), "b")[3] == f"{(0.6 + 3 * 0.75) / 4:.3f}"


def test_room_regrets_take_the_better_reference_per_room():
    """Each room's reference is the better of TPI and PID on that room."""
    cell = {
        ("tpi", "x"): 0.8,
        ("pid", "x"): 0.6,
        ("tpi", "y"): 0.5,
        ("pid", "y"): 0.7,
        ("mpc_v2", "x"): 0.9,
        ("mpc_v2", "y"): 0.55,
    }
    regret = room_regrets(cell, ["tpi", "pid", "mpc_v2"], ["x", "y"], ("tpi", "pid"))
    assert regret[("mpc_v2", "x")] == pytest.approx(-0.1)
    assert regret[("mpc_v2", "y")] == pytest.approx(0.15)
    # A reference's regret is its gap to the other reference, or 0.
    assert regret[("tpi", "x")] == pytest.approx(0.0)
    assert regret[("pid", "x")] == pytest.approx(0.2)
    assert regret[("tpi", "y")] == pytest.approx(0.2)


def test_plant_sweep_flags_a_worst_regret_without_changing_the_order():
    """! marks a worst regret above the threshold; the mean still sorts."""
    scored_per_plant = {
        "plant=x": [
            _scored("tpi", "S01", 0.80),
            _scored("pid", "S01", 0.70),
            _scored("mpc_v2", "S01", 0.95),
        ],
        "plant=y": [
            _scored("tpi", "S01", 0.80),
            _scored("pid", "S01", 0.75),
            _scored("mpc_v2", "S01", 0.72),
        ],
    }
    out = render_plant_sweep(scored_per_plant, PROFILES["balanced"])
    table = _table(out)
    assert _order(table) == ["mpc_v2", "tpi", "pid"]
    assert _row(table, "mpc_v2")[5:9] == ["+0.080", "y", "!", "2/2"]
    assert _row(table, "tpi")[5:8] == ["+0.000", "x", "2/2"]
    relaxed = render_plant_sweep(
        scored_per_plant, PROFILES["balanced"], regret_threshold=0.1
    )
    assert _order(_table(relaxed)) == ["mpc_v2", "tpi", "pid"]
    assert "!" not in _row(_table(relaxed), "mpc_v2")
    regret = _table(out, "Regret per ranked room")
    assert _row(regret, "mpc_v2")[1:] == ["-0.150", "+0.080"]


def test_plant_sweep_keeps_the_assumed_rooms_out_of_the_mean():
    """RC3 rooms render in their own (assumed) block and do not rank."""
    scored_per_plant = {
        "plant=rc2": [
            _scored("tpi", "S01", 0.70),
            _scored("pid", "S01", 0.60),
            _scored("mpc_v2", "S01", 0.80),
        ],
        "plant=rc3": [
            _scored("tpi", "S01", 0.60),
            _scored("pid", "S01", 0.40),
            _scored("mpc_v2", "S01", 0.30),
        ],
    }
    out = render_plant_sweep(
        scored_per_plant, PROFILES["balanced"], assumed_plants={"plant=rc3"}
    )
    ranked = _table(out)
    assert "rc3" not in ranked.splitlines()[0]
    assert _row(ranked, "mpc_v2")[2] == "0.800"
    assert _order(ranked)[0] == "mpc_v2"
    assumed = _table(out, "Rooms at weight 0")
    assert "rc3 (assumed)" in assumed.splitlines()[0]
    assert _row(assumed, "mpc_v2")[1:] == ["0.300", "+0.300", "rc3", "!"]
    assert _order(assumed) == _order(ranked)


def test_plant_sweep_room_weights_move_an_assumed_room_into_the_mean():
    """Naming an RC3 room in the weights ranks it with the RC2 rooms."""
    scored_per_plant = {
        "plant=rc2": [_scored("a", "S01", 0.8), _scored("b", "S01", 0.7)],
        "plant=rc3": [_scored("a", "S01", 0.2), _scored("b", "S01", 0.7)],
    }
    out = render_plant_sweep(
        scored_per_plant,
        PROFILES["balanced"],
        assumed_plants={"plant=rc3"},
        room_weights={"plant=rc3": 1.0},
    )
    assert "Rooms at weight 0" not in out
    assert _order(_table(out)) == ["b", "a"]


def test_plant_sweep_coverage_counts_the_ranked_rooms_only():
    """A missing assumed-room cell neither costs coverage nor moves a row."""
    scored_per_plant = {
        "plant=x": [
            _scored("a", "S01", 0.9),
            _scored("b", "S01", 0.5),
            _scored("tpi", "S01", 0.6),
            _scored("pid", "S01", 0.6),
        ],
        "plant=rc3": [
            _scored("b", "S01", 0.5),
            _scored("tpi", "S01", 0.6),
            _scored("pid", "S01", 0.6),
        ],
    }
    out = render_plant_sweep(
        scored_per_plant, PROFILES["balanced"], assumed_plants={"plant=rc3"}
    )
    ranked = _table(out)
    assert _order(ranked)[0] == "a"
    assert _row(ranked, "a")[-1] == "1/1"


def test_plant_sweep_room_at_weight_0_stays_outside_the_ranked_table():
    """A room weighted 0 sets neither the mean, min, worst regret nor flag."""
    scored_per_plant = {
        "plant=rc2": [
            _scored("tpi", "S01", 0.70),
            _scored("pid", "S01", 0.60),
            _scored("m", "S01", 0.80),
        ],
        "plant=y": [
            _scored("tpi", "S01", 0.70),
            _scored("pid", "S01", 0.60),
            _scored("m", "S01", 0.20),
        ],
        "plant=rc3": [
            _scored("tpi", "S01", 0.70),
            _scored("pid", "S01", 0.60),
            _scored("m", "S01", 0.20),
        ],
    }
    out = render_plant_sweep(
        scored_per_plant,
        PROFILES["balanced"],
        assumed_plants={"plant=rc3"},
        room_weights={"plant=y": 0.0, "plant=rc3": 0.0},
    )
    ranked = _table(out)
    assert ranked.splitlines()[0].split()[:3] == ["controller", "rc2", "mean"]
    # controller, rc2, mean, min, worst regret, room, (flag), cov
    assert _row(ranked, "m")[1:7] == ["0.800", "0.800", "0.800", "-0.100", "rc2", "1/1"]
    unranked = _table(out, "Rooms at weight 0")
    assert unranked.splitlines()[0].split()[1:4] == ["y", "rc3", "(assumed)"]
    assert _row(unranked, "m")[3:] == ["+0.500", "y", "!"]


def test_plant_sweep_with_no_room_above_0_says_so():
    out = render_plant_sweep(
        {"plant=x": [_scored("tpi", "S01", 0.8), _scored("pid", "S01", 0.7)]},
        PROFILES["balanced"],
        room_weights={"plant=x": 0.0},
    )
    assert "No room weighs above 0; rows rank by coverage alone." in out


def test_plant_sweep_names_the_implicit_references():
    """References that ran only for the regret are named in the heading."""
    out = render_plant_sweep(
        {"plant=x": [_scored("tpi", "S01", 0.8), _scored("pid", "S01", 0.7)]},
        PROFILES["balanced"],
        implicit_references=("tpi", "pid"),
    )
    assert "tpi and pid ran as the regret reference only" in out


def test_plant_sweep_without_a_reference_leaves_the_regret_empty():
    out = render_plant_sweep(
        {"plant=x": [_scored("linear_p", "S01", 0.8)]}, PROFILES["balanced"]
    )
    assert "Neither tpi nor pid ran" in out
    # controller, room, mean, min, worst regret, room, cov
    assert _row(_table(out), "linear_p")[2:6] == ["0.800", "0.800", "-", "-"]


def test_plant_sweep_headers_keep_the_doe_sfd_plants_apart():
    """Plant headers are not truncated, so the three doe_sfd_* stay distinct."""
    names = ("doe_sfd_pre1980", "doe_sfd_2004", "doe_sfd_2010")
    out = render_plant_sweep(
        {f"plant={n}": [_scored("pid", "S01", 0.8)] for n in names},
        PROFILES["balanced"],
    )
    header = _table(out).splitlines()[0]
    for name in names:
        assert name in header.split()


def test_plant_sweep_compact_layout_renders_the_plain_table():
    """layout="compact" shows the plant cells, mean, σ and coverage only."""
    out = render_plant_sweep(
        {"plant=alpha": [_scored("pid", "S01", 0.8)]},
        PROFILES["balanced"],
        assumed_plants={"plant=alpha"},
        layout="compact",
    )
    assert "regret" not in out
    assert "(assumed)" not in out
    header = _table(out).splitlines()[0]
    assert header.split() == ["controller", "plant=alpha", "mean", "±σ", "cov"]
    assert _row(_table(out), "pid")[1:] == ["0.800", "0.800", "0.000", "1/1"]
