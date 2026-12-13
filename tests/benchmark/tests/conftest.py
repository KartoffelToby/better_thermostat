"""Fixtures shared by the benchmark tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.benchmark import cell_cache, runner


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip the tests marked slow unless ``--run-slow`` is given.

    Each runs longer than a second, simulating many or long scenarios,
    most against the clairvoyant reference, and together they take about
    40 CPU minutes. The benchmark serves the development of the
    control algorithms, so they run there, not with every change.
    """
    if config.getoption("--run-slow"):
        return
    skip = pytest.mark.skip(reason="a long simulation check; run with --run-slow")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)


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
