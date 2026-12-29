"""Write log of one TRV: what went out on each channel, and what came back.

The control loop decides on every cycle, but only a write costs radio time
and battery, and only a write can be refused, lost or answered with another
value. The log keeps, per write channel, the latest writes with their
outcome, the reports in which the TRV showed another value than the one last
written, and how many writes each day saw.

The log is bounded. Writes that repeat the one before them share an entry
that counts them, and every channel keeps its own number of entries, so a
channel that writes often does not push out the entries of a quiet one.
Writes that alternate cannot share an entry, and a loop of them soon fills
the channel. The entries around the start of such a burst are therefore kept
apart.

Time arrives as an argument, as an aware datetime in the local time zone:
the day a write counts for is the user's day.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
import math
from typing import Final, Literal, get_args

from .recorder import Json

type LoggedValue = str | int | float | bool | None

# The channels the log tells apart: the paths the delegate writes through,
# and the room temperature a model quirk mirrors into its device.
LoggedChannel = Literal[
    "temperature",
    "hvac_mode",
    "offset",
    "valve override",
    "valve adapter",
    "external_temperature",
]
_CHANNELS: Final[tuple[LoggedChannel, ...]] = get_args(LoggedChannel)

ENTRIES_PER_CHANNEL: Final = 100
DAYS_KEPT: Final = 7

# A channel is in a burst from this many write entries within the window on,
# until they fall below the second number. Repeats share an entry, so only
# writes that keep changing the value count.
BURST_WINDOW: Final = timedelta(hours=1)
BURST_BEGINS_AT: Final = 30
BURST_ENDS_BELOW: Final = 15
# How many entries before the window a burst began in are kept with it.
ENTRIES_BEFORE_BURST: Final = 5
# How many reports in a row are remembered for a burst once newer entries have
# pushed them out of the channel's own.
REPORTS_REMEMBERED: Final = 3


class WriteEvent(StrEnum):
    """What an entry of the log stands for."""

    # The write is under way.
    PENDING = "pending"
    # The service call returned.
    SENT = "sent"
    # Every attempt raised or ran out of time.
    FAILED = "failed"
    # The write was cancelled while under way; it may have reached the TRV.
    CANCELLED = "cancelled"
    # The TRV reported another value than the one last written.
    REPORTED = "reported"


def _instant(moment: datetime) -> float:
    """Return a time in a form that orders by when it happened.

    Two times of the same zone compare by their clock reading, which repeats
    an hour when summer time ends.
    """
    return moment.timestamp()


@dataclass(slots=True)
class LogEntry:
    """One write, a run of equal writes, or a report that differs from them.

    Attributes
    ----------
    value : LoggedValue
        The value written or reported.
    event : WriteEvent
        What the entry stands for.
    first_at : datetime
        When the write, or the first of the run, started.
    last_at : datetime
        When the last of the run started.
    count : int
        How many equal writes or reports the entry stands for.
    attempts : int
        How many attempts the writes took together; 0 for a report.
    error : str | None
        The type of the exception a failed write ended with. Its message is
        left out, since it can name hosts and accounts.
    confirmed_at : datetime | None
        When the TRV first reported the value after the write.
    last_confirmed_at : datetime | None
        When the TRV last reported the value after a later write of the run;
        None while the run has the one confirmation.
    sent_nothing : bool
        Whether the writer said that no command went out, see
        :meth:`TrvWriteLog.nothing_sent`.
    commanded : bool
        Whether the writer named the value it was about to send, see
        :meth:`TrvWriteLog.went_out_as`.
    """

    value: LoggedValue
    event: WriteEvent
    first_at: datetime
    last_at: datetime
    count: int = 1
    attempts: int = 0
    error: str | None = None
    confirmed_at: datetime | None = None
    last_confirmed_at: datetime | None = None
    sent_nothing: bool = False
    commanded: bool = False

    def same_as(self, other: LogEntry) -> bool:
        """Return whether both entries say the same apart from their time."""
        return (self.value, self.event, self.error) == (
            other.value,
            other.event,
            other.error,
        )

    def confirm(self, now: datetime) -> bool:
        """Take a report of the value; False when it confirms nothing new.

        The first report after a write confirms it. Further ones say nothing
        new until the value is written again.
        """
        latest = self.last_confirmed_at or self.confirmed_at
        if latest is not None and _instant(latest) >= _instant(self.last_at):
            return False
        self._add_confirmation(now)
        return True

    def _add_confirmation(self, confirmed_at: datetime) -> None:
        if self.confirmed_at is None:
            self.confirmed_at = confirmed_at
        else:
            self.last_confirmed_at = confirmed_at

    def take_in(self, repeat: LogEntry) -> None:
        """Count an equal, later entry as part of this one."""
        self.last_at = repeat.last_at
        self.count += repeat.count
        self.attempts += repeat.attempts
        if repeat.confirmed_at is not None:
            self._add_confirmation(repeat.confirmed_at)

    def export(self) -> dict[str, Json]:
        """Return the entry as JSON-ready values, without the empty fields."""
        exported: dict[str, Json] = {
            "event": self.event.value,
            "value": self.value,
            "first_at": self.first_at.isoformat(),
        }
        if self.count > 1:
            exported["last_at"] = self.last_at.isoformat()
            exported["count"] = self.count
        if self.attempts:
            exported["attempts"] = self.attempts
        if self.error is not None:
            exported["error"] = self.error
        if self.confirmed_at is not None:
            exported["confirmed_at"] = self.confirmed_at.isoformat()
        if self.last_confirmed_at is not None:
            exported["last_confirmed_at"] = self.last_confirmed_at.isoformat()
        return exported


@dataclass(slots=True)
class DayCount:
    """How much one channel wrote on one day.

    ``attempts`` counts every try of a retried write, so it is the number
    closest to the radio traffic.
    """

    writes: int = 0
    attempts: int = 0
    failed: int = 0


@dataclass(slots=True)
class _Channel:
    """The entries and counts of one write channel, oldest first."""

    entries: list[LogEntry] = field(default_factory=list)
    days: dict[str, DayCount] = field(default_factory=dict)
    burst_start: list[LogEntry] = field(default_factory=list)
    in_burst: bool = False
    # Entries the channel no longer keeps, for a burst still building up: a
    # TRV that reports a lot between the writes would push out its start.
    pushed_out: list[LogEntry] = field(default_factory=list)

    def last_write(self) -> LogEntry | None:
        """Return the latest write, whatever its outcome."""
        return next(
            (
                entry
                for entry in reversed(self.entries)
                if entry.event is not WriteEvent.REPORTED
            ),
            None,
        )

    def share_with_previous(self) -> None:
        """Fold the newest entry into the one before it when both say the same."""
        if len(self.entries) < 2:
            return
        previous, newest = self.entries[-2:]
        if not previous.same_as(newest):
            return
        previous.take_in(newest)
        self.entries.pop()

    def trim(self) -> None:
        """Drop the oldest entries and days beyond what the log keeps.

        The latest write stays however many reports followed it, since
        every report is compared with it.
        """
        write = self.last_write()
        dropped = self.entries[:-ENTRIES_PER_CHANNEL]
        del self.entries[:-ENTRIES_PER_CHANNEL]
        if write is not None and all(entry is not write for entry in self.entries):
            dropped = [entry for entry in dropped if entry is not write]
            dropped.append(self.entries[0])
            self.entries[0] = write
        self._remember(dropped)
        for day in sorted(self.days)[:-DAYS_KEPT]:
            del self.days[day]

    def _remember(self, dropped: list[LogEntry]) -> None:
        """Remember the writes a burst can begin with, and a few reports each."""
        for entry in dropped:
            latest = self.pushed_out[-REPORTS_REMEMBERED:]
            if (
                entry.event is WriteEvent.REPORTED
                and len(latest) == REPORTS_REMEMBERED
                and all(kept.event is WriteEvent.REPORTED for kept in latest)
            ):
                continue
            self.pushed_out.append(entry)
        writes = [
            index
            for index, entry in enumerate(self.pushed_out)
            if entry.event is not WriteEvent.REPORTED
        ]
        most = BURST_BEGINS_AT + ENTRIES_BEFORE_BURST
        if len(writes) > most:
            del self.pushed_out[: writes[-most]]

    def watch_for_burst(self, now: datetime) -> None:
        """Keep the window a burst begins in, and the entries before it.

        The writes of the window need not all belong to the loop: ordinary
        ones can precede it, so the whole window is kept.
        """
        window_start = now - BURST_WINDOW
        remembered = sorted(
            [*self.pushed_out, *self.entries], key=lambda entry: entry.first_at
        )
        recent = [
            index
            for index, entry in enumerate(remembered)
            if entry.event is not WriteEvent.REPORTED and entry.first_at >= window_start
        ]
        if self.in_burst:
            self.in_burst = len(recent) >= BURST_ENDS_BELOW
        elif len(recent) >= BURST_BEGINS_AT:
            self.in_burst = True
            self.burst_start = remembered[max(0, recent[0] - ENTRIES_BEFORE_BURST) :]

    def export(self, *, for_restart: bool) -> dict[str, Json]:
        """Return the channel as JSON-ready values."""
        exported: dict[str, Json] = {
            "days": {
                day: {
                    "writes": count.writes,
                    "attempts": count.attempts,
                    "failed": count.failed,
                }
                for day, count in sorted(self.days.items())
            },
            "entries": [entry.export() for entry in self.entries],
        }
        if self.burst_start:
            exported["burst_start"] = [entry.export() for entry in self.burst_start]
            exported["in_burst"] = self.in_burst
        if for_restart and self.pushed_out:
            exported["pushed_out"] = [entry.export() for entry in self.pushed_out]
        return exported


class TrvWriteLog:
    """The write log of one TRV.

    Parameters
    ----------
    on_change : Callable[[], None] | None
        Called after every change of the log, for whoever stores it.

    Attributes
    ----------
    before_write : Callable[[], None] | None
        Called before a write is logged as under way, for whoever listens
        for the report that answers it.
    """

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        """Start with no write on any channel."""
        self._channels: dict[LoggedChannel, _Channel] = {}
        self._on_change = on_change
        self.before_write: Callable[[], None] | None = None

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def begin(
        self, channel: LoggedChannel, value: LoggedValue, now: datetime
    ) -> LogEntry:
        """Log a write that is about to go out.

        The entry exists before the write does, because the TRV can report
        the value while the service call is still under way. Close it with
        :meth:`finish`, or with :meth:`discard` when nothing went out.
        """
        if self.before_write is not None:
            self.before_write()
        entry = LogEntry(_storable(value), WriteEvent.PENDING, now, now)
        self._channels.setdefault(channel, _Channel()).entries.append(entry)
        return entry

    def finish(
        self,
        channel: LoggedChannel,
        entry: LogEntry,
        event: WriteEvent,
        *,
        error: str | None = None,
    ) -> None:
        """Log how a write begun with :meth:`begin` ended, and count it.

        The writer has counted its attempts on ``entry`` by then. A write
        taken back by :meth:`nothing_sent` stays out, however it ended.
        """
        if entry.sent_nothing:
            return
        entry.event = event
        entry.error = error
        log = self._channels[channel]
        count = log.days.setdefault(entry.first_at.date().isoformat(), DayCount())
        count.writes += 1
        count.attempts += entry.attempts
        count.failed += event is WriteEvent.FAILED
        if log.entries[-1] is entry:
            log.share_with_previous()
        log.watch_for_burst(entry.first_at)
        log.trim()
        self._changed()

    def discard(self, channel: LoggedChannel, entry: LogEntry) -> None:
        """Take back a write begun with :meth:`begin` that never went out."""
        entries = self._channels[channel].entries
        entries[:] = [kept for kept in entries if kept is not entry]

    def decline(self, channel: LoggedChannel, entry: LogEntry) -> None:
        """Close a write whose writer answered that it did not take the value.

        One that named its command first got as far as sending it, so the
        TRV refused it or took it only in part. Any other sent nothing.
        """
        if entry.commanded:
            self.finish(channel, entry, WriteEvent.FAILED)
        else:
            self.discard(channel, entry)

    def _under_way(self, channel: LoggedChannel) -> LogEntry | None:
        log = self._channels.get(channel)
        write = None if log is None else log.last_write()
        if write is None or write.event is not WriteEvent.PENDING:
            return None
        return write

    def nothing_sent(self, channel: LoggedChannel) -> None:
        """Take back the write under way, which sends no command itself.

        For an adapter or a quirk that answers a write as handled because
        the TRV needs no command for it, or that logs the commands it sends
        for it as writes of their own.
        """
        write = self._under_way(channel)
        if write is not None:
            write.sent_nothing = True
            self.discard(channel, write)

    def went_out_as(self, channel: LoggedChannel, value: LoggedValue) -> None:
        """Name the value the write under way is about to send.

        For an adapter or a quirk that sends another value than it was
        asked for, such as the nearest one the TRV offers, or that answers a
        refused command rather than raising it, see :meth:`decline`. Called
        right before the service call.
        """
        write = self._under_way(channel)
        if write is not None:
            write.value = _storable(value)
            write.commanded = True

    def last_written(self, channel: LoggedChannel) -> LoggedValue:
        """Return the value last written on ``channel``, or None without one."""
        log = self._channels.get(channel)
        write = None if log is None else log.last_write()
        return None if write is None else write.value

    def latest_written(self, channels: Iterable[LoggedChannel]) -> LoggedChannel | None:
        """Return the one of ``channels`` written last, or None without a write.

        Of two writes that started at the same moment, the channel named
        later counts as the later one.
        """
        latest: tuple[float, LoggedChannel] | None = None
        for channel in channels:
            log = self._channels.get(channel)
            write = None if log is None else log.last_write()
            if write is None:
                continue
            written_at = _instant(write.last_at)
            if latest is None or written_at >= latest[0]:
                latest = written_at, channel
        return None if latest is None else latest[1]

    def confirm(self, channel: LoggedChannel, now: datetime) -> None:
        """Log that the TRV reported the value last written on ``channel``."""
        log = self._channels.get(channel)
        write = None if log is None else log.last_write()
        if write is not None and write.confirm(now):
            self._changed()

    def note_report(
        self,
        channel: LoggedChannel,
        value: LoggedValue,
        now: datetime,
        *,
        matches: bool,
        moved: bool,
    ) -> None:
        """Log what the TRV reported for a channel that was written before.

        A report of the written value confirms the write. A report that
        moved to another value gets an entry, and so does the one with which
        the TRV comes back to the written value after that.

        Parameters
        ----------
        channel : LoggedChannel
            The channel the reported value belongs to.
        value : LoggedValue
            The value the TRV reported.
        now : datetime
            When the report arrived.
        matches : bool
            Whether the report shows the value last written.
        moved : bool
            Whether the value differs from the one the TRV reported before.
        """
        log = self._channels.get(channel)
        write = None if log is None else log.last_write()
        if log is None or write is None:
            return
        came_back = moved and log.entries[-1].event is WriteEvent.REPORTED
        confirms = matches and write.confirm(now)
        if came_back or (moved and not matches):
            log.entries.append(
                LogEntry(_storable(value), WriteEvent.REPORTED, now, now)
            )
            log.share_with_previous()
            log.trim()
        elif not confirms:
            return
        self._changed()

    def export(self, *, for_restart: bool = False) -> dict[str, Json]:
        """Return the log as JSON-ready values, keyed by channel.

        ``for_restart`` adds what only :meth:`restore` needs, the entries
        remembered for a burst that is still building up.
        """
        return {
            channel: log.export(for_restart=for_restart)
            for channel, log in self._channels.items()
            if log.entries or log.days
        }

    def restore(self, stored: Json) -> None:
        """Put an exported log in front of what was logged since.

        The stored log is untrusted: an entry or a count that cannot be read
        is left out and the rest is kept.
        """
        if not isinstance(stored, dict):
            return
        for channel in _CHANNELS:
            exported = stored.get(channel)
            if not isinstance(exported, dict):
                continue
            log = self._channels.setdefault(channel, _Channel())
            log.entries[:0] = _read_entries(exported.get("entries"))
            log.pushed_out[:0] = _read_entries(exported.get("pushed_out"))
            if not log.burst_start:
                log.burst_start = _read_entries(exported.get("burst_start"))
                log.in_burst = exported.get("in_burst") is True
            for day, count in _read_days(exported.get("days")).items():
                since = log.days.setdefault(day, DayCount())
                since.writes += count.writes
                since.attempts += count.attempts
                since.failed += count.failed
            log.trim()


def _storable(value: LoggedValue) -> LoggedValue:
    """Return ``value`` as JSON can hold it: a non-finite number as its text."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, StrEnum):
        return value.value
    return value


