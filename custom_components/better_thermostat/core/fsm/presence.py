"""Presence region: present -> away -> present, with a warm-up in between.

The region takes what the sources of a room answer and decides whether
anybody is there. A person is there while at home, a presence sensor while
it detects somebody. An absence starts on live answers only: until then a
source without one counts as there, so a failing source cools no room. During
an absence a silent source keeps its last answer, so its failure ends none.

A room is away while no presence sensor reports anybody and either all
persons have been gone for their delay, or the room has been empty for its
own. The room's delay counts from the last detection or the last return of a
person, whichever came later. A room with presence sensors that all persons
have left waits for the room's delay after the last detection as well, or a
guest would lose the heat whenever a motion sensor clears. A detection or the
return of a person ends the absence at once.

With an expected return a room that is away warms up in time for it. If nobody
has come an hour after that, the room is away again, and this absence is not
warmed up a second time.

Times are wall clock times, because an absence outlives a restart. One that
lies ahead of the present, after the clock was set back, becomes the present.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final

type Answers = Mapping[str, bool | None]

_NO_SOURCES: Answers = MappingProxyType({})

MAX_WARM_UP: Final = timedelta(hours=4)
WARM_UP_GRACE: Final = timedelta(minutes=60)


class PresencePhase(StrEnum):
    """What the thermostat counts the room as."""

    PRESENT = "present"
    AWAY = "away"
    PREHEATING = "preheating"


@dataclass(frozen=True)
class PresenceParams:
    """How long nobody has to be there before a room is away, in seconds."""

    person_delay_seconds: float
    room_delay_seconds: float


@dataclass(frozen=True)
class PresenceState:
    """State of the presence region.

    Attributes
    ----------
    phase : PresencePhase
        What the room counts as.
    persons, sensors : Mapping[str, bool | None]
        The last answer of each source, ``None`` for one that never had any.
    answering : frozenset[str]
        The sources that had a live answer at the last observation.
    persons_gone_since : datetime | None
        Since when all persons are gone; ``None`` while one is there.
    room_empty_since : datetime | None
        Since when no presence sensor detects anybody; ``None`` while one
        does.
    person_returned_at : datetime | None
        When a person came back last.
    somebody_came : bool
        Whether anybody came during the absence. It is kept until the region
        advances, which can be later than the observation.
    return_seen : bool
        Whether the source that ended the absence had answered right before,
        so that the moment of its change is the moment of the return.
    started_at : datetime | None
        When the running absence began, ``None`` if that is not known.
    held : bool
        Whether a setting of the user rules the room until the presence
        changes.
    gave_up : bool
        Whether the room warmed up during this absence and nobody came.
    """

    phase: PresencePhase = PresencePhase.PRESENT
    persons: Answers = _NO_SOURCES
    sensors: Answers = _NO_SOURCES
    answering: frozenset[str] = frozenset()
    persons_gone_since: datetime | None = None
    room_empty_since: datetime | None = None
    person_returned_at: datetime | None = None
    somebody_came: bool = False
    return_seen: bool = False
    started_at: datetime | None = None
    held: bool = False
    gave_up: bool = False

    @property
    def nobody_there(self) -> bool:
        """Whether the sources, delays aside, leave nobody in the room."""
        if self.sensors:
            return self.room_empty_since is not None
        return self.persons_gone_since is not None


def observe(
    state: PresenceState, *, persons: Answers, sensors: Answers, now: datetime
) -> PresenceState:
    """Take one answer of every source and leave the phase as it is.

    Parameters
    ----------
    state : PresenceState
        The region before the observation.
    persons, sensors : Mapping[str, bool | None]
        What each configured source answers now, ``None`` without a usable
        state. A source missing here is no longer configured.
    now : datetime
        The time of the observation.

    Returns
    -------
    PresenceState
        The region with the new answers and the times that follow from them.
    """
    is_absent = state.phase is not PresencePhase.PRESENT
    known_persons = _with_last_answers(persons, state.persons)
    known_sensors = _with_last_answers(sensors, state.sensors)
    returned = {
        person
        for person, answer in persons.items()
        if answer is True and state.persons.get(person) is False
    }
    detecting = {
        sensor for sensor, answer in known_sensors.items() if answer is not False
    }
    came = returned | detecting if is_absent else set()
    return replace(
        state,
        persons=known_persons,
        sensors=known_sensors,
        answering=frozenset(
            source
            for source, answer in (*persons.items(), *sensors.items())
            if answer is not None
        ),
        persons_gone_since=_since(
            state.persons_gone_since, known_persons if is_absent else persons, now
        ),
        room_empty_since=_since(
            state.room_empty_since, known_sensors if is_absent else sensors, now
        ),
        person_returned_at=now if returned else _capped(state.person_returned_at, now),
        somebody_came=state.somebody_came or bool(came),
        return_seen=state.return_seen
        or (not state.somebody_came and bool(came & state.answering)),
        started_at=_capped(state.started_at, now),
    )


def advance(
    state: PresenceState, *, now: datetime, params: PresenceParams
) -> PresenceState:
    """Start or end an absence after an observation.

    Parameters
    ----------
    state : PresenceState
        The region after :func:`observe`.
    now : datetime
        The time of the decision.
    params : PresenceParams
        The delays before an absence starts. They do not end a running one.

    Returns
    -------
    PresenceState
        The region with the phase that holds from now on.
    """
    if state.phase is not PresencePhase.PRESENT:
        if state.somebody_came or not state.nobody_there:
            return _present(state)
        return state
    if not _is_away(state, now, params):
        return state
    return replace(
        state,
        phase=PresencePhase.AWAY,
        started_at=_latest(
            state.persons_gone_since, state.room_empty_since, state.person_returned_at
        ),
    )


def warm_up(
    state: PresenceState,
    *,
    now: datetime,
    expected: datetime | None,
    lead: timedelta | None,
) -> PresenceState:
    """Start or end the warm-up before an expected return.

    The return is a time of the local clock, and a warm-up takes real time.
    Python adds to a local time on the clock, which is an hour off in a night
    the clocks change, so the arithmetic runs in UTC.

    Parameters
    ----------
    state : PresenceState
        The region after :func:`advance`.
    now : datetime
        The time of the decision.
    expected : datetime | None
        When somebody is expected back; ``None`` without an expectation and
        while the room must not warm up.
    lead : timedelta | None
        How long the room takes to warm up, ``None`` without a room
        temperature. A warm-up that runs does not need it.

    Returns
    -------
    PresenceState
        The region with the phase that holds from now on.
    """
    if expected is not None:
        expected = expected.astimezone(UTC)
    if state.phase is PresencePhase.PREHEATING:
        if expected is None:
            return replace(state, phase=PresencePhase.AWAY)
        if now >= expected + WARM_UP_GRACE:
            return replace(state, phase=PresencePhase.AWAY, gave_up=True)
        return state
    if (
        state.phase is PresencePhase.PRESENT
        or state.held
        or state.gave_up
        or expected is None
        or lead is None
    ):
        return state
    starts_at = expected - min(max(lead, timedelta(0)), MAX_WARM_UP)
    if starts_at <= now < expected + WARM_UP_GRACE:
        return replace(state, phase=PresencePhase.PREHEATING)
    return state


def hold(state: PresenceState) -> PresenceState:
    """Return a running absence during which a setting of the user holds."""
    return replace(state, phase=PresencePhase.AWAY, held=True)


def release(state: PresenceState) -> PresenceState:
    """Return a running absence in which no setting of the user holds any more."""
    return replace(state, held=False)


def _present(state: PresenceState) -> PresenceState:
    """Return the region with the absence over and nothing left of it."""
    return PresenceState(
        persons=state.persons,
        sensors=state.sensors,
        answering=state.answering,
        persons_gone_since=state.persons_gone_since,
        room_empty_since=state.room_empty_since,
        person_returned_at=state.person_returned_at,
    )


def _is_away(state: PresenceState, now: datetime, params: PresenceParams) -> bool:
    """Return whether nobody has been there for one of the delays."""
    if not state.nobody_there:
        return False
    room_delay = timedelta(seconds=params.room_delay_seconds)
    if state.room_empty_since is not None and now - state.room_empty_since < room_delay:
        return False
    persons_left = state.persons_gone_since is not None and (
        now - state.persons_gone_since >= timedelta(seconds=params.person_delay_seconds)
    )
    return persons_left or (
        state.room_empty_since is not None
        and (
            state.person_returned_at is None
            or now - state.person_returned_at >= room_delay
        )
    )


def _with_last_answers(answers: Answers, last: Answers) -> Answers:
    """Return ``answers`` with a missing one filled in from the last known."""
    return MappingProxyType(
        {
            source: last.get(source) if answer is None else answer
            for source, answer in answers.items()
        }
    )


def _since(known: datetime | None, answers: Answers, now: datetime) -> datetime | None:
    """Return since when every source answers no, ``None`` while one does not."""
    if not answers or any(answer is not False for answer in answers.values()):
        return None
    return _capped(known, now) or now


def _capped(moment: datetime | None, now: datetime) -> datetime | None:
    """Return ``moment``, or ``now`` if it lies ahead of it."""
    return None if moment is None else min(moment, now)


def _latest(*moments: datetime | None) -> datetime | None:
    """Return the latest of the moments that are known."""
    return max((moment for moment in moments if moment is not None), default=None)
