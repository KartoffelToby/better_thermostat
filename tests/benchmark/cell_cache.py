"""Disk cache for benchmark runs, keyed by the run and the code it depends on.

A run is a pure function of its cell (controller, scenario, room, seed and
settings) and of the code and data that simulate it. The cache stores each
run's result under a hash of both, so a result is reused only while every
file it can depend on is byte for byte the same.

Each controller's runs depend on different code, and the key of a run
covers the code its controller's runs can load (:func:`code_fingerprint`).
That set is the import closure of the runner and of the modules the
controller's factory in ``runner.ADAPTER_FACTORIES`` names, read from the
source: every import statement in a reached module counts, at module level
or inside a function, and importing a module also runs each package above
it. The runner imports every adapter, but uses an adapter module that only
the factories name in no other place; the closure therefore leaves the
runner's edges to those modules out and adds back the ones the run's own
factory names. A reference run names no factory, so its key leaves every
controller out; changing one controller simulates again only the runs of
the controllers whose closure holds the changed file. Every key also covers
the benchmark's data files, the lock file, the Python version and the
solver build.

The closure is a superset of what a run executes as long as no run
imports a repository module by a computed name, and no module's import
changes state another controller's run reads. ``tests/benchmark/tests/
test_cell_cache.py`` holds the key to both: it runs a cell of each
controller in a fresh process and checks that every repository file the
run executed code from or opened is in its controller's key.

No key covers the scoring (:data:`SCORING_SOURCES`): a stored run holds the
run's metrics (``reporter.ScenarioResult``), never a score, and every score
is computed afresh from them, so a change to the scoring re-scores the stored
runs without simulating them again.

An entry is JSON data under :data:`FORMAT_VERSION`. The cache is optional: an
entry it cannot read is a run to simulate, and a directory it cannot write
costs the reuse, not the result.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator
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
from typing import Any, get_args, get_type_hints

_LOGGER = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_DIR = REPO_ROOT / "tests" / "benchmark"
RUNNER = BENCHMARK_DIR / "runner.py"
"""The module every run starts from; its factories build the controllers."""

FACTORY_REGISTRY = "ADAPTER_FACTORIES"
"""The runner's dict literal from controller label to adapter factory."""

DEFAULT_CACHE_DIR = REPO_ROOT / ".benchmark-cache"
CACHE_DIR_ENV = "BT_BENCHMARK_CACHE"
"""Environment variable naming a cache directory for runs outside the CLI."""

PACKAGE_ROOTS: tuple[str, ...] = ("custom_components", "tests")
"""Top-level packages of the repository; an import of any other is installed code."""

INTEGRATION_DATA: tuple[str, ...] = (
    "custom_components/better_thermostat/manifest.json",
)
"""Data files of the integration a run reads, relative to the repository root.

``utils/const.py`` reads the manifest on import. The run test of the key
fails on a file a run opens that no key covers.
"""

SCORING_SOURCES: tuple[str, ...] = ("scoring.py",)
"""Benchmark files that turn stored metrics into scores; no run depends on them."""

SOLVER = "daqp"
"""The package that solves the oracle's plans and MPC v2's; its build shapes their results."""

FORMAT_VERSION = 2
"""The layout of an entry; an entry of another version is simulated again."""

_DATA_SUFFIXES = (".csv", ".json", ".gz", ".toml")
_SKIPPED_DIRS = ("__pycache__", "tests", "plant_fit")


def data_files() -> list[Path]:
    """Return the data files every key covers: the benchmark's and :data:`INTEGRATION_DATA`."""
    files = [REPO_ROOT / name for name in INTEGRATION_DATA]
    for path in BENCHMARK_DIR.rglob("*"):
        if not path.is_file() or path.suffix not in _DATA_SUFFIXES:
            continue
        parts = path.relative_to(BENCHMARK_DIR).parts
        if any(part in _SKIPPED_DIRS for part in parts[:-1]):
            continue
        files.append(path)
    return sorted(files)


