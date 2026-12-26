"""Run benchmark cells with only the repository modules their key covers.

Usage: ``python tests/benchmark/tests/loaded_by_a_run.py < REQUEST``, where
``REQUEST`` is a JSON object: ``key``, the repository files the cells' key
covers, and ``cells``, a list of ``runner._Cell`` field dicts.

Every repository module outside ``key`` is replaced by a stub before
anything imports it: a name read off a stub is an object that raises on
any use, so a run that needs a module its key does not cover fails. The
runner still imports every adapter, as stubs where its factories alone
name them. Prints a JSON object: ``executed``, the repository files any
code ran from once the runner was imported, and ``opened``, every
repository file the process opened.
"""

from __future__ import annotations

from collections.abc import Sequence
import importlib.abc
import importlib.machinery
import json
import os
from pathlib import Path
import sys
from types import CodeType, ModuleType
from typing import Any, NoReturn, override

REPO_ROOT = Path(__file__).resolve().parents[3]
_VENV = REPO_ROOT / ".venv"
_PROBE = Path(__file__).resolve()
_PACKAGE_ROOTS = ("custom_components", "tests")


def _in_repository(name: str) -> Path | None:
    path = Path(name).resolve()
    if not path.is_relative_to(REPO_ROOT) or path.is_relative_to(_VENV):
        return None
    if "__pycache__" in path.parts or path == _PROBE or not path.is_file():
        return None
    return path


def _module_file(name: str) -> Path | None:
    """Return the repository file of the module ``name``, or ``None``."""
    parts = name.split(".")
    if parts[0] not in _PACKAGE_ROOTS:
        return None
    base = REPO_ROOT.joinpath(*parts)
    for candidate in (base / "__init__.py", base.with_suffix(".py")):
        if candidate.is_file():
            return candidate
    return None


class _Poison:
    """A name read off a stubbed module; any use of it raises."""

    def __init__(self, name: str) -> None:
        object.__setattr__(self, "_name", name)

    def _refuse(self, *_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError(
            f"the run used {object.__getattribute__(self, '_name')}, "
            "which is outside its key"
        )

    __call__ = __getattr__ = __bool__ = __iter__ = __mro_entries__ = _refuse
    __eq__ = __hash__ = __int__ = __float__ = __index__ = _refuse


class _StubModule(ModuleType):
    @override
    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return _Poison(f"{self.__name__}.{name}")


class _StubLoader(importlib.abc.Loader):
    @override
    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType:
        module = _StubModule(spec.name)
        module.__path__ = []
        return module

    @override
    def exec_module(self, module: ModuleType) -> None:
        return None


class _OutsideTheKey(importlib.abc.MetaPathFinder):
    """Find a stub for every repository module whose file is not in the key."""

    def __init__(self, key: set[Path]) -> None:
        self._key = key

    @override
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        file = _module_file(fullname)
        if file is None or file in self._key:
            return None
        return importlib.machinery.ModuleSpec(fullname, _StubLoader())


def main() -> None:
    """Run the requested cells and print what they executed and opened."""
    request = json.load(sys.stdin)
    opened: set[Path] = set()

    def audit(event: str, args: tuple[Any, ...]) -> None:
        if event == "open" and isinstance(args[0], str | bytes | Path):
            path = _in_repository(os.fsdecode(args[0]))
            if path is not None:
                opened.add(path)

    sys.addaudithook(audit)
    sys.meta_path.insert(0, _OutsideTheKey({Path(name) for name in request["key"]}))
    sys.path.insert(0, str(REPO_ROOT))
    from tests.benchmark import runner
    from tests.benchmark.edge_cases import EdgeCase

    executed: set[Path] = set()
    monitoring = sys.monitoring
    tool = monitoring.PROFILER_ID

    def started(code: CodeType, _instruction: int) -> object:
        path = _in_repository(code.co_filename)
        if path is not None:
            executed.add(path)
        return monitoring.DISABLE

    monitoring.use_tool_id(tool, "loaded_by_a_run")
    monitoring.register_callback(tool, monitoring.events.PY_START, started)
    monitoring.set_events(tool, monitoring.events.PY_START)
    for fields in request["cells"]:
        fields["sensor_overrides"] = tuple(map(tuple, fields["sensor_overrides"]))
        fields["edge_case"] = EdgeCase(**fields["edge_case"])
        runner._run_cell(runner._Cell(**fields))
    monitoring.set_events(tool, 0)
    monitoring.free_tool_id(tool)
    print(
        json.dumps(
            {"executed": sorted(map(str, executed)), "opened": sorted(map(str, opened))}
        )
    )


if __name__ == "__main__":
    main()
