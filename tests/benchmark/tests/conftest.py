"""Fixtures shared by the benchmark tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.benchmark import cell_cache, runner


@pytest.fixture(autouse=True, scope="session")
def _no_environment_run_cache() -> Iterator[None]:
    """Ignore a cache the environment names, before any module-scoped fixture runs."""
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(cell_cache.CACHE_DIR_ENV, raising=False)
        yield


@pytest.fixture(autouse=True)
def _private_run_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Give every test an empty run cache, so no test reads a run it did not simulate."""
    monkeypatch.setattr(runner, "DEFAULT_CACHE_DIR", tmp_path / "benchmark-cache")
