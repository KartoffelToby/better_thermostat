"""The run cache: what a key depends on, and that a stored run reads back equal."""

from __future__ import annotations

import dataclasses
from dataclasses import fields
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from tests.benchmark import cell_cache, runner
from tests.benchmark.cell_cache import REPO_ROOT, CellCache
from tests.benchmark.edge_cases import EdgeCase
from tests.benchmark.metrics import MetricValues
from tests.benchmark.reporter import ScenarioResult
from tests.benchmark.scoring import DimensionScores

_ADAPTERS = cell_cache.BENCHMARK_DIR / "adapters"
_CALIBRATION = REPO_ROOT / "custom_components/better_thermostat/utils/calibration"
_ROOM = next(iter(runner.ROOM_SETS["gate"]))

#: The labels whose runs the fast suite traces: one per distinct set of
#: factory modules, and a reference run. The others run with --run-slow.
_TRACED_FAST = frozenset(
    {
        "pid",
        "tpi",
        "mpc",
        "mpc_v2",
        "heating_power",
        "default",
        "bangbang",
        "pid+indirect_tado",
        "ideal_oracle:discomfort",
    }
)


def _key_files(label: str) -> frozenset[Path]:
    reference = runner.oracle_objective(label) is not None
    return cell_cache.code_files(None if reference else label)


def _traced_cells(label: str) -> list[runner._Cell]:
    """Return short cells of ``label`` that reach the run's branches.

    A window, a sensor dropout, random events, a controller restart that
    reads its stored state back, a user override, the realistic sensor
    with the learned sensor, a multi-TRV room, and every edge case at once.
    """
    cells = [
        runner._Cell(label, scenario, _ROOM, 0, False, (), 60.0, False)
        for scenario in (
            "S09_window_open_short",
            "S12_sensor_dropout",
            "S21_stochastic_windows",
            "S24_controller_restart",
            "S36_user_override",
        )
    ]
    cells.append(
        runner._Cell(label, "S07_outdoor_step_cold", _ROOM, 0, True, (), 60.0, True)
    )
    cells.append(
        runner._Cell(
            label,
            "S07_outdoor_step_cold",
            _ROOM,
            0,
            False,
            (),
            60.0,
            False,
            runner.MULTI_TRV_LAYOUTS[0],
        )
    )
    cells.append(
        dataclasses.replace(
            cells[-2],
            edge_case=EdgeCase(
                dead_time_s=120.0, radiator_scale=2.0, quick_opening_valve=True
            ),
        )
    )
    return cells


@pytest.mark.parametrize(
    "label",
    [
        pytest.param(
            label, marks=() if label in _TRACED_FAST else pytest.mark.slow, id=label
        )
        for label in sorted([*runner.ADAPTER_FACTORIES, *runner.ORACLE_RUNS.values()])
    ],
)
def test_a_run_uses_no_file_outside_its_key(label: str) -> None:
    """A run needs no repository file its key leaves out.

    The runs go in a fresh process in which every repository module
    outside the key is a stub that raises on use, so a run that reads any
    of it fails; every file it executes code from or opens is in the key.
    """
    key = _key_files(label)
    request = {
        "key": sorted(map(str, key)),
        "cells": [dataclasses.asdict(cell) for cell in _traced_cells(label)],
    }
    out = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("loaded_by_a_run.py"))],
        input=json.dumps(request),
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    used = json.loads(out.stdout)
    executed = {Path(name) for name in used["executed"]}
    opened = {Path(name) for name in used["opened"]}
    assert executed, "the trace saw no code run"
    assert sorted(executed - key) == []
    assert sorted(opened - key) == []


def test_the_registry_reads_every_factory() -> None:
    """Each registered label is keyed by its factory's modules, not the whole runner."""
    registry = cell_cache._factory_registry()
    assert set(registry.modules) == set(runner.ADAPTER_FACTORIES)
    assert registry.modules["pid"] == {_ADAPTERS / "pid_adapter.py"}
    assert registry.modules["mpc_v2+indirect_tado"] == {
        _ADAPTERS / "mpc_v2_production_adapter.py",
        _ADAPTERS / "indirect_trv.py",
    }
    assert _ADAPTERS / "oracle.py" not in registry.factory_only
    assert _ADAPTERS / "base.py" not in registry.factory_only


