"""The clustered bootstrap: reproducible intervals and paired verdicts."""

from __future__ import annotations

import numpy as np
import pytest

from tests.benchmark.bootstrap import ClusteredBootstrap, Grid, Verdict
from tests.benchmark.reporter import render_headline

_ROOMS = [f"room{i}" for i in range(12)]
_SCENARIOS = [f"S{j:02d}" for j in range(20)]


def _grid(values: np.ndarray) -> Grid:
    return {
        (room, scenario): float(values[i, j])
        for i, room in enumerate(_ROOMS)
        for j, scenario in enumerate(_SCENARIOS)
    }


def _noise(seed: int, scale: float) -> np.ndarray:
    return np.random.default_rng(seed).normal(
        0.0, scale, (len(_ROOMS), len(_SCENARIOS))
    )


def _bootstrap(**kwargs) -> ClusteredBootstrap:
    return ClusteredBootstrap(_ROOMS, _SCENARIOS, **kwargs)


def test_the_same_seed_gives_the_same_interval() -> None:
    grid = _grid(0.7 + _noise(1, 0.1))
    first = _bootstrap().interval(grid)
    assert _bootstrap().interval(grid) == first
    assert _bootstrap(seed=1).interval(grid) != first


def test_the_interval_holds_the_mean() -> None:
    values = 0.7 + _noise(2, 0.1)
    interval = _bootstrap().interval(_grid(values))
    assert interval.estimate == pytest.approx(values.mean())
    assert interval.low < interval.estimate < interval.high


def test_a_constant_grid_has_no_spread() -> None:
    interval = _bootstrap().interval(_grid(np.full((12, 20), 0.5)))
    assert (interval.low, interval.estimate, interval.high) == pytest.approx(
        (0.5, 0.5, 0.5)
    )


def test_a_clear_lead_is_better_and_its_mirror_worse() -> None:
    base = 0.6 + _noise(3, 0.1)
    grids = {"a": _grid(base + 0.05 + _noise(4, 0.01)), "b": _grid(base)}
    assert _bootstrap().compare("a", "b", grids).verdict is Verdict.BETTER
    assert _bootstrap().compare("b", "a", grids).verdict is Verdict.WORSE


def test_identical_controllers_are_not_distinguishable() -> None:
    grid = _grid(0.6 + _noise(5, 0.1))
    comparison = _bootstrap().compare("a", "b", {"a": grid, "b": grid})
    assert comparison.verdict is Verdict.INDISTINGUISHABLE
    assert comparison.difference.estimate == 0.0


def test_independent_noise_around_the_same_mean_is_not_distinguishable() -> None:
    grids = {"a": _grid(0.6 + _noise(6, 0.1)), "b": _grid(0.6 + _noise(7, 0.1))}
    assert _bootstrap().compare("a", "b", grids).verdict is Verdict.INDISTINGUISHABLE


def test_pairing_cancels_what_both_controllers_share() -> None:
    """A small steady lead shows through a room spread far wider than it.

    Each controller's own interval is wide, because the rooms differ
    widely; the difference is taken draw by draw on the same rooms, so the
    rooms' spread cancels out of it.
    """
    rooms = np.linspace(0.2, 0.9, len(_ROOMS))[:, None]
    base = rooms + _noise(8, 0.01)
    grids = {"a": _grid(base + 0.01), "b": _grid(base)}
    bootstrap = _bootstrap()
    a, b = bootstrap.interval(grids["a"]), bootstrap.interval(grids["b"])
    assert a.low < b.high
    assert bootstrap.compare("a", "b", grids).verdict is Verdict.BETTER


def test_a_lead_from_one_room_is_not_distinguishable() -> None:
    """Resampling rooms keeps one room's win from standing for all of them."""
    lead = np.zeros((len(_ROOMS), len(_SCENARIOS)))
    lead[0] = 0.5
    base = 0.6 + _noise(9, 0.05)
    grids = {"a": _grid(base + lead), "b": _grid(base)}
    assert _bootstrap().compare("a", "b", grids).verdict is Verdict.INDISTINGUISHABLE


def test_a_lead_from_one_scenario_is_not_distinguishable() -> None:
    """Resampling scenarios keeps one event's win from standing for all of them."""
    lead = np.zeros((len(_ROOMS), len(_SCENARIOS)))
    lead[:, 0] = 0.5
    base = 0.6 + _noise(10, 0.05)
    grids = {"a": _grid(base + lead), "b": _grid(base)}
    assert _bootstrap().compare("a", "b", grids).verdict is Verdict.INDISTINGUISHABLE


def test_a_missing_cell_is_an_error() -> None:
    grid = dict(_grid(np.zeros((12, 20))))
    del grid[("room3", "S07")]
    with pytest.raises(ValueError, match="lacks 1 cells"):
        _bootstrap().interval(grid)


def test_an_empty_axis_is_an_error() -> None:
    with pytest.raises(ValueError):
        ClusteredBootstrap([], _SCENARIOS)


def test_the_headline_compares_adjacent_ranks() -> None:
    """Each row is compared with the next one down, then the requested pairs."""
    base = 0.6 + _noise(11, 0.1)
    jitter = _noise(12, 0.001)
    grids = {
        "low": _grid(base),
        "high": _grid(base + 0.1),
        # Just below "high" on the mean, well inside the noise.
        "close": _grid(base + 0.1 + jitter - jitter.mean() - 1e-6),
    }
    lines = render_headline(grids, _bootstrap(), compare=[("low", "high")]).splitlines()
    adjacent = next(i for i, line in enumerate(lines) if line.startswith("Adjacent"))
    assert lines[adjacent + 1].startswith("  high − close")
    assert lines[adjacent + 1].endswith("not distinguishable")
    assert lines[adjacent + 2].startswith("  close − low")
    assert lines[adjacent + 2].endswith("better")
    assert lines[-1].startswith("  low − high")
    assert lines[-1].endswith("worse")


def test_a_lead_carried_by_one_home_is_not_distinguishable() -> None:
    """Four rooms of one home lead; drawn as rooms they look like a sample, as a home they do not."""
    homes = {room: i // 4 for i, room in enumerate(_ROOMS)}
    base = 0.6 + _noise(8, 0.01)
    lead = np.zeros((len(_ROOMS), len(_SCENARIOS)))
    lead[:4] = 0.05
    grids = {"a": _grid(base + lead), "b": _grid(base)}
    assert _bootstrap().compare("a", "b", grids).verdict is Verdict.BETTER
    by_home = _bootstrap(homes=homes).compare("a", "b", grids)
    assert by_home.verdict is Verdict.INDISTINGUISHABLE


def test_rooms_of_their_own_homes_draw_as_rooms() -> None:
    grid = _grid(0.7 + _noise(9, 0.1))
    own = {room: room for room in _ROOMS}
    assert _bootstrap(homes=own).interval(grid) == _bootstrap().interval(grid)
    assert _bootstrap(homes=own).homes == len(_ROOMS)
    assert _bootstrap(homes=dict.fromkeys(_ROOMS, 0)).homes == 1
