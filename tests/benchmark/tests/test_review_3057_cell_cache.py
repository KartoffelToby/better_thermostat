"""The run cache: what its key names, what counts as a stored run, and a directory it cannot use."""

from __future__ import annotations

from dataclasses import fields
import importlib.metadata
import json
import logging
import math
from pathlib import Path
import sysconfig
from typing import Any

import pytest

from tests.benchmark import cell_cache, runner
from tests.benchmark.cell_cache import CellCache
from tests.benchmark.metrics import MetricValues
from tests.benchmark.reporter import ScenarioResult

_KINDS: dict[str, Any] = {"float": 0.5, "int": 3, "bool": True}


def _result(**metrics: float) -> ScenarioResult:
    """Return a run whose metrics hold a value of each field's type, and ``metrics``."""
    values: dict[str, Any] = {
        field.name: _KINDS[str(field.type)] for field in fields(MetricValues)
    }
    values.update(metrics)
    return ScenarioResult("pid", "S01_setpoint_step_small", MetricValues(**values))


_CELL = runner._Cell("pid", "S01_setpoint_step_small", None, 0, False, (), 30.0, False)


def _installed(monkeypatch: pytest.MonkeyPatch, version: str, platform: str) -> str:
    """Return the key of no files in an environment with that solver build."""
    monkeypatch.setattr(importlib.metadata, "version", lambda name: f"{name}-{version}")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: platform)
    return cell_cache._digest([])


def test_a_key_names_the_installed_solver_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Environments share a stored run only where they solve with the same solver build."""
    here = _installed(monkeypatch, "0.11.2", "linux-x86_64")
    assert _installed(monkeypatch, "0.12.0", "linux-x86_64") != here
    assert _installed(monkeypatch, "0.11.2", "macosx-14.0-arm64") != here
    assert _installed(monkeypatch, "0.11.2", "linux-x86_64") == here


def test_a_stored_run_is_data_under_a_format_version(tmp_path: Path) -> None:
    """An entry holds values a reader checks, not an object a reader has to trust."""
    cache = CellCache(tmp_path)
    cache.put(_CELL, _result(), reference=False)
    entry = json.loads(cache._path(_CELL, reference=False).read_text())
    assert entry["format"] == cell_cache.FORMAT_VERSION
    assert entry["result"]["metrics"]["valve_cycle_count"] == 3


def test_a_run_that_never_settled_reads_back_equal(tmp_path: Path) -> None:
    """A settling time of infinity is a result like any other."""
    cache = CellCache(tmp_path)
    result = _result(settling_time_min=math.inf)
    cache.put(_CELL, result, reference=False)
    assert cache.get(_CELL, reference=False, result_type=ScenarioResult) == result


@pytest.mark.parametrize(
    "entry",
    [
        {"format": cell_cache.FORMAT_VERSION, "result": 7},
        {"format": cell_cache.FORMAT_VERSION, "result": {"controller": "pid"}},
        7,
    ],
    ids=["an-integer", "a-field-short", "no-format"],
)
def test_an_entry_that_is_no_run_is_simulated_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, entry: object
) -> None:
    """Only an entry that holds every field of a run is read as one."""
    cache = CellCache(tmp_path)
    result = _result()
    path = cache._path(_CELL, reference=False)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(entry))
    monkeypatch.setattr(runner, "_run_cell", lambda cell: result)

    assert runner._run_cells([_CELL], 1, cache) == {_CELL: result}
    assert (cache.hits, cache.misses) == (0, 1)


def test_an_entry_of_another_format_version_is_no_run(tmp_path: Path) -> None:
    """A change of the entry layout retires the entries written before it."""
    cache = CellCache(tmp_path)
    cache.put(_CELL, _result(), reference=False)
    path = cache._path(_CELL, reference=False)
    entry = json.loads(path.read_text())
    entry["format"] += 1
    path.write_text(json.dumps(entry))
    assert cache.get(_CELL, reference=False, result_type=ScenarioResult) is None


def test_a_field_of_the_wrong_type_is_no_run(tmp_path: Path) -> None:
    """A stored value is read into a field only where it has the field's type."""
    cache = CellCache(tmp_path)
    cache.put(_CELL, _result(), reference=False)
    path = cache._path(_CELL, reference=False)
    entry = json.loads(path.read_text())
    entry["result"]["metrics"]["settling_scored"] = "yes"
    path.write_text(json.dumps(entry))
    assert cache.get(_CELL, reference=False, result_type=ScenarioResult) is None


def test_a_failed_store_leaves_no_temporary_file(tmp_path: Path) -> None:
    """A write that fails leaves the shard as it found it."""
    cache = CellCache(tmp_path)
    path = cache._path(_CELL, reference=False)
    path.mkdir(parents=True)
    cache.put(_CELL, _result(), reference=False)
    assert list(path.parent.iterdir()) == [path]


def test_an_entry_that_cannot_be_opened_counts_as_missing(tmp_path: Path) -> None:
    """A lookup the file system refuses is a miss, and the run is simulated."""
    cache = CellCache(tmp_path)
    cache._path(_CELL, reference=False).mkdir(parents=True)
    assert cache.get(_CELL, reference=False) is None


def test_a_cache_that_cannot_store_returns_the_runs_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The cache is optional: a directory it cannot write costs the reuse, not the result."""
    not_a_directory = tmp_path / "cache"
    not_a_directory.write_text("")
    cache = CellCache(not_a_directory)

    with caplog.at_level(logging.WARNING, logger=cell_cache.__name__):
        results = cache.run(
            ["a", "bb"], lambda cells: {cell: len(cell) for cell in cells}, bool
        )

    assert results == {"a": 1, "bb": 2}
    assert cache.unstored == 2
    assert "2 of 2 runs not stored" in caplog.text
    assert str(not_a_directory) in caplog.text
