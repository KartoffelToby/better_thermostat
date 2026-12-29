"""An entry whose value was sent again names the latest confirmation too.

Equal writes share an entry, so a TRV that drops off, comes back and takes the
same value again leaves one entry. The time of its last confirmation is what
tells that TRV from one that never answered after it came back.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.core.write_log import (
    LoggedChannel,
    TrvWriteLog,
    WriteEvent,
)
from custom_components.better_thermostat.utils.write_log import RoomWriteLogs

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))
CHANNEL: LoggedChannel = "valve adapter"


def _at(minutes: int) -> datetime:
    return NOW + timedelta(minutes=minutes)


def _write(log: TrvWriteLog, at: datetime, *, confirmed: datetime | None = None):
    entry = log.begin(CHANNEL, 40, at)
    if confirmed is not None:
        log.confirm(CHANNEL, confirmed)
    log.finish(CHANNEL, entry, WriteEvent.SENT)


def _times(log: TrvWriteLog) -> tuple[object, object]:
    channel = log.export()[CHANNEL]
    assert isinstance(channel, dict)
    entries = channel["entries"]
    assert isinstance(entries, list)
    (entry,) = entries
    assert isinstance(entry, dict)
    return entry.get("confirmed_at"), entry.get("last_confirmed_at")


def test_a_report_after_a_repeat_is_the_last_confirmation():
    log = TrvWriteLog()
    _write(log, _at(0))
    log.confirm(CHANNEL, _at(1))
    _write(log, _at(60))
    log.confirm(CHANNEL, _at(61))
    _write(log, _at(120))
    log.confirm(CHANNEL, _at(121))
    assert _times(log) == (_at(1).isoformat(), _at(121).isoformat())


def test_a_report_during_the_repeat_is_the_last_confirmation():
    """A local TRV answers before the service call of the repeat returns."""
    log = TrvWriteLog()
    _write(log, _at(0), confirmed=_at(1))
    _write(log, _at(60), confirmed=_at(61))
    assert _times(log) == (_at(1).isoformat(), _at(61).isoformat())


def test_a_report_without_a_new_write_confirms_nothing_new():
    """A TRV that keeps reporting its value neither moves the time nor stores it."""
    changes = []
    log = TrvWriteLog(lambda: changes.append(None))
    _write(log, _at(0))
    log.confirm(CHANNEL, _at(1))
    stored = len(changes)
    log.confirm(CHANNEL, _at(30))
    assert _times(log) == (_at(1).isoformat(), None)
    assert len(changes) == stored


def test_a_repeat_nobody_answered_keeps_the_only_confirmation():
    log = TrvWriteLog()
    _write(log, _at(0), confirmed=_at(1))
    _write(log, _at(60))
    assert _times(log) == (_at(1).isoformat(), None)


def test_the_first_confirmation_can_belong_to_a_repeat():
    """Only one confirmation came in, so there is no later one to name."""
    log = TrvWriteLog()
    _write(log, _at(0))
    _write(log, _at(60), confirmed=_at(61))
    assert _times(log) == (_at(61).isoformat(), None)


@pytest.mark.parametrize("again", [True, False], ids=["again", "once"])
async def test_a_confirmation_is_read_by_the_next_start(hass, hass_storage, again):
    """Both times survive a restart, and so does an entry without the later one."""
    logs = RoomWriteLogs()
    log = logs.log_of("climate.trv")
    await logs.load(hass, "entry")
    _write(log, _at(0), confirmed=_at(1))
    if again:
        _write(log, _at(60), confirmed=_at(61))
    before = _times(log)
    await logs.close()

    restarted = RoomWriteLogs()
    restored = restarted.log_of("climate.trv")
    await restarted.load(hass, "entry")
    assert _times(restored) == before
    assert before == (_at(1).isoformat(), _at(61).isoformat() if again else None)

    restored.confirm(CHANNEL, dt_util.now())
    assert _times(restored) == before
    await restarted.close()


def test_the_channel_written_last_is_the_one_a_report_answers():
    """A position the quirk could not send goes out through the adapter."""
    log = TrvWriteLog()
    channels: tuple[LoggedChannel, ...] = ("valve override", "valve adapter")
    assert log.latest_written(channels) is None
    log.finish("valve override", log.begin("valve override", 40, NOW), WriteEvent.SENT)
    assert log.latest_written(channels) == "valve override"
    _write(log, _at(0))
    assert log.latest_written(channels) == "valve adapter"
    log.begin("valve override", 50, _at(1))
    assert log.latest_written(channels) == "valve override"
