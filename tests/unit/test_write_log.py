"""The write log says what went out to a TRV and what came back."""

from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

from homeassistant.components.climate import HVACMode
import pytest

from custom_components.better_thermostat.core.recorder import Json
from custom_components.better_thermostat.core.write_log import (
    BURST_BEGINS_AT,
    DAYS_KEPT,
    ENTRIES_BEFORE_BURST,
    ENTRIES_PER_CHANNEL,
    REPORTS_REMEMBERED,
    TrvWriteLog,
    WriteEvent,
)

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))


def _write(
    log,
    value,
    at=NOW,
    *,
    channel="temperature",
    event=WriteEvent.SENT,
    attempts=1,
    error=None,
):
    entry = log.begin(channel, value, at)
    entry.attempts = attempts
    log.finish(channel, entry, event, error=error)


def _report(log, value, at=NOW, *, matches=False, moved=True, channel="temperature"):
    log.note_report(channel, value, at, matches=matches, moved=moved)


def _channel(log, channel="temperature"):
    return log.export()[channel]


def _values(log, channel="temperature"):
    return [entry["value"] for entry in _channel(log, channel)["entries"]]


class TestWrites:
    def test_a_write_is_exported_with_its_outcome(self):
        log = TrvWriteLog()
        _write(log, 21.0, event=WriteEvent.FAILED, attempts=6, error="TimeoutError")
        assert _channel(log) == {
            "days": {"2026-12-22": {"writes": 1, "attempts": 6, "failed": 1}},
            "entries": [
                {
                    "event": "failed",
                    "value": 21.0,
                    "first_at": NOW.isoformat(),
                    "attempts": 6,
                    "error": "TimeoutError",
                }
            ],
        }

    def test_equal_writes_share_an_entry(self):
        """A value sent again every half hour does not fill the log."""
        log = TrvWriteLog()
        later = NOW + timedelta(minutes=30)
        _write(log, 21.0, attempts=2)
        _write(log, 21.0, later)
        (entry,) = _channel(log)["entries"]
        assert (entry["count"], entry["attempts"]) == (2, 3)
        assert entry["last_at"] == later.isoformat()
        assert _channel(log)["days"]["2026-12-22"]["writes"] == 2

    def test_another_outcome_gets_an_entry_of_its_own(self):
        log = TrvWriteLog()
        _write(log, 21.0)
        _write(log, 21.0, event=WriteEvent.CANCELLED)
        assert [e["event"] for e in _channel(log)["entries"]] == ["sent", "cancelled"]

    def test_a_write_that_ends_after_a_later_one_keeps_its_place(self):
        log = TrvWriteLog()
        first = log.begin("temperature", 21.0, NOW)
        second = log.begin("temperature", 21.0, NOW)
        log.finish("temperature", first, WriteEvent.SENT)
        assert [e["event"] for e in _channel(log)["entries"]] == ["sent", "pending"]
        log.finish("temperature", second, WriteEvent.SENT)
        assert len(_channel(log)["entries"]) == 1

    def test_a_discarded_write_leaves_no_trace(self):
        log = TrvWriteLog()
        log.discard("temperature", log.begin("temperature", 21.0, NOW))
        assert log.export() == {}

    def test_a_write_that_sent_nothing_leaves_no_trace(self):
        log = TrvWriteLog()
        entry = log.begin("hvac_mode", "heat", NOW)
        log.nothing_sent("hvac_mode")
        log.finish("hvac_mode", entry, WriteEvent.SENT)
        assert log.export() == {}

    @pytest.mark.parametrize("event", [WriteEvent.FAILED, WriteEvent.CANCELLED])
    def test_a_write_taken_back_stays_out_however_it_ends(self, event):
        """The command it sent is logged as a write of its own."""
        log = TrvWriteLog()
        outer = log.begin("valve override", 5, NOW)
        log.nothing_sent("valve override")
        _write(log, 50, channel="valve override", event=WriteEvent.CANCELLED)
        log.finish("valve override", outer, event, error="DeviceCallTimeoutError")
        channel = _channel(log, "valve override")
        assert [entry["value"] for entry in channel["entries"]] == [50]
        assert channel["days"]["2026-12-22"]["writes"] == 1

    def test_a_write_taken_back_does_not_count_towards_a_burst(self):
        log = TrvWriteLog()
        for index in range(BURST_BEGINS_AT - 2):
            _write(log, index, channel="valve override")
        log.begin("valve override", 5, NOW)
        log.nothing_sent("valve override")
        _write(log, 50, channel="valve override")
        assert "burst_start" not in _channel(log, "valve override")
        _write(log, 5, channel="valve override")
        kept = _channel(log, "valve override")["burst_start"]
        assert {entry["event"] for entry in kept} == {"sent"}

    def test_a_write_is_logged_with_the_value_commanded(self):
        log = TrvWriteLog()
        entry = log.begin("offset", 0.73, NOW)
        log.went_out_as("offset", 1.0)
        log.finish("offset", entry, WriteEvent.SENT)
        assert _values(log, "offset") == [1.0]

    @pytest.mark.parametrize("commanded", [True, False])
    def test_a_declined_write_failed_once_it_was_commanded(self, commanded):
        log = TrvWriteLog()
        entry = log.begin("valve override", 40, NOW)
        if commanded:
            log.went_out_as("valve override", 40)
        log.decline("valve override", entry)
        if not commanded:
            assert log.export() == {}
            return
        channel = _channel(log, "valve override")
        assert channel["entries"][0]["event"] == "failed"
        assert channel["days"]["2026-12-22"]["failed"] == 1

    def test_only_a_write_under_way_is_corrected(self):
        log = TrvWriteLog()
        log.went_out_as("offset", 1.0)
        log.nothing_sent("offset")
        _write(log, 0.5, channel="offset")
        log.went_out_as("offset", 1.0)
        log.nothing_sent("offset")
        assert _values(log, "offset") == [0.5]

    def test_a_busy_channel_leaves_the_others_their_entries(self):
        log = TrvWriteLog()
        _write(log, 21.0)
        for percent in range(ENTRIES_PER_CHANNEL + 20):
            _write(log, percent, channel="valve adapter")
        assert _values(log) == [21.0]
        assert len(_values(log, "valve adapter")) == ENTRIES_PER_CHANNEL
        assert _values(log, "valve adapter")[-1] == ENTRIES_PER_CHANNEL + 19

    def test_the_latest_days_are_kept(self):
        log = TrvWriteLog()
        for day in range(DAYS_KEPT + 2):
            _write(log, 21.0, NOW + timedelta(days=day))
        days = list(_channel(log)["days"])
        assert len(days) == DAYS_KEPT
        assert days[0] == "2026-12-24"

    def test_a_write_counts_for_the_local_day(self):
        """Half past midnight in Berlin is still the day before in UTC."""
        log = TrvWriteLog()
        _write(log, 21.0, NOW.replace(day=23, hour=0, minute=30))
        assert list(_channel(log)["days"]) == ["2026-12-23"]

    @pytest.mark.parametrize(
        ("value", "exported"),
        [(float("nan"), "nan"), (HVACMode.HEAT, "heat"), (None, None)],
    )
    def test_every_value_can_be_stored(self, value, exported):
        log = TrvWriteLog()
        _write(log, value)
        assert _values(log) == [exported]
        json.dumps(log.export(), allow_nan=False)


