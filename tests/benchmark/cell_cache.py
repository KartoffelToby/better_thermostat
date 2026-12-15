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

An entry is JSON data under :data:`FORMAT_VERSION`. The cache is optional: an
entry it cannot read is a run to simulate, and a directory it cannot write
costs the reuse, not the result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import dataclasses
from functools import cache
import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import sys
import sysconfig
import tempfile
from typing import Any, get_type_hints

_LOGGER = logging.getLogger(__name__)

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

SOLVER = "daqp"
"""The package that solves the oracle's plans and MPC v2's; its build shapes their results."""

FORMAT_VERSION = 2
"""The layout of an entry; an entry of another version is simulated again."""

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


def _solver_build() -> str:
    """Return the installed solver's version and the platform it was built for."""
    try:
        version = importlib.metadata.version(SOLVER)
    except importlib.metadata.PackageNotFoundError:
        version = "absent"
    return f"{SOLVER} {version} {sysconfig.get_platform()}"


def _digest(files: Iterable[Path]) -> str:
    sha = hashlib.sha256()
    sha.update(sys.version.encode())
    sha.update(_solver_build().encode())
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


def _encoded(result: object) -> Any:
    """Return ``result`` as JSON data: a dataclass by its fields, anything else as it is."""
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        return dataclasses.asdict(result)
    return result


@cache
def _field_types(result_type: type) -> dict[str, Any]:
    """Return the type of each field of ``result_type``, by its name."""
    return get_type_hints(result_type)


def _decoded(data: Any, result_type: type | None) -> Any:
    """Return ``data`` as a ``result_type``, or as it is where no type is given.

    Raises
    ------
    ValueError
        If ``data`` does not hold exactly the fields of ``result_type``, or
        a value is not of its field's type.
    """
    if result_type is None:
        return data
    types = _field_types(result_type)
    if not isinstance(data, dict) or set(data) != set(types):
        raise ValueError(f"not the fields of {result_type.__name__}")
    values = {}
    for name, expected in types.items():
        value = data[name]
        if dataclasses.is_dataclass(expected):
            value = _decoded(value, expected)
        elif expected is float:
            # A float field can hold a whole number, which JSON writes as one.
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError(f"{name} is no number")
        elif expected not in (str, int, bool) or type(value) is not expected:
            raise ValueError(f"{name} is no {expected}")
        values[name] = value
    return result_type(**values)


def _write_atomically(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a temporary file beside it.

    A reader sees the old entry or the new one, and a write that fails
    leaves no temporary file behind.
    """
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", dir=path.parent, delete=False, encoding="utf-8"
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class CellCache:
    """Results stored as one JSON file per run under ``directory``.

    Entries are written atomically, so parallel processes can share a
    directory. An entry that cannot be read, is of another
    :data:`FORMAT_VERSION` or does not hold the result asked for counts as
    missing. A result that cannot be written is counted in ``unstored``.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.hits = 0
        self.misses = 0
        self.unstored = 0
        self.store_error: OSError | None = None

    def _path(self, cell: object, *, reference: bool) -> Path:
        key = hashlib.sha256(
            f"{code_fingerprint(reference=reference)}\0{cell!r}".encode()
        ).hexdigest()
        return self.directory / key[:2] / f"{key}.json"

    def get(
        self, cell: object, *, reference: bool, result_type: type | None = None
    ) -> Any | None:
        """Return the stored result of ``cell``, or ``None``.

        ``result_type`` is the dataclass the result is read into and checked
        against; without one the entry's data is returned as stored.
        """
        path = self._path(cell, reference=reference)
        try:
            entry = json.loads(path.read_bytes())
            if not isinstance(entry, dict) or entry.get("format") != FORMAT_VERSION:
                return None
            return _decoded(entry["result"], result_type)
        except OSError, ValueError, KeyError:
            return None

    def put(self, cell: object, result: object, *, reference: bool) -> None:
        """Store ``result``, a dataclass or JSON data, as the result of ``cell``."""
        path = self._path(cell, reference=reference)
        entry = json.dumps({"format": FORMAT_VERSION, "result": _encoded(result)})
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomically(path, entry)
        except OSError as error:
            self.unstored += 1
            self.store_error = error

    def run(
        self,
        cells: list[Any],
        compute: Callable[[list[Any]], dict[Any, Any]],
        is_reference: Callable[[Any], bool],
        result_type: type | None = None,
    ) -> dict[Any, Any]:
        """Return a result per cell, computing only the cells not stored yet.

        ``result_type`` is the dataclass a stored result has to be
        (:meth:`get`). Results the directory does not take are returned
        like the others, and a warning names how many and why.
        """
        results: dict[Any, Any] = {}
        missing = []
        for cell in cells:
            stored = self.get(
                cell, reference=is_reference(cell), result_type=result_type
            )
            if stored is None:
                missing.append(cell)
            else:
                results[cell] = stored
        self.hits += len(results)
        self.misses += len(missing)
        if missing:
            computed = compute(missing)
            unstored = self.unstored
            for cell, result in computed.items():
                self.put(cell, result, reference=is_reference(cell))
            if self.unstored > unstored:
                _LOGGER.warning(
                    "cache %s: %d of %d runs not stored: %s",
                    self.directory,
                    self.unstored - unstored,
                    len(computed),
                    self.store_error,
                )
            results.update(computed)
        return results


def cache_from_env() -> CellCache | None:
    """Return the cache the environment names, or ``None``."""
    directory = os.environ.get(CACHE_DIR_ENV)
    return CellCache(Path(directory)) if directory else None