def _module_name(path: Path) -> str:
    """Return the dotted name of the repository module at ``path``."""
    parts = path.relative_to(REPO_ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _module_files(name: str) -> list[Path]:
    """Return the repository files importing ``name`` runs, outermost package first.

    Empty for a module outside :data:`PACKAGE_ROOTS`; a name that is no
    module, such as a class imported from a package, adds no file.
    """
    parts = name.split(".")
    if parts[0] not in PACKAGE_ROOTS:
        return []
    files = []
    for depth in range(1, len(parts) + 1):
        base = REPO_ROOT.joinpath(*parts[:depth])
        if (base / "__init__.py").is_file():
            files.append(base / "__init__.py")
        elif base.with_suffix(".py").is_file():
            files.append(base.with_suffix(".py"))
            break
        elif not base.is_dir():
            break
    return files


def _import_base(path: Path, node: ast.ImportFrom) -> str:
    """Return the absolute name of the module an ``ImportFrom`` in ``path`` reads."""
    if node.level == 0:
        return node.module or ""
    package = _module_name(path)
    if path.name != "__init__.py":
        package = package.rpartition(".")[0]
    for _ in range(node.level - 1):
        package = package.rpartition(".")[0]
    return f"{package}.{node.module}" if node.module else package


@cache
def _parsed(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _import_nodes(
    nodes: Iterable[ast.AST], *, module_level: bool
) -> Iterator[ast.Import | ast.ImportFrom]:
    """Yield the import statements in and under ``nodes`` that can run.

    A block under ``if TYPE_CHECKING:`` never runs. With ``module_level``,
    only the statements that run when the module is imported: none inside
    a function or a lambda.
    """
    for node in nodes:
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node
        elif isinstance(node, ast.If) and _is_type_checking(node):
            yield from _import_nodes(node.orelse, module_level=module_level)
        elif not (
            module_level
            and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
        ):
            yield from _import_nodes(
                ast.iter_child_nodes(node), module_level=module_level
            )


def _module_files_of(path: Path, node: ast.Import | ast.ImportFrom) -> set[Path]:
    """Return every repository file the import statement ``node`` in ``path`` names."""
    if isinstance(node, ast.Import):
        names = [alias.name for alias in node.names]
    else:
        base = _import_base(path, node)
        names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
    return {file for name in names for file in _module_files(name)}


@dataclasses.dataclass(frozen=True)
class _Imports:
    """The repository files a module's import statements run.

    ``modules`` are imported as modules: their code can be called.
    ``packages`` are only the packages above an imported submodule: their
    module body runs, but the importer binds none of their names.
    """

    modules: frozenset[Path]
    packages: frozenset[Path]


@cache
def _imports(path: Path, *, module_level: bool) -> _Imports:
    """Return what the import statements in ``path`` run (:func:`_import_nodes`).

    ``import a.b.c`` binds ``a`` and so imports each package on the way as
    a module. ``from package import name`` imports ``package`` only as the
    package above ``name`` where every name is a submodule, and as a
    module otherwise.
    """
    modules: set[Path] = set()
    packages: set[Path] = set()
    for node in _import_nodes([_parsed(path)], module_level=module_level):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.update(_module_files(alias.name))
            continue
        base = _import_base(path, node)
        base_files = _module_files(base)
        submodules = [
            _module_files(f"{base}.{alias.name}")
            for alias in node.names
            if alias.name != "*"
        ]
        reaches_submodules = [
            files for files in submodules if len(files) > len(base_files)
        ]
        for files in reaches_submodules:
            modules.add(files[-1])
        if base_files and len(reaches_submodules) == len(node.names):
            packages.update(base_files)
        else:
            packages.update(base_files[:-1])
            modules.update(base_files[-1:])
    return _Imports(frozenset(modules), frozenset(packages - modules))


@cache
def _closure(
    roots: frozenset[Path], pruned: frozenset[tuple[Path, Path]]
) -> frozenset[Path]:
    """Return ``roots`` and every repository file their imports run.

    A module's every import statement counts; a package reached only as
    the package above a submodule counts its module-level imports alone,
    as its functions are not called from there. An edge in ``pruned``, a
    pair of importing and imported file, is not followed.
    """
    as_module: set[Path] = set(roots)
    as_package: set[Path] = set()
    pending: list[tuple[Path, bool]] = [(root, False) for root in roots]
    while pending:
        source, module_level = pending.pop()
        imports = _imports(source, module_level=module_level)
        for target in imports.modules:
            if target not in as_module and (source, target) not in pruned:
                as_module.add(target)
                pending.append((target, False))
        for target in imports.packages:
            if (
                target not in as_module
                and target not in as_package
                and (source, target) not in pruned
            ):
                as_package.add(target)
                pending.append((target, True))
    return frozenset(as_module | as_package)


@dataclasses.dataclass(frozen=True)
class _FactoryRegistry:
    """What the runner's factory dict literal names.

    ``modules`` holds, per controller label, the files of the modules its
    factory names; ``factory_only`` the modules the runner imports names
    from that it uses nowhere outside the factories.
    """

    modules: dict[str, frozenset[Path]]
    factory_only: frozenset[Path]


def _registry_dict(tree: ast.Module) -> ast.Dict | None:
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if (
            isinstance(target, ast.Name)
            and target.id == FACTORY_REGISTRY
            and isinstance(node, ast.Assign | ast.AnnAssign)
            and isinstance(node.value, ast.Dict)
        ):
            return node.value
    return None


def _names_in(node: ast.AST) -> set[str]:
    return {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name)}


def _runner_names_read_elsewhere() -> set[str]:
    """Return the names other modules the runner reaches may read off the runner.

    A name imported from the runner and any attribute name read anywhere
    count, as an attribute read cannot be traced to the runner from the
    source; a star import from the runner counts every name.
    """
    runner_name = _module_name(RUNNER)
    names: set[str] = set()
    for path in _closure(frozenset({RUNNER}), frozenset()) - {RUNNER}:
        for node in ast.walk(_parsed(path)):
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif (
                isinstance(node, ast.ImportFrom)
                and _import_base(path, node) == runner_name
            ):
                names.update(alias.name for alias in node.names)
    if "*" in names:
        names.update(_names_in(_parsed(RUNNER)))
        names.update(
            alias.asname or alias.name
            for node in ast.walk(_parsed(RUNNER))
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        )
    return names


@cache
def _factory_registry() -> _FactoryRegistry:
    """Read the runner's factories and the modules only they use from its source."""
    tree = _parsed(RUNNER)
    registry = _registry_dict(tree)
    if registry is None:
        return _FactoryRegistry({}, frozenset())
    source_of: dict[str, Path] = {}
    top_level = [node for node in tree.body if isinstance(node, ast.ImportFrom)]
    for node in top_level:
        base = _import_base(RUNNER, node)
        for alias in node.names:
            files = _module_files(f"{base}.{alias.name}") or _module_files(base)
            if files:
                source_of[alias.asname or alias.name] = files[-1]
    used_elsewhere: set[str] = set()
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        for child in ast.iter_child_nodes(node):
            if child is registry or isinstance(child, ast.Import | ast.ImportFrom):
                continue
            if isinstance(child, ast.Name):
                used_elsewhere.add(child.id)
            pending.append(child)
    used_elsewhere |= _runner_names_read_elsewhere()
    files_used_elsewhere = {
        source_of[name] for name in used_elsewhere if name in source_of
    }
    modules = {
        key.value: frozenset(
            source_of[name] for name in _names_in(value) if name in source_of
        )
        for key, value in zip(registry.keys, registry.values, strict=True)
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }
    # A module the runner imports in any other statement may be used there.
    imported_otherwise = {
        file
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        and not any(node is statement for statement in top_level)
        for file in _module_files_of(RUNNER, node)
    }
    return _FactoryRegistry(
        modules,
        frozenset(set(source_of.values()) - files_used_elsewhere - imported_otherwise),
    )


def code_files(controller: str | None) -> frozenset[Path]:
    """Return the repository files a run of ``controller`` can depend on.

    ``None`` is a reference run, which builds no controller from the
    factories. A label the factory dict literal does not name has no key
    (:class:`KeyError`): its factory's code is unknown.
    """
    registry = _factory_registry()
    if controller is not None and controller not in registry.modules:
        raise KeyError(f"{controller!r} is not in the runner's {FACTORY_REGISTRY}")
    files = _closure(
        frozenset({RUNNER}),
        frozenset((RUNNER, module) for module in registry.factory_only),
    )
    if controller is not None:
        files |= _closure(registry.modules[controller], frozenset())
    scoring = {BENCHMARK_DIR / name for name in SCORING_SOURCES}
    return frozenset(files - scoring) | frozenset(data_files())


def _solver_build() -> str:
    """Return the installed solver's version and the platform it was built for."""
    try:
        version = importlib.metadata.version(SOLVER)
    except importlib.metadata.PackageNotFoundError:
        version = "absent"
    return f"{SOLVER} {version} {sysconfig.get_platform()}"


@cache
def _file_digest(path: Path) -> bytes:
    return hashlib.sha256(path.read_bytes()).digest()


def _digest(files: Iterable[Path]) -> str:
    sha = hashlib.sha256()
    sha.update(sys.version.encode())
    sha.update(_solver_build().encode())
    lock = REPO_ROOT / "uv.lock"
    if lock.is_file():
        sha.update(lock.read_bytes())
    for path in sorted(files):
        sha.update(path.relative_to(REPO_ROOT).as_posix().encode())
        sha.update(b"\0")
        sha.update(_file_digest(path))
    return sha.hexdigest()


@cache
def code_fingerprint(controller: str | None) -> str:
    """Return the hash of every file a run of ``controller`` can depend on (:func:`code_files`)."""
    return _digest(code_files(controller))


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
        if value is None and type(None) in get_args(expected):
            values[name] = None
            continue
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

    def _path(self, cell: object, *, code: str) -> Path:
        key = hashlib.sha256(f"{code}\0{cell!r}".encode()).hexdigest()
        return self.directory / key[:2] / f"{key}.json"

    def get(
        self, cell: object, *, code: str, result_type: type | None = None
    ) -> Any | None:
        """Return the result of ``cell`` stored under ``code``, or ``None``.

        ``code`` is the fingerprint of the code the run depends on
        (:func:`code_fingerprint`). ``result_type`` is the dataclass the
        result is read into and checked against; without one the entry's
        data is returned as stored.
        """
        path = self._path(cell, code=code)
        try:
            entry = json.loads(path.read_bytes())
            if not isinstance(entry, dict) or entry.get("format") != FORMAT_VERSION:
                return None
            return _decoded(entry["result"], result_type)
        except OSError, ValueError, KeyError:
            return None

    def put(self, cell: object, result: object, *, code: str) -> None:
        """Store ``result``, a dataclass or JSON data, as the result of ``cell`` under ``code``."""
        path = self._path(cell, code=code)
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
        code_of: Callable[[Any], str | None],
        result_type: type | None = None,
    ) -> dict[Any, Any]:
        """Return a result per cell, computing only the cells not stored yet.

        ``code_of`` returns the fingerprint of the code a cell's run
        depends on (:func:`code_fingerprint`), or ``None`` where that code
        is unknown: such a cell is simulated and not stored. ``result_type``
        is the dataclass a stored result has to be (:meth:`get`). Results
        the directory does not take are returned
        like the others, and a warning names how many and why.
        """
        results: dict[Any, Any] = {}
        missing = []
        for cell in cells:
            code = code_of(cell)
            stored = (
                None
                if code is None
                else self.get(cell, code=code, result_type=result_type)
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
                code = code_of(cell)
                if code is not None:
                    self.put(cell, result, code=code)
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