class TestReports:
    def test_the_written_value_confirms_the_write_once(self):
        log = TrvWriteLog()
        _write(log, 21.0)
        first, second = NOW + timedelta(seconds=2), NOW + timedelta(seconds=9)
        _report(log, 21.0, first, matches=True)
        _report(log, 21.0, second, matches=True, moved=False)
        (entry,) = _channel(log)["entries"]
        assert entry["confirmed_at"] == first.isoformat()

    def test_a_report_during_the_service_call_confirms_the_write(self):
        """A local device answers before its service call returns."""
        log = TrvWriteLog()
        _write(log, 20.0)
        entry = log.begin("temperature", 21.0, NOW)
        _report(log, 21.0, matches=True)
        log.finish("temperature", entry, WriteEvent.SENT)
        assert "confirmed_at" in _channel(log)["entries"][-1]

    def test_a_repeat_keeps_the_confirmation_it_got(self):
        log = TrvWriteLog()
        _write(log, 21.0)
        entry = log.begin("temperature", 21.0, NOW)
        _report(log, 21.0, matches=True)
        log.finish("temperature", entry, WriteEvent.SENT)
        (shared,) = _channel(log)["entries"]
        assert "confirmed_at" in shared

    def test_another_value_and_the_way_back_are_logged(self):
        """A wake-up setpoint stands between the writes around it."""
        log = TrvWriteLog()
        _write(log, 21.0)
        _report(log, 26.0)
        _report(log, 21.0, matches=True)
        assert [(e["event"], e["value"]) for e in _channel(log)["entries"]] == [
            ("sent", 21.0),
            ("reported", 26.0),
            ("reported", 21.0),
        ]
        assert log.last_written("temperature") == 21.0

    def test_a_write_answered_late_is_confirmed_by_the_first_match(self):
        """The echo of the write before arrives in between."""
        log = TrvWriteLog()
        _write(log, 22.0)
        _report(log, 21.0, NOW + timedelta(seconds=1))
        first = NOW + timedelta(seconds=3)
        _report(log, 22.0, first, matches=True)
        _report(log, 22.0, NOW + timedelta(minutes=20), matches=True, moved=False)
        entries = _channel(log)["entries"]
        assert entries[0]["confirmed_at"] == first.isoformat()
        assert [entry["event"] for entry in entries] == ["sent", "reported", "reported"]

    def test_reports_never_push_out_the_write_they_are_compared_with(self):
        log = TrvWriteLog()
        _write(log, 21.0)
        for index in range(2 * ENTRIES_PER_CHANNEL):
            _report(log, 5.0 + index % 7)
        assert len(_values(log)) == ENTRIES_PER_CHANNEL
        restored = TrvWriteLog()
        restored.restore(log.export())
        assert restored.last_written("temperature") == 21.0
        assert log.last_written("temperature") == 21.0

    def test_a_report_that_moved_nothing_is_not_logged(self):
        log = TrvWriteLog()
        _write(log, 21.0)
        _report(log, 26.0, moved=False)
        assert _values(log) == [21.0]

    def test_a_channel_nobody_wrote_logs_no_report(self):
        log = TrvWriteLog()
        _report(log, 26.0)
        log.discard("temperature", log.begin("temperature", 21.0, NOW))
        _report(log, 26.0)
        assert log.export() == {}
        assert log.last_written("temperature") is None
        assert log.last_written("hvac_mode") is None


