"""When somebody is expected back, estimated from past absences.

An absence teaches the local weekday, the local time it began and its length.
Comparable absences began on the same weekday at a similar time. Their median
return is the expectation, as long as the returns lie close enough together
to mean a habit.

The distance between two starts is measured around the clock. An absence that
began at 00:10 is close to one that begins at 23:45, and then it belongs to
the evening before: its weekday and its return shift with it.

Everything is compared in local wall time, so a change of the clocks moves no
return: somebody who comes home at six does so in summer and in winter.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from statistics import median, quantiles
from typing import Final

MIN_ABSENCE: Final = timedelta(minutes=60)
MAX_ABSENCE: Final = timedelta(hours=24)
SAMPLE_AGE: Final = timedelta(weeks=8)
MAX_SAMPLES: Final = 200
SIMILAR_START_MINUTES: Final = 120
MIN_SAMPLES_OF_THE_WEEKDAY: Final = 3
MIN_SAMPLES_OF_THE_GROUP: Final = 5
MAX_SPREAD_MINUTES: Final = 90
_FIRST_WEEKEND_DAY: Final = 5
_MINUTES_PER_DAY: Final = 24 * 60


@dataclass(frozen=True)
class AbsenceSample:
    """One past absence.

    Attributes
    ----------
    began_at : datetime
        When it began, as naive local time.
    minutes : float
        Its length on the local clock.
    """

    began_at: datetime
    minutes: float


@dataclass(frozen=True)
class _Precedent:
    """A past absence, seen from the day the running one began on.

    Attributes
    ----------
    day : date
        The day that corresponds to the start of the running absence.
    return_minutes : float
        The return in minutes after the midnight that day began with.
    """

    day: date
    return_minutes: float


def sample_of(began_at: datetime, ended_at: datetime) -> AbsenceSample | None:
    """Return what an absence teaches, ``None`` for a short or a long one.

    Parameters
    ----------
    began_at, ended_at : datetime
        The start and the return, as aware local times.
    """
    if not MIN_ABSENCE <= _elapsed(began_at, ended_at) <= MAX_ABSENCE:
        return None
    start = began_at.replace(tzinfo=None)
    length = ended_at.replace(tzinfo=None) - start
    return AbsenceSample(start, length.total_seconds() / 60)


def kept_samples(
    samples: Iterable[AbsenceSample], now: datetime
) -> tuple[AbsenceSample, ...]:
    """Return the latest samples, without the ones older than eight weeks.

    Parameters
    ----------
    samples : Iterable[AbsenceSample]
        The samples, oldest first.
    now : datetime
        The present, as aware local time.
    """
    oldest = now.replace(tzinfo=None) - SAMPLE_AGE
    return tuple(sample for sample in samples if sample.began_at >= oldest)[
        -MAX_SAMPLES:
    ]


def expected_return(
    samples: Iterable[AbsenceSample], began_at: datetime, now: datetime
) -> datetime | None:
    """Return when somebody is expected back from a running absence.

    Parameters
    ----------
    samples : Iterable[AbsenceSample]
        What past absences taught.
    began_at, now : datetime
        The start of the running absence and the present, as aware local
        times.

    Returns
    -------
    datetime | None
        The median return of comparable absences in local time. ``None`` with
        too few of them, with returns that lie too far apart, and for an
        absence of more than a day.
    """
    if _elapsed(began_at, now) > MAX_ABSENCE:
        return None
    start = _minutes_of_day(began_at)
    similar = [
        precedent
        for sample in samples
        if (precedent := _precedent(sample, start)) is not None
    ]
    comparable = [
        precedent
        for precedent in similar
        if precedent.day.weekday() == began_at.weekday()
    ]
    if len(comparable) < MIN_SAMPLES_OF_THE_WEEKDAY:
        comparable = [
            precedent
            for precedent in similar
            if _is_weekend(precedent.day) == _is_weekend(began_at)
        ]
        if len(comparable) < MIN_SAMPLES_OF_THE_GROUP:
            return None
    returns = [precedent.return_minutes for precedent in comparable]
    lower, _, upper = quantiles(returns, n=4, method="inclusive")
    if upper - lower > MAX_SPREAD_MINUTES:
        return None
    midnight = datetime.combine(began_at.date(), time())
    expected = (midnight + timedelta(minutes=median(returns))).replace(
        tzinfo=began_at.tzinfo
    )
    if not timedelta(0) <= _elapsed(began_at, expected) <= MAX_ABSENCE:
        return None
    return expected


def _precedent(sample: AbsenceSample, start: float) -> _Precedent | None:
    """Return ``sample`` as a precedent of an absence begun at ``start``.

    ``start`` is in minutes after midnight. ``None`` means that the two began
    too far apart on the clock.
    """
    began = _minutes_of_day(sample.began_at)
    days = round((start - began) / _MINUTES_PER_DAY)
    shifted = began + days * _MINUTES_PER_DAY
    if abs(shifted - start) > SIMILAR_START_MINUTES:
        return None
    return _Precedent(
        day=sample.began_at.date() - timedelta(days=days),
        return_minutes=shifted + sample.minutes,
    )


def _elapsed(start: datetime, end: datetime) -> timedelta:
    """Return the time that passes between two aware local times.

    Python subtracts two times of the same zone on the wall clock, which
    skips an hour when the clocks change.
    """
    return end.astimezone(UTC) - start.astimezone(UTC)


def _minutes_of_day(moment: datetime) -> float:
    """Return the minutes since midnight on the clock ``moment`` is read off."""
    return moment.hour * 60 + moment.minute + moment.second / 60


def _is_weekend(day: date) -> bool:
    """Return whether ``day`` is a Saturday or a Sunday."""
    return day.weekday() >= _FIRST_WEEKEND_DAY
