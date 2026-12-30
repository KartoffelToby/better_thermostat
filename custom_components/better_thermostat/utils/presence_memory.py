"""What the runtime store keeps of the presence in a room.

The past absences are private, and so are the persons of the home. This
section of the store is the only place that holds the absences, and the names
leave the thermostat in no download. Every value read back is data: one that does not have its shape is left out,
and the rest is used.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import MAXYEAR, MINYEAR, datetime
from typing import Final

from ..core.expected_return import AbsenceSample
from .stored_state import StoredPresence
from .stored_values import finite_or_none, is_json_object


@dataclass(frozen=True)
class PresenceMemory:
    """The presence of a room as it outlives a restart.

    Attributes
    ----------
    absence_ran : bool
        Whether an absence was running, also if its start is not readable.
    started_at : datetime | None
        When that absence began.
    persons_gone_since, room_empty_since : datetime | None
        Since when all persons are gone, and the room is empty.
    person_returned_at : datetime | None
        When a person came back last.
    answers : Mapping[str, bool]
        The last answer of each source that had one.
    samples : tuple[AbsenceSample, ...]
        The past absences the return times are learned from, oldest first.
    """

    absence_ran: bool = False
    started_at: datetime | None = None
    persons_gone_since: datetime | None = None
    room_empty_since: datetime | None = None
    person_returned_at: datetime | None = None
    answers: Mapping[str, bool] = field(default_factory=dict)
    samples: tuple[AbsenceSample, ...] = ()


# A day with 25 hours, when the clocks are set back.
_LONGEST_MINUTES: Final = 25 * 60

NO_PRESENCE: Final = PresenceMemory()


def write_presence(memory: PresenceMemory) -> StoredPresence:
    """Return the stored form of the presence."""
    return {
        "absence_ran": memory.absence_ran,
        "started_at": _written(memory.started_at),
        "persons_gone_since": _written(memory.persons_gone_since),
        "room_empty_since": _written(memory.room_empty_since),
        "person_returned_at": _written(memory.person_returned_at),
        "answers": dict(memory.answers),
        "samples": [
            {"began_at": sample.began_at.isoformat(), "minutes": sample.minutes}
            for sample in memory.samples
        ],
    }


def read_presence(stored: Mapping[str, object]) -> PresenceMemory:
    """Return the presence from its stored form, without what is malformed."""
    answers = stored.get("answers")
    return PresenceMemory(
        absence_ran=stored.get("absence_ran") is True,
        started_at=_moment(stored.get("started_at")),
        persons_gone_since=_moment(stored.get("persons_gone_since")),
        room_empty_since=_moment(stored.get("room_empty_since")),
        person_returned_at=_moment(stored.get("person_returned_at")),
        answers={
            source: answer
            for source, answer in (answers.items() if is_json_object(answers) else ())
            if isinstance(answer, bool)
        },
        samples=_samples(stored.get("samples")),
    )


def _samples(stored: object) -> tuple[AbsenceSample, ...]:
    """Return the readable ones among the stored samples."""
    if not isinstance(stored, list):
        return ()
    samples = (_sample(item) for item in stored)
    return tuple(sample for sample in samples if sample is not None)


def _sample(stored: object) -> AbsenceSample | None:
    """Return a stored sample, ``None`` for one of the wrong shape or length."""
    if not is_json_object(stored):
        return None
    began_at, minutes = stored.get("began_at"), finite_or_none(stored.get("minutes"))
    if not isinstance(began_at, str) or minutes is None:
        return None
    try:
        start = datetime.fromisoformat(began_at)
    except ValueError:
        return None
    if (
        start.tzinfo is not None
        or not _is_on_every_calendar(start)
        or not 0 <= minutes <= _LONGEST_MINUTES
    ):
        return None
    return AbsenceSample(start, minutes)


def _written(moment: datetime | None) -> str | None:
    """Return the stored form of a time."""
    return None if moment is None else moment.isoformat()


def _moment(stored: object) -> datetime | None:
    """Return a stored time, or ``None`` if it is none or not usable."""
    if not isinstance(stored, str):
        return None
    try:
        moment = datetime.fromisoformat(stored)
    except ValueError:
        return None
    if moment.utcoffset() is None or not _is_on_every_calendar(moment):
        return None
    return moment


def _is_on_every_calendar(moment: datetime) -> bool:
    """Return whether ``moment`` can be read in any time zone.

    In the first and the last year Python knows, a conversion or a shift by
    some hours can leave the range and raise.
    """
    return MINYEAR < moment.year < MAXYEAR