def test_a_reference_key_holds_no_controller() -> None:
    reference = cell_cache.code_files(None)
    assert {p for p in reference if p.parent == _ADAPTERS} == {
        _ADAPTERS / "__init__.py",
        _ADAPTERS / "base.py",
        _ADAPTERS / "oracle.py",
    }
    assert not [p for p in reference if p.is_relative_to(_CALIBRATION / "mpc_v2")]
    assert _CALIBRATION / "pid.py" not in reference
    assert cell_cache.BENCHMARK_DIR / "plant.py" in reference
    assert cell_cache.BENCHMARK_DIR / "multi_trv_runner.py" in reference
    assert (
        REPO_ROOT / "custom_components/better_thermostat/core/watchdog.py" in reference
    )
    assert set(cell_cache.data_files()) <= reference


def test_a_controller_key_holds_its_own_code_and_no_other_adapter() -> None:
    mpc_v2 = cell_cache.code_files("mpc_v2")
    assert _ADAPTERS / "mpc_v2_production_adapter.py" in mpc_v2
    assert _CALIBRATION / "mpc_v2" / "compute.py" in mpc_v2
    assert _ADAPTERS / "pid_adapter.py" not in mpc_v2
    assert cell_cache.code_files(None) < mpc_v2
    default = cell_cache.code_files("default")
    assert _ADAPTERS / "passive_modes.py" in default
    assert not [p for p in default if p.is_relative_to(_CALIBRATION / "mpc_v2")]


def test_a_label_the_literal_does_not_name_has_no_key() -> None:
    with pytest.raises(KeyError):
        cell_cache.code_files("an unregistered label")


def _result(controller: str, marker: float) -> ScenarioResult:
    """Return a run of ``controller`` whose every metric is ``marker``."""
    kinds: dict[str, Any] = {"float": marker, "int": int(marker), "bool": True}
    values = {field.name: kinds[str(field.type)] for field in fields(MetricValues)}
    return ScenarioResult(controller, "S07_outdoor_step_cold", MetricValues(**values))


def test_a_replaced_or_added_factory_bypasses_the_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A run whose factory is not the registered one is neither read nor stored."""
    pid = runner._Cell("pid", "S07_outdoor_step_cold", _ROOM, 0, False, (), 60.0, False)
    added = dataclasses.replace(pid, controller="added")
    computed: list[runner._Cell] = []

    def compute(
        missing: list[runner._Cell], _jobs: int
    ) -> dict[runner._Cell, ScenarioResult]:
        computed.extend(missing)
        return {cell: _result(cell.controller, len(computed)) for cell in missing}

    monkeypatch.setattr(runner, "_compute_cells", compute)
    cache = cell_cache.CellCache(tmp_path)
    stored = runner._run_cells([pid], 1, cache)
    assert computed == [pid]
    assert runner._run_cells([pid], 1, cache) == stored
    assert computed == [pid]
    entries = sorted(tmp_path.rglob("*.json"))
    assert len(entries) == 1

    monkeypatch.setitem(runner.ADAPTER_FACTORIES, "pid", runner.TpiAdapter)
    monkeypatch.setitem(runner.ADAPTER_FACTORIES, "added", runner.TpiAdapter)
    for _ in range(2):
        results = runner._run_cells([pid, added], 1, cache)
        assert results[pid] != stored[pid]
    assert computed == [pid, pid, added, pid, added]
    assert sorted(tmp_path.rglob("*.json")) == entries


def _fingerprints_after_editing(
    monkeypatch: pytest.MonkeyPatch, edited: Path, labels: list[str | None]
) -> dict[str | None, tuple[str, str]]:
    """Return each label's fingerprint before and after ``edited`` changes."""
    before = {
        label: cell_cache._digest(cell_cache.code_files(label)) for label in labels
    }
    file_digest = cell_cache._file_digest

    def changed(path: Path) -> bytes:
        return b"edited" if path == edited else file_digest(path)

    monkeypatch.setattr(cell_cache, "_file_digest", changed)
    return {
        label: (before[label], cell_cache._digest(cell_cache.code_files(label)))
        for label in labels
    }


