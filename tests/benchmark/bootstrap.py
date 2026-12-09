"""Confidence intervals and paired comparisons over rooms and scenarios.

A headline score is the mean over a grid of rooms × scenarios, each cell
already averaged over its noise seeds. Rooms and scenarios are both
samples: other homes would bring other rooms, and another scenario library
other events. Rooms of one home share a building, a heating system and an
occupant, so they are not independent draws: the bootstrap resamples the
homes with replacement, each drawn home with all its rooms, and the
scenarios with replacement, independently, and takes the mean of the grid
each draw picks; the spread of those means is the uncertainty of the
headline. A room without a home is a home of its own. Resampling rows and columns of a crossed grid this way
overstates its variance slightly (Owen 2007, "The pigeonhole bootstrap",
Annals of Applied Statistics 1:386), so the intervals err wide.

The draws are the same for every controller, so two controllers are
compared on the same rooms and scenarios in each draw: the comparison is
paired, and what the two share cancels out of their difference. The
generator's seed is fixed, so a report is reproducible to the digit.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

import numpy as np

#: The coverage of every interval.
CONFIDENCE = 0.95

#: Bootstrap draws per interval.
RESAMPLES = 4000

#: The seed of the draws.
SEED = 0

#: Scores per (room, scenario) cell.
Grid = Mapping[tuple[str, str], float]


class Verdict(StrEnum):
    """How the first of two controllers compares with the second."""

    BETTER = "better"
    WORSE = "worse"
    INDISTINGUISHABLE = "not distinguishable"


@dataclass(frozen=True)
class Interval:
    """A mean and its percentile bootstrap interval."""

    estimate: float
    low: float
    high: float


@dataclass(frozen=True)
class Comparison:
    """The mean difference ``first − second`` with its interval and verdict.

    The verdict is ``BETTER`` when the whole interval lies above zero,
    ``WORSE`` when it lies below, and ``INDISTINGUISHABLE`` otherwise.
    """

    first: str
    second: str
    difference: Interval
    verdict: Verdict


class ClusteredBootstrap:
    """Draws of homes and scenarios, the same for every grid scored with them.

    Parameters
    ----------
    rooms, scenarios : Sequence[str]
        The grid's rows and columns; their order fixes the draws.
    homes : Mapping[str, Hashable] | None
        The home of each room; a room it does not list, or every room
        without it, is a home of its own.
    resamples : int
        Number of draws.
    seed : int
        Seed of the draws.

    Raises
    ------
    ValueError
        If either axis is empty or ``resamples`` is below one.
    """

    def __init__(
        self,
        rooms: Sequence[str],
        scenarios: Sequence[str],
        *,
        homes: Mapping[str, Hashable] | None = None,
        resamples: int = RESAMPLES,
        seed: int = SEED,
    ) -> None:
        if not rooms or not scenarios:
            raise ValueError("a bootstrap needs at least one room and one scenario")
        if resamples < 1:
            raise ValueError(f"resamples must be >= 1, got {resamples}")
        self.rooms = tuple(rooms)
        self.scenarios = tuple(scenarios)
        self.resamples = resamples
        cluster_of = {
            room: ("home", homes[room]) if homes and room in homes else ("room", room)
            for room in self.rooms
        }
        clusters = list(dict.fromkeys(cluster_of.values()))
        #: The number of homes the rooms come from.
        self.homes = len(clusters)
        member = np.array(
            [
                [cluster_of[room] == cluster for room in self.rooms]
                for cluster in clusters
            ],
            dtype=np.float64,
        )
        rng = np.random.default_rng(seed)
        # Each room is drawn as often as its home.
        self._room_counts = _draws(rng, len(clusters), resamples) @ member
        self._scenario_counts = _draws(rng, len(self.scenarios), resamples)

    def _matrix(self, grid: Grid) -> np.ndarray:
        missing = [
            (room, scenario)
            for room in self.rooms
            for scenario in self.scenarios
            if (room, scenario) not in grid
        ]
        if missing:
            raise ValueError(f"the grid lacks {len(missing)} cells, first {missing[0]}")
        return np.array(
            [
                [grid[(room, scenario)] for scenario in self.scenarios]
                for room in self.rooms
            ],
            dtype=np.float64,
        )

    def _interval(self, matrix: np.ndarray) -> Interval:
        # A draw of large homes holds more rooms than one of small homes.
        cells = self._room_counts.sum(axis=1) * len(self.scenarios)
        means = (
            np.einsum("bi,ij,bj->b", self._room_counts, matrix, self._scenario_counts)
            / cells
        )
        tail = (1.0 - CONFIDENCE) / 2.0
        low, high = np.quantile(means, [tail, 1.0 - tail])
        return Interval(float(matrix.mean()), float(low), float(high))

    def interval(self, grid: Grid) -> Interval:
        """Return the grid's mean and its interval.

        Raises
        ------
        ValueError
            If the grid lacks a room × scenario cell.
        """
        return self._interval(self._matrix(grid))

    def compare(self, first: str, second: str, grids: Mapping[str, Grid]) -> Comparison:
        """Compare two controllers on the same draws.

        Raises
        ------
        ValueError
            If either grid lacks a room × scenario cell.
        """
        difference = self._interval(
            self._matrix(grids[first]) - self._matrix(grids[second])
        )
        if difference.low > 0.0:
            verdict = Verdict.BETTER
        elif difference.high < 0.0:
            verdict = Verdict.WORSE
        else:
            verdict = Verdict.INDISTINGUISHABLE
        return Comparison(first, second, difference, verdict)


def _draws(rng: np.random.Generator, size: int, resamples: int) -> np.ndarray:
    """Return how often each of ``size`` items is drawn, one row per resample."""
    return rng.multinomial(size, np.full(size, 1.0 / size), size=resamples).astype(
        np.float64
    )
