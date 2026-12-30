"""What the nights a valve rested through teach about the next one.

The opening a valve is to rest on for hours is chosen before the night. What
the night brings is not known by then: neighbours turn their heating down, a
door is shut, the people in the room warm it, it gets colder outside. Whether
the opening was a good one shows in how far from its target the room ends up
while the valve rests. This module turns that miss into the disturbance rate
that would have led to a better opening, and keeps the part the nights have in
common.

Only the opening chosen before the night takes the correction. Once the night
has begun, the observer sees it itself, and adding what it already sees would
count it twice. The same holds for what is learned: an opening chosen in the
middle of the night teaches nothing. An airing or a restart does not begin
another night.

The lesson is taken while the valve rests and not when the rest is over. Each
target temperature has a controller of its own, so the one that held the room
through Sleep is not run again before the next night.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .plant import PlantModelRC2

# A shorter rest shows how the radiator settles, not how the room holds.
SHORTEST_REST_S = 2 * 3600.0

# What the room does after this long says more about the morning than about the
# night: the sun comes in and the people get up.
LONGEST_REST_S = 8 * 3600.0

# Time constant of the mean miss. A person getting up early or an open door is
# over within the hour and moves it little.
MISS_TAU_S = 3600.0

# How long after it began the observer knows the night by itself.
NIGHT_KNOWN_S = 3600.0

# A valve that has not rested for this long begins another night when it does.
NIGHT_OVER_S = 4 * 3600.0

# The part of a night's miss the correction takes over. One odd night moves it
# by half of what it showed, and each night after it halves what is left.
LESSON_WEIGHT = 0.5

# The widest correction, as a shift of the room's heat balance in K. Beyond it
# a night differs from the evening by a fault, not by habit.
MAX_CORRECTION_LOSS_K = 6.0


@dataclass(frozen=True)
class RestState:
    """What outlives a restart: the correction, and the night it is in.

    Attributes
    ----------
    correction_K_per_min : float
        The disturbance the nights call for beyond what is known of it when
        their opening is chosen.
    night_began_s : float | None
        When the valve came to rest for the night, ``None`` before the first.
    rested_s : float | None
        The last time the valve rested or was set to rest.
    """

    correction_K_per_min: float = 0.0
    night_began_s: float | None = None
    rested_s: float | None = None


@dataclass(frozen=True)
class _Rest:
    """A rest whose opening was chosen before the night."""

    started_s: float
    opening: float
    # The correction as the nights before had left it.
    correction_K_per_min: float
    # The mean miss and the time it was last formed, ``None`` until the rest is
    # long enough to teach.
    mean_miss: tuple[float, float] | None = None


class RestLessons:
    """The correction learned from the nights one room's valve rested through."""

    def __init__(self, plant: PlantModelRC2, longest_gap_s: float) -> None:
        """Bind the room model that says how a room answers a disturbance.

        Parameters
        ----------
        plant : PlantModelRC2
            The model the resting opening is chosen on.
        longest_gap_s : float
            The longest time between two cycles of a rest. After a longer one
            the controller had stopped, and the rest was over before it.
        """
        self._plant = plant
        self._longest_gap_s = longest_gap_s
        self._rest: _Rest | None = None
        self.state = RestState()

    @property
    def bound_K_per_min(self) -> float:
        """Return the largest correction, in either sign."""
        return MAX_CORRECTION_LOSS_K / max(self._plant.params.tau_room_min, 1.0)

    @property
    def correction_K_per_min(self) -> float:
        """Return what the nights taught, whether or not it applies now."""
        return self.state.correction_K_per_min

    def correction_at(self, t_s: float) -> float:
        """Return the correction (K/min) for an opening chosen at ``t_s``.

        It is zero once the observer knows the night by itself.
        """
        return 0.0 if self._night_is_known(t_s) else self.correction_K_per_min

    def valve_is_set(self, t_s: float) -> None:
        """Note that the valve is to rest from ``t_s`` on.

        Whether that ends the rest it had shows on the next cycle: the opening
        chosen can be the one it already holds.
        """
        self._follow_the_clock(t_s)
        self._note_night(t_s)

    def observe(
        self, t_s: float, miss_K: float, opening: float, chosen: float, widest: float
    ) -> None:
        """Follow the room through a cycle in which the valve rests.

        Parameters
        ----------
        t_s : float
            The time of the cycle in seconds.
        miss_K : float
            How far the room is above its target.
        opening : float
            The valve fraction the valve rests on. A group rests on the mean of
            its valves, which their caps can hold below the one chosen.
        chosen : float
            The valve fraction the controller chose to rest on.
        widest : float
            The widest valve fraction it could choose.
        """
        self._follow_the_clock(t_s)
        self._note_night(t_s)
        night_is_known = self._night_is_known(t_s)
        rest = self._rest
        if rest is None or rest.opening != opening:
            if rest is not None and night_is_known:
                self._doubt(rest, t_s, miss_K)
            shut_for_a_warm_room = opening <= 0.0 < chosen
            self._rest = (
                None
                if night_is_known or shut_for_a_warm_room
                else _Rest(t_s, opening, self.correction_K_per_min)
            )
        elif SHORTEST_REST_S <= t_s - rest.started_s <= LONGEST_REST_S:
            self._learn(rest, t_s, miss_K, chosen, widest)

    def end(self) -> None:
        """Keep what the rest taught: the valve is moved again."""
        self._rest = None

    def discard(self, t_s: float) -> None:
        """Take back what the rest taught: a fault had moved the room.

        A rest that was over before the fault came up keeps its lesson.
        """
        self._follow_the_clock(t_s)
        if self._rest is not None:
            self._set_correction(self._rest.correction_K_per_min)
        self._rest = None

    def forget(self) -> None:
        """Drop what the nights taught, the running one included."""
        self._rest = None
        self._set_correction(0.0)

    def restore(self, state: RestState) -> None:
        """Adopt a persisted state, the correction held to the bound.

        A night with one stamp only cannot be told from the next one, so it
        counts as over.
        """
        self._rest = None
        stamped = None not in (state.night_began_s, state.rested_s)
        self.state = state if stamped else RestState()
        self._set_correction(state.correction_K_per_min)

    def _follow_the_clock(self, t_s: float) -> None:
        """Bring the stamps in line with the time of this cycle.

        They are read from the wall clock, which can step back; they then move
        back with it. A gap in which the controller did not run ends the rest,
        and a long one the night.
        """
        rested_s = self.state.rested_s
        if rested_s is None:
            return
        ahead_s = rested_s - t_s
        if ahead_s > 0.0:
            began_s = self.state.night_began_s
            self.state = replace(
                self.state,
                rested_s=t_s,
                night_began_s=None if began_s is None else began_s - ahead_s,
            )
            if self._rest is not None:
                # The mean starts again, which costs an hour of it.
                self._rest = replace(
                    self._rest, started_s=self._rest.started_s - ahead_s, mean_miss=None
                )
        if -ahead_s > self._longest_gap_s:
            self._rest = None
        if -ahead_s > NIGHT_OVER_S:
            self.state = replace(self.state, night_began_s=None)

    def _note_night(self, t_s: float) -> None:
        began_s = self.state.night_began_s
        self.state = replace(
            self.state, night_began_s=t_s if began_s is None else began_s, rested_s=t_s
        )

    def _night_is_known(self, t_s: float) -> bool:
        began_s = self.state.night_began_s
        return began_s is not None and t_s - began_s >= NIGHT_KNOWN_S

    def _learn(
        self, rest: _Rest, t_s: float, miss_K: float, chosen: float, widest: float
    ) -> None:
        """Take the lesson of ``rest`` as far as it has come.

        A valve at the end of its travel cannot do more for the room, so a
        miss it could not prevent teaches nothing.
        """
        if rest.mean_miss is not None:
            mean_K, formed_s = rest.mean_miss
            miss_K = mean_K + min(1.0, (t_s - formed_s) / MISS_TAU_S) * (
                miss_K - mean_K
            )
        self._rest = replace(rest, mean_miss=(miss_K, t_s))
        before = rest.correction_K_per_min
        learned = before + LESSON_WEIGHT * miss_K / self._answer(
            rest.opening, t_s - rest.started_s
        )
        if chosen <= 0.0:
            learned = min(before, learned)
        elif chosen >= widest:
            learned = max(before, learned)
        self._set_correction(learned)

    def _doubt(self, rest: _Rest, t_s: float, miss_K: float) -> None:
        """Give up half of a correction that made the night go wrong early.

        The valve had to be moved again before the rest was long enough to
        teach. The next night would go wrong the same way.
        """
        too_early = t_s - rest.started_s < SHORTEST_REST_S
        if too_early and rest.correction_K_per_min * miss_K < 0.0:
            self._set_correction(rest.correction_K_per_min * LESSON_WEIGHT)

    def _answer(self, opening: float, duration_s: float) -> float:
        """Return how far a disturbance of 1 K/min moves the room, in K."""
        start = np.zeros(self._plant.state_dim)
        still, moved = (
            self._plant.propagate(start, opening, 0.0, duration_s, rate)
            for rate in (0.0, 1.0)
        )
        return float(moved[0] - still[0])

    def _set_correction(self, rate_K_per_min: float) -> None:
        bound = self.bound_K_per_min
        self.state = replace(
            self.state, correction_K_per_min=max(-bound, min(bound, rate_K_per_min))
        )
