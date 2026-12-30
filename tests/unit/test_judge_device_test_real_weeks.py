"""Weeks a tester really has, read from what the write log itself exports."""

from collections.abc import Sequence
from datetime import datetime, timedelta

import pytest

from custom_components.better_thermostat.core.write_log import (
    LoggedChannel,
    TrvWriteLog,
    WriteEvent,
)
from tests.device_test_download import (
    HOME_ZONE,
    RECORD_MARK,
    TRV,
    Download,
    at,
    channel_log,
    judge,
    sound_download,
    write,
)

FIRST_DAY = datetime(2026, 12, 5, 6, 0, tzinfo=HOME_ZONE)
ANSWER = timedelta(seconds=5)


def _log(
    log: TrvWriteLog,
    channel: LoggedChannel,
    moments: Sequence[datetime],
    event: WriteEvent = WriteEvent.SENT,
    *,
    confirmed: bool = True,
) -> None:
    for index, moment in enumerate(moments):
        entry = log.begin(channel, 18 + index % 7, moment)
        if confirmed:
            log.confirm(channel, moment + ANSWER)
        log.finish(channel, entry, event)


def _download_of(log: TrvWriteLog, calibration: str = "target_temp_based") -> Download:
    download = sound_download(calibration)
    download["data"]["write_log"][TRV] = log.export()
    return download


def _four_writes_a_day() -> list[datetime]:
    return [FIRST_DAY + index * timedelta(hours=6) for index in range(30)]


def test_a_calibration_type_of_a_few_hours_cannot_be_judged(tmp_path):
    """The setpoint was written all week, the valve since this morning."""
    log = TrvWriteLog()
    _log(log, "temperature", _four_writes_a_day())
    today = datetime(2026, 12, 12, 8, 0, tzinfo=HOME_ZONE)
    _log(log, "valve adapter", [today + index * ANSWER * 60 for index in range(12)])

    judged = judge(tmp_path, _download_of(log, "direct_valve_based"))

    assert judged.exit_code == 3
    assert judged.row("Length") == "Length 1 days at least 7 days cannot be judged"
    assert judged.row("Recovery") == "Recovery unknown yes cannot be judged"
    assert RECORD_MARK not in judged.output


def test_another_channel_can_end_the_week_of_a_quiet_one(tmp_path):
    """An offset that fits is not written again, while the setpoint still is."""
    log = TrvWriteLog()
    _log(log, "offset", _four_writes_a_day()[:22])
    _log(log, "temperature", _four_writes_a_day())

    judged = judge(tmp_path, _download_of(log, "local_calibration_based"))

    assert judged.row("Length") == "Length 8 days at least 7 days passed"
    assert judged.exit_code == 0


@pytest.mark.parametrize("event", [WriteEvent.FAILED, WriteEvent.SENT])
def test_writes_into_the_disconnection_do_not_count_against_the_trv(tmp_path, event):
    """The test asks for the disconnection, so nobody can answer in that time."""
    log = TrvWriteLog()
    gone = datetime(2026, 12, 9, 14, 0, tzinfo=HOME_ZONE)
    writes = _four_writes_a_day()
    _log(log, "temperature", [moment for moment in writes if moment < gone])
    unanswered = [gone + minutes * timedelta(minutes=1) for minutes in range(1, 29, 4)]
    _log(log, "temperature", unanswered, event, confirmed=False)
    _log(log, "temperature", [moment for moment in writes if moment > gone])

    judged = judge(tmp_path, _download_of(log))

    assert judged.exit_code == 0
    assert judged.row("Confirmed writes").startswith("Confirmed writes 100 %")
    assert judged.row("Failed writes").startswith("Failed writes 0 %")
    assert "Left out: 7 entries sent during the disconnection" in judged.output


def test_failures_on_the_other_days_still_count(tmp_path):
    log = TrvWriteLog()
    writes = _four_writes_a_day()
    _log(log, "temperature", writes[:4])
    _log(log, "temperature", writes[4:7], WriteEvent.FAILED, confirmed=False)
    _log(log, "temperature", writes[7:])

    judged = judge(tmp_path, _download_of(log))

    assert judged.exit_code == 1
    assert judged.row("Confirmed writes").endswith("passed")
    assert judged.row("Failed writes").endswith("failed")


def test_a_disconnection_over_every_write_cannot_be_judged(tmp_path):
    judged = judge(
        tmp_path,
        sound_download(),
        {
            "--disconnected-from": "2026-12-05 00:00",
            "--disconnected-until": "2026-12-12 23:59",
        },
    )

    assert judged.exit_code == 3
    assert "every write lies in the disconnection" in judged.output


def test_the_share_says_how_far_back_the_log_reaches(tmp_path):
    """A TRV that is written often fills the 100 kept entries within a day."""
    log = TrvWriteLog()
    often = [FIRST_DAY + index * timedelta(minutes=15) for index in range(700)]
    _log(log, "temperature", often)

    judged = judge(tmp_path, _download_of(log))

    oldest = often[-100]
    assert f"The oldest is from {oldest}." in judged.output


@pytest.mark.parametrize("event", ["failed", "cancelled", "pending"])
@pytest.mark.parametrize(("confirmed", "share"), [(True, "94.1 %"), (False, "88.2 %")])
def test_an_ended_write_counts_and_a_pending_one_only_when_it_was_answered(
    tmp_path, event, confirmed, share
):
    """A TRV can take a write whose service call failed or was cancelled."""
    download = sound_download()
    answered = at(12, 20, 1) if confirmed else None
    channel_log(download)["entries"].append(
        write(7, at(12, 20), answered) | {"event": event}
    )
    if event == "pending" and not confirmed:
        share = "93.7 %"

    judged = judge(tmp_path, download)

    assert judged.row("Confirmed writes").startswith(f"Confirmed writes {share}")