def test_editing_one_controllers_adapter_changes_only_its_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _fingerprints_after_editing(
        monkeypatch,
        _ADAPTERS / "mpc_v2_production_adapter.py",
        [
            None,
            "mpc_v2",
            "mpc_v2+indirect_bosch",
            "mpc_v2+large_room",
            "pid",
            "tpi",
            "default",
        ],
    )
    changed = {label for label, (old, new) in keys.items() if old != new}
    assert changed == {"mpc_v2", "mpc_v2+indirect_bosch", "mpc_v2+large_room"}


def test_editing_shared_code_changes_every_key(monkeypatch: pytest.MonkeyPatch) -> None:
    labels: list[str | None] = [None, *runner.ADAPTER_FACTORIES]
    keys = _fingerprints_after_editing(
        monkeypatch, cell_cache.BENCHMARK_DIR / "plant.py", labels
    )
    assert all(old != new for old, new in keys.values())


def test_editing_the_scoring_changes_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    labels: list[str | None] = [None, "pid", "mpc_v2"]
    keys = _fingerprints_after_editing(
        monkeypatch, cell_cache.BENCHMARK_DIR / "scoring.py", labels
    )
    assert all(old == new for old, new in keys.values())


def test_a_cache_runs_only_the_missing_cells(tmp_path: Path) -> None:
    computed: list[list[str]] = []

    def compute(cells: list[str]) -> dict[str, int]:
        computed.append(list(cells))
        return {cell: len(cell) for cell in cells}

    cache = CellCache(tmp_path)
    first = cache.run(["a", "bb"], compute, str.upper)
    second = cache.run(["a", "bb", "ccc"], compute, str.upper)
    assert first == {"a": 1, "bb": 2}
    assert second == {"a": 1, "bb": 2, "ccc": 3}
    assert computed == [["a", "bb"], ["ccc"]]
    assert (cache.hits, cache.misses) == (2, 3)


def test_each_controller_has_its_own_key() -> None:
    labels = [None, "pid", "mpc_v2", "default", "pid+indirect_tado"]
    assert len({cell_cache.code_fingerprint(label) for label in labels}) == len(labels)


@pytest.mark.parametrize(
    "content", [b"not a pickle", b"\x80\xff."], ids=["garbage", "bad-protocol"]
)
def test_an_unreadable_entry_counts_as_missing(tmp_path: Path, content: bytes) -> None:
    cache = CellCache(tmp_path)
    path = cache._path("cell", code="code")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    assert cache.get("cell", code="code") is None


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
    for label in (None, *runner.ADAPTER_FACTORIES):
        files = cell_cache.code_files(label)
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
        code = runner._cell_code(cell)
        assert code is not None
        cache.put(cell, result, code=code)
        entry = json.loads(cache._path(cell, code=code).read_text())
        assert set(entry) == {"format", "result"}
        assert set(entry["result"]) == {"controller", "scenario", "metrics"}
        assert set(entry["result"]["metrics"]) == {f.name for f in fields(MetricValues)}
        assert not set(entry["result"]["metrics"]) & score_fields
        stored = cache.get(cell, code=code, result_type=ScenarioResult)
        assert stored is not None
        assert stored.metrics.radio_write_count == result.metrics.radio_write_count or (
            math.isnan(stored.metrics.radio_write_count)
            and math.isnan(result.metrics.radio_write_count)
        )


def test_no_metric_is_a_score() -> None:
    """The stored metrics name no score field."""
    names = {f.name for f in fields(MetricValues)}
    assert not names & {f.name for f in fields(DimensionScores)}