def _read_value(value: Json) -> LoggedValue:
    """Return a stored value; raises ValueError for a list or an object."""
    if value is None or isinstance(value, str | int | float):
        return value
    raise ValueError("stored value is not a scalar")


def _read_time(value: Json) -> datetime:
    """Return a stored time; raises ValueError for one that has no zone."""
    moment = datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        raise ValueError("stored time has no time zone")
    return moment


def _read_count(value: Json) -> int:
    """Return a stored tally; raises ValueError for anything else."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("stored tally is not a count")
    return value


def _read_entry(stored: dict[str, Json]) -> LogEntry:
    first_at = _read_time(stored.get("first_at"))
    confirmed_at = stored.get("confirmed_at")
    last_confirmed_at = stored.get("last_confirmed_at")
    error = stored.get("error")
    return LogEntry(
        value=_read_value(stored.get("value")),
        event=WriteEvent(str(stored.get("event"))),
        first_at=first_at,
        last_at=_read_time(stored["last_at"]) if "last_at" in stored else first_at,
        count=_read_count(stored.get("count", 1)),
        attempts=_read_count(stored.get("attempts", 0)),
        error=None if error is None else str(error),
        confirmed_at=None if confirmed_at is None else _read_time(confirmed_at),
        last_confirmed_at=(
            None if last_confirmed_at is None else _read_time(last_confirmed_at)
        ),
    )


def _read_entries(stored: Json) -> list[LogEntry]:
    entries: list[LogEntry] = []
    if not isinstance(stored, list):
        return entries
    for item in stored:
        if not isinstance(item, dict):
            continue
        try:
            entries.append(_read_entry(item))
        except ValueError:
            continue
    return entries


def _read_days(stored: Json) -> dict[str, DayCount]:
    days: dict[str, DayCount] = {}
    if not isinstance(stored, dict):
        return days
    for day, count in stored.items():
        if not isinstance(count, dict):
            continue
        try:
            days[datetime.fromisoformat(day).date().isoformat()] = DayCount(
                writes=_read_count(count.get("writes")),
                attempts=_read_count(count.get("attempts")),
                failed=_read_count(count.get("failed")),
            )
        except ValueError:
            continue
    return days