class TestBursts:
    def _loop(self, log, writes, start=NOW):
        for index in range(writes):
            _write(
                log,
                ("off", "heat")[index % 2],
                start + timedelta(seconds=40 * index),
                channel="hvac_mode",
            )

    def test_the_start_of_a_loop_outlives_the_loop(self):
        """What set a write loop off is still there hours into it."""
        log = TrvWriteLog()
        _write(log, "auto", NOW - timedelta(hours=3), channel="hvac_mode")
        self._loop(log, 4 * ENTRIES_PER_CHANNEL)
        channel = _channel(log, "hvac_mode")
        assert channel["entries"][0]["value"] != "auto"
        assert channel["burst_start"][0]["value"] == "auto"
        assert channel["burst_start"][1]["first_at"] == NOW.isoformat()
        assert len(channel["burst_start"]) == 1 + BURST_BEGINS_AT
        assert channel["in_burst"] is True

    def test_a_loop_is_kept_with_the_ordinary_writes_before_it(self):
        """A busy valve channel does not hide where the loop set in."""
        log = TrvWriteLog()
        for index in range(14):
            _write(log, index, NOW + timedelta(minutes=3 * index), channel="hvac_mode")
        loop = NOW + timedelta(minutes=42)
        self._loop(log, 2 * ENTRIES_PER_CHANNEL, loop)
        kept = [e["first_at"] for e in _channel(log, "hvac_mode")["burst_start"]]
        assert kept[0] == NOW.isoformat()
        assert loop.isoformat() in kept

    @pytest.mark.parametrize("reports", [3, 40])
    def test_reports_between_the_writes_do_not_hide_a_loop(self, reports):
        log = TrvWriteLog()
        for index in range(BURST_BEGINS_AT):
            at = NOW + timedelta(minutes=index)
            _write(log, 21.0 + index % 2, at)
            for report in range(reports):
                _report(log, 25.0 + report, at + timedelta(seconds=1 + report))
        channel = _channel(log)
        kept = channel["burst_start"]
        assert kept[0]["first_at"] == NOW.isoformat()
        assert [e["value"] for e in kept[:4]] == [21.0, 25.0, 26.0, 27.0]
        assert sum(e["event"] == "sent" for e in kept) == BURST_BEGINS_AT
        assert len(channel["entries"]) == ENTRIES_PER_CHANNEL

    def test_a_loop_is_seen_across_a_restart(self):
        """The writes the reports pushed out before it still count."""
        log = TrvWriteLog()
        for index in range(BURST_BEGINS_AT):
            if index == BURST_BEGINS_AT - 1:
                assert "pushed_out" not in _channel(log)
                stored = json.loads(json.dumps(log.export(for_restart=True)))
                log = TrvWriteLog()
                log.restore(stored)
            at = NOW + timedelta(minutes=index)
            _write(log, 21.0 + index % 2, at)
            for report in range(10):
                _report(log, 25.0 + report, at + timedelta(seconds=1 + report))
        assert _channel(log)["burst_start"][0]["first_at"] == NOW.isoformat()

    def test_what_is_remembered_for_a_burst_is_bounded(self):
        log = TrvWriteLog()
        for index in range(500):
            at = NOW + timedelta(minutes=5 * index)
            _write(log, index, at)
            for report in range(10):
                _report(log, 1000 + report, at + timedelta(seconds=report))
        remembered = log._channels["temperature"].pushed_out
        most = BURST_BEGINS_AT + ENTRIES_BEFORE_BURST
        assert len(remembered) <= most * (1 + REPORTS_REMEMBERED)

    def test_a_steady_channel_has_no_burst(self):
        log = TrvWriteLog()
        for index in range(ENTRIES_PER_CHANNEL):
            _write(log, index, NOW + timedelta(minutes=5 * index))
        assert "burst_start" not in _channel(log)

    def test_the_next_loop_replaces_the_one_that_ended(self):
        log = TrvWriteLog()
        self._loop(log, BURST_BEGINS_AT)
        _write(log, "heat", NOW + timedelta(hours=5), channel="hvac_mode")
        assert _channel(log, "hvac_mode")["in_burst"] is False
        again = NOW + timedelta(hours=8)
        self._loop(log, BURST_BEGINS_AT, again)
        kept = _channel(log, "hvac_mode")["burst_start"]
        assert kept[ENTRIES_BEFORE_BURST]["first_at"] == again.isoformat()


