"""The run cache: what a key depends on, and that a stored run reads back equal."""

from __future__ import annotations

from dataclasses import fields
import json
import math
from pathlib import Path
import subprocess
import sys

import pytest

from tests.benchmark import cell_cache, runner
from tests.benchmark.cell_cache import REPO_ROOT, CellCache
from tests.benchmark.metrics import MetricValues
from tests.benchmark.reporter import ScenarioResult
from tests.benchmark.scoring import DimensionScores

_REFERENCE_MODULES = (
    "tests.benchmark.actuator",
    "tests.benchmark.adapters.oracle",
    "tests.benchmark.input_stage",
    "tests.benchmark.metrics",
    "tests.benchmark.multi_trv_plant",
    "tests.benchmark.plant",
    "tests.benchmark.rooms",
    "tests.benchmark.scenarios",
    "tests.benchmark.schedules",
    "tests.benchmark.scoring",
    "tests.benchmark.sensor",
    "custom_components.better_thermostat.core.watchdog",
)


def test_the_reference_path_loads_no_controller_code() -> None:
    """A reference key may leave out the controllers only while the reference path imports none."""
    script = (
        "import importlib, json, sys\n"
        f"for name in {_REFERENCE_MODULES!r}:\n"
        "    importlib.import_module(name)\n"
        "print(json.dumps([getattr(m, '__file__', None) for m in list(sys.modules.values())]))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = [Path(f).resolve() for f in json.loads(out.stdout) if f]
    controller = [
        path
        for path in loaded
        if path.is_relative_to(REPO_ROOT) and cell_cache._is_controller_source(path)
    ]
    adapters = [
        path
        for path in loaded
        if path.parent == cell_cache.BENCHMARK_DIR / "adapters"
        and path.name not in cell_cache.REFERENCE_ADAPTERS
    ]
    assert controller == []
    assert adapters == []


def test_the_reference_key_leaves_out_exactly_the_controllers() -> None:
    reference = set(cell_cache._benchmark_files(with_controllers=False))
    candidate = set(cell_cache._benchmark_files(with_controllers=True))
    adapters = cell_cache.BENCHMARK_DIR / "adapters"
    assert adapters / "oracle.py" in reference
    assert adapters / "pid_adapter.py" not in reference
    assert adapters / "pid_adapter.py" in candidate
    assert cell_cache.BENCHMARK_DIR / "plant.py" in reference
    assert not any(
        "tests" in p.relative_to(cell_cache.BENCHMARK_DIR).parts[:-1] for p in candidate
    )

    integration = set(cell_cache._integration_files(with_controllers=False))
    tpi = REPO_ROOT / "custom_components/better_thermostat/utils/calibration/tpi.py"
    assert tpi not in integration
    assert tpi in set(cell_cache._integration_files(with_controllers=True))
    assert (
        REPO_ROOT / "custom_components/better_thermostat/core/watchdog.py"
        in integration
    )
    assert cell_cache.code_fingerprint(reference=True) != cell_cache.code_fingerprint(
        reference=False
    )


def test_every_controller_source_exists() -> None:
    """A renamed controller file would otherwise drop out of the exclusion silently."""
    for entry in cell_cache.CONTROLLER_SOURCES:
        assert (REPO_ROOT / entry).exists(), entry


def test_a_cache_runs_only_the_missing_cells(tmp_path: Path) -> None:
    computed: list[list[str]] = []

    def compute(cells: list[str]) -> dict[str, int]:
        computed.append(list(cells))
        return {cell: len(cell) for cell in cells}

    cache = CellCache(tmp_path)
    first = cache.run(["a", "bb"], compute, lambda cell: cell == "a")
    second = cache.run(["a", "bb", "ccc"], compute, lambda cell: cell == "a")
    assert first == {"a": 1, "bb": 2}
    assert second == {"a": 1, "bb": 2, "ccc": 3}
    assert computed == [["a", "bb"], ["ccc"]]
    assert (cache.hits, cache.misses) == (2, 3)


def test_a_reference_and_a_candidate_key_differ(tmp_path: Path) -> None:
    cache = CellCache(tmp_path)
    assert cache._path("cell", reference=True) != cache._path("cell", reference=False)


@pytest.mark.parametrize(
    "content", [b"not a pickle", b"\x80\xff."], ids=["garbage", "bad-protocol"]
)
def test_an_unreadable_entry_counts_as_missing(tmp_path: Path, content: bytes) -> None:
    cache = CellCache(tmp_path)
    path = cache._path("cell", reference=False)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    assert cache.get("cell", reference=False) is None


def test_a_stored_run_reads_back_equal(tmp_path: Path) -> None:
    room = next(iter(runner.ROOM_SETS["gate"]))
    cells = [
        runner._Cell(label, "S07_outdoor_step_cold", room, 0, False, (), 60.0, False)
        for label in (runner.ORACLE, "pid")
    ]
    fresh = runner._run_cells(cells, 1)
    cache = CellCache(tmp_path)
    runner._run_cells(cells, 1, cache)
    stored = runner._run_cells(cells, 1, cache)
    assert cache.hits == len(cells)
    for cell in cells:
        assert stored[cell].metrics == fresh[cell].metrics


def test_no_key_covers_the_scoring() -> None:
    """A change to the scoring re-scores the stored runs instead of running them."""
    for with_controllers in (False, True):
        files = set(cell_cache._benchmark_files(with_controllers=with_controllers))
        for name in cell_cache.SCORING_SOURCES:
            assert cell_cache.BENCHMARK_DIR / name not in files
        assert cell_cache.BENCHMARK_DIR / "metrics.py" in files
        assert cell_cache.BENCHMARK_DIR / "reporter.py" in files


def test_a_stored_run_carries_no_score(tmp_path: Path) -> None:
    """What the cache stores is the run's metrics; no object of the scoring is in it.

    The scoring may stay out of every key only while this holds: a stored
    score would outlive a change to it.
    """
    room = next(iter(runner.ROOM_SETS["gate"]))
    cells = [
        runner._Cell(label, "S07_outdoor_step_cold", room, 0, False, (), 60.0, False)
        for label in (runner.ORACLE, "pid", "default", "pid+indirect_tado")
    ]
    score_fields = {f.name for f in fields(DimensionScores)}
    for cell in cells:
        result = runner._run_cell(cell)
        assert type(result) is ScenarioResult
        assert {f.name for f in fields(result)} == {"controller", "scenario", "metrics"}
        assert type(result.metrics) is MetricValues
        cache = CellCache(tmp_path)
        cache.put(cell, result, reference=False)
        entry = json.loads(cache._path(cell, reference=False).read_text())
        assert set(entry) == {"format", "result"}
        assert set(entry["result"]) == {"controller", "scenario", "metrics"}
        assert set(entry["result"]["metrics"]) == {f.name for f in fields(MetricValues)}
        assert not set(entry["result"]["metrics"]) & score_fields
        stored = cache.get(cell, reference=False, result_type=ScenarioResult)
        assert stored is not None
        assert stored.metrics.radio_write_count == result.metrics.radio_write_count or (
            math.isnan(stored.metrics.radio_write_count)
            and math.isnan(result.metrics.radio_write_count)
        )


def test_no_metric_is_a_score() -> None:
    """The stored metrics name no score field."""
    names = {f.name for f in fields(MetricValues)}
    assert not names & {f.name for f in fields(DimensionScores)}
