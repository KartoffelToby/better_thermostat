"""Disk cache for benchmark runs, keyed by the run and the code it depends on.

A run is a pure function of its cell (controller, scenario, room, seed and
settings) and of the code and data that simulate it. The cache stores each
run's result under a hash of both, so a result is reused only while every
file it can depend on is byte for byte the same.

Reference runs and candidate runs depend on different code. A reference run
reads the plant, the scenarios, the rooms, the metrics and the oracle, but no
controller. Its key therefore leaves out the controller code
(:data:`CONTROLLER_SOURCES`): tuning a controller keeps every reference run
cached, and only the candidates run again. A candidate's key covers the whole
benchmark and the whole integration.

No key covers the scoring (:data:`SCORING_SOURCES`): a stored run holds the
run's metrics (``reporter.ScenarioResult``), never a score, and every score
is computed afresh from them, so a change to the scoring re-scores the stored
runs without simulating them again.

``tests/benchmark/tests/test_cell_cache.py`` holds the reference path to that
claim: importing the modules a reference run uses loads no controller file;
and that a stored run carries no score.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import cache
import hashlib
import os
from pathlib import Path
import pickle
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_DIR = REPO_ROOT / "tests" / "benchmark"
INTEGRATION_DIR = REPO_ROOT / "custom_components" / "better_thermostat"

DEFAULT_CACHE_DIR = REPO_ROOT / ".benchmark-cache"
CACHE_DIR_ENV = "BT_BENCHMARK_CACHE"
"""Environment variable naming a cache directory for runs outside the CLI."""

CONTROLLER_SOURCES: tuple[str, ...] = (
    "custom_components/better_thermostat/calibration.py",
    "custom_components/better_thermostat/utils/calibration/mpc.py",
    "custom_components/better_thermostat/utils/calibration/pid.py",
    "custom_components/better_thermostat/utils/calibration/tpi.py",
    "custom_components/better_thermostat/utils/calibration/strategies.py",
    "custom_components/better_thermostat/utils/calibration/mpc_v2",
    "custom_components/better_thermostat/utils/calibration/mpc_v2_internals",
)
"""Controller code, relative to the repository root; a reference run reads none of it."""

REFERENCE_ADAPTERS: tuple[str, ...] = ("__init__.py", "base.py", "oracle.py")
"""The benchmark adapters a reference run uses; every other adapter is a controller's."""

SCORING_SOURCES: tuple[str, ...] = ("scoring.py",)
"""Benchmark files that turn stored metrics into scores; no run depends on them."""

_SOURCE_SUFFIXES = (".py", ".csv", ".json", ".gz", ".toml")
_SKIPPED_DIRS = ("__pycache__", "tests", "plant_fit")


def _benchmark_files(*, with_controllers: bool) -> list[Path]:
    """Return the benchmark's own source and data files, sorted."""
    files = []
    for path in BENCHMARK_DIR.rglob("*"):
        if not path.is_file() or path.suffix not in _SOURCE_SUFFIXES:
            continue
        parts = path.relative_to(BENCHMARK_DIR).parts
        if any(part in _SKIPPED_DIRS for part in parts[:-1]):
            continue
        if len(parts) == 1 and parts[0] in SCORING_SOURCES:
            continue
        if (
            not with_controllers
            and parts[0] == "adapters"
            and parts[-1] not in REFERENCE_ADAPTERS
        ):
            continue
        files.append(path)
    return sorted(files)


def _is_controller_source(path: Path) -> bool:
    relative = path.relative_to(REPO_ROOT).as_posix()
    return any(
        relative == entry or relative.startswith(entry + "/")
        for entry in CONTROLLER_SOURCES
    )


def _integration_files(*, with_controllers: bool) -> list[Path]:
    """Return the integration's Python files, sorted."""
    return sorted(
        path
        for path in INTEGRATION_DIR.rglob("*.py")
        if "__pycache__" not in path.parts
        and (with_controllers or not _is_controller_source(path))
    )


def _digest(files: Iterable[Path]) -> str:
    sha = hashlib.sha256()
    sha.update(sys.version.encode())
    lock = REPO_ROOT / "uv.lock"
    if lock.is_file():
        sha.update(lock.read_bytes())
    for path in files:
        sha.update(path.relative_to(REPO_ROOT).as_posix().encode())
        sha.update(b"\0")
        sha.update(path.read_bytes())
        sha.update(b"\0")
    return sha.hexdigest()


@cache
def code_fingerprint(*, reference: bool) -> str:
    """Return the hash of every file a reference or a candidate run depends on."""
    with_controllers = not reference
    return _digest(
        [
            *_benchmark_files(with_controllers=with_controllers),
            *_integration_files(with_controllers=with_controllers),
        ]
    )


class CellCache:
    """Results stored as one pickle per run under ``directory``.

    Entries are written atomically, so parallel processes can share a
    directory. An entry that cannot be read counts as missing.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.hits = 0
        self.misses = 0

    def _path(self, cell: object, *, reference: bool) -> Path:
        key = hashlib.sha256(
            f"{code_fingerprint(reference=reference)}\0{cell!r}".encode()
        ).hexdigest()
        return self.directory / key[:2] / f"{key}.pickle"

    def get(self, cell: object, *, reference: bool) -> Any | None:
        """Return the stored result of ``cell``, or ``None``."""
        path = self._path(cell, reference=reference)
        try:
            with path.open("rb") as handle:
                return pickle.load(handle)
        except (
            FileNotFoundError,
            EOFError,
            pickle.UnpicklingError,
            AttributeError,
            ValueError,
        ):
            return None

    def put(self, cell: object, result: object, *, reference: bool) -> None:
        """Store ``result`` as the result of ``cell``."""
        path = self._path(cell, reference=reference)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            pickle.dump(result, handle, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(handle.name, path)

    def run(
        self,
        cells: list[Any],
        compute: Callable[[list[Any]], dict[Any, Any]],
        is_reference: Callable[[Any], bool],
    ) -> dict[Any, Any]:
        """Return a result per cell, computing only the cells not stored yet."""
        results: dict[Any, Any] = {}
        missing = []
        for cell in cells:
            stored = self.get(cell, reference=is_reference(cell))
            if stored is None:
                missing.append(cell)
            else:
                results[cell] = stored
        self.hits += len(results)
        self.misses += len(missing)
        if missing:
            computed = compute(missing)
            for cell, result in computed.items():
                self.put(cell, result, reference=is_reference(cell))
            results.update(computed)
        return results


def cache_from_env() -> CellCache | None:
    """Return the cache the environment names, or ``None``."""
    directory = os.environ.get(CACHE_DIR_ENV)
    return CellCache(Path(directory)) if directory else None