class TestStoring:
    def test_a_stored_log_reads_back_as_it_was(self):
        log = TrvWriteLog()
        TestBursts()._loop(log, BURST_BEGINS_AT)
        _write(log, 21.0, attempts=3)
        _write(log, 21.0, NOW + timedelta(minutes=5))
        _report(log, 21.0, matches=True)
        _write(log, 22.0, event=WriteEvent.FAILED, error="OSError")
        read_back = TrvWriteLog()
        read_back.restore(json.loads(json.dumps(log.export())))
        assert read_back.export() == log.export()

    def test_writes_since_the_start_follow_the_stored_ones(self):
        before, since = TrvWriteLog(), TrvWriteLog()
        TestBursts()._loop(before, BURST_BEGINS_AT)
        _write(before, 20.0)
        TestBursts()._loop(since, BURST_BEGINS_AT, NOW + timedelta(hours=2))
        _write(since, 21.0)
        newer_burst = _channel(since, "hvac_mode")["burst_start"]
        since.restore(before.export())
        assert _values(since) == [20.0, 21.0]
        assert _channel(since)["days"]["2026-12-22"]["writes"] == 2
        assert _channel(since, "hvac_mode")["burst_start"] == newer_burst

    @pytest.mark.parametrize("stored", [None, [], {"temperature": 3}, {"lost": {}}])
    def test_an_unreadable_log_is_no_log(self, stored):
        log = TrvWriteLog()
        log.restore(stored)
        assert log.export() == {}

    def test_what_cannot_be_read_is_left_out(self):
        good: dict[str, Json] = {
            "event": "sent",
            "value": 21.0,
            "first_at": NOW.isoformat(),
        }
        good_day: dict[str, Json] = {"writes": 1, "attempts": 1, "failed": 0}
        log = TrvWriteLog()
        log.restore(
            {
                "temperature": {
                    "entries": [
                        good,
                        "text",
                        {**good, "event": "lost"},
                        {**good, "first_at": "2026-12-22T18:00:00"},
                        {**good, "count": -1},
                        {**good, "value": [21.0]},
                        {**good, "attempts": True},
                    ],
                    "burst_start": "text",
                    "days": {
                        "2026-12-22": good_day,
                        "2026-12-21": {**good_day, "writes": "many"},
                        "2026-12-20": 4,
                        "someday": good_day,
                    },
                },
                "offset": {"entries": None, "days": None},
            }
        )
        assert log.export() == {
            "temperature": {"days": {"2026-12-22": good_day}, "entries": [good]}
        }

    def test_every_change_is_announced_to_the_store(self):
        changes = []
        log = TrvWriteLog(lambda: changes.append(None))
        _write(log, 21.0)
        _report(log, 26.0)
        assert len(changes) == 2
