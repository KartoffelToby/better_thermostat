"""Contact recovery region: a room heats itself back up after it was aired.

The walls stay warm while a window is open. Once it closes they heat the
air, and a learner that measures the room then takes their heat for the
radiator's. The room is therefore taken to recover from an opening for as
long as the opening lasted, within ``SHORTEST_RECOVERY_SECONDS`` and
``LONGEST_RECOVERY_SECONDS``. Openings that follow each other within a
recovery add up.

The region reads the contacts of a room as one: the room is open from the
first contact that opens to the last one that closes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

SHORTEST_RECOVERY_SECONDS: Final = 15.0 * 60.0
LONGEST_RECOVERY_SECONDS: Final = 120.0 * 60.0


@dataclass(frozen=True)
class ContactReading:
    """What the contacts of a room read at one moment.

    Parameters
    ----------
    reported_open : bool
        Whether any contact reports open, before its open delay has passed
        as well.
    confirmed_open : bool
        Whether any contact counts as open: from the end of its open delay
        to the end of its close delay.
    change_seen : bool
        Whether the contact itself reported the change that led to this
        reading. ``False`` for a contact that was open when its first
        reading arrived and for one that was lost while it was open, also
        while another contact keeps the room open.
    """

    reported_open: bool
    confirmed_open: bool
    change_seen: bool = True


@dataclass(frozen=True)
class ContactOpening:
    """An opening that has not ended yet, timed by what the contacts report.

    ``closed_since`` is when the last contact reported closed while a close
    delay still runs. ``length_known`` turns ``False`` once the start or the
    end of the opening was not seen on one of the contacts, and stays so.
    """

    opened_at: float
    confirmed: bool
    length_known: bool
    closed_since: float | None = None


@dataclass(frozen=True)
class ContactRecovery:
    """State of the contact recovery region.

    ``open_seconds`` is how long the contacts were open in the openings the
    running recovery answers for. Times are on the monotonic clock.
    """

    opening: ContactOpening | None = None
    open_seconds: float = 0.0
    recovers_until: float | None = None

    def holds_learning(self, now: float) -> bool:
        """Return whether a contact is open or the room still recovers from it."""
        return self.opening is not None or self._recovers(now)

    def _recovers(self, now: float) -> bool:
        return self.recovers_until is not None and now < self.recovers_until


def recovery_after_restart(now: float) -> ContactRecovery:
    """Return the longest recovery, for an opening whose length was lost."""
    return _recovering(LONGEST_RECOVERY_SECONDS, now)


def step(
    state: ContactRecovery, reading: ContactReading, now: float
) -> ContactRecovery:
    """Advance the region by one reading of the contacts at ``now``."""
    if reading.reported_open:
        return _opened(state, reading, now)
    opening = state.opening
    if opening is None:
        return state
    closed_at = now if opening.closed_since is None else opening.closed_since
    length_known = opening.length_known and (
        reading.change_seen or opening.closed_since is not None
    )
    if reading.confirmed_open:
        return replace(
            state,
            opening=replace(
                opening,
                confirmed=True,
                length_known=length_known,
                closed_since=closed_at,
            ),
        )
    if not length_known:
        return _recovering(LONGEST_RECOVERY_SECONDS, now)
    if not opening.confirmed:
        return replace(state, opening=None)
    return _recovering(state.open_seconds + closed_at - opening.opened_at, closed_at)


def _opened(
    state: ContactRecovery, reading: ContactReading, now: float
) -> ContactRecovery:
    if state.opening is None:
        return replace(
            state,
            opening=ContactOpening(
                opened_at=now,
                confirmed=reading.confirmed_open,
                length_known=reading.change_seen,
            ),
            open_seconds=state.open_seconds if state._recovers(now) else 0.0,
        )
    return replace(
        state,
        opening=replace(
            state.opening,
            confirmed=state.opening.confirmed or reading.confirmed_open,
            length_known=state.opening.length_known and reading.change_seen,
            closed_since=None,
        ),
    )


def _recovering(open_seconds: float, closed_at: float) -> ContactRecovery:
    length = min(max(open_seconds, SHORTEST_RECOVERY_SECONDS), LONGEST_RECOVERY_SECONDS)
    return ContactRecovery(open_seconds=open_seconds, recovers_until=closed_at + length)
