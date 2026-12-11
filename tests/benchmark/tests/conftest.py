"""Fixtures shared by the benchmark tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.benchmark import cell_cache, runner


@pytest.fixture(autouse=True)
def _private_run_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Give every test an empty run cache, so no test reads a run it did not simulate."""
    monkeypatch.delenv(cell_cache.CACHE_DIR_ENV, raising=False)
    monkeypatch.setattr(runner, "DEFAULT_CACHE_DIR", tmp_path / "benchmark-cache")
