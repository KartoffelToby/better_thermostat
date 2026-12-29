"""The write log orders its entries by when they happened, not by the clock.

When summer time ends, the hour from two to three happens twice. A write in its
second pass can then read earlier than one in its first, although it came later.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from custom_components.better_thermostat.core.write_log import (
    LoggedChannel,
    TrvWriteLog,
    WriteEvent,
)

BERLIN = ZoneInfo("Europe/Berlin")


def _first_pass(minute: int) -> datetime:
    return datetime(2026, 10, 25, 2, minute, tzinfo=BERLIN)


def _second_pass(minute: int) -> datetime:
    return _first_pass(minute).replace(fold=1)


def _write(log: TrvWriteLog, channel: LoggedChannel, value: int, at: datetime) -> None:
    log.finish(channel, log.begin(channel, value, at), WriteEvent.SENT)


def test_a_repeat_in_the_second_pass_is_confirmed_again():
    log = TrvWriteLog()
    _write(log, "valve adapter", 40, _first_pass(45))
    log.confirm("valve adapter", _first_pass(50))
    _write(log, "valve adapter", 40, _second_pass(20))

    log.confirm("valve adapter", _second_pass(25))

    channel = log.export()["valve adapter"]
    assert isinstance(channel, dict)
    entries = channel["entries"]
    assert isinstance(entries, list)
    (entry,) = entries
    assert isinstance(entry, dict)
    assert entry["confirmed_at"] == "2026-10-25T02:50:00+02:00"
    assert entry.get("last_confirmed_at") == "2026-10-25T02:25:00+01:00"


def test_the_channel_written_in_the_second_pass_is_the_latest():
    log = TrvWriteLog()
    _write(log, "valve adapter", 40, _first_pass(50))
    _write(log, "valve override", 30, _second_pass(10))

    latest = log.latest_written(("valve override", "valve adapter"))

    assert latest == "valve override"
