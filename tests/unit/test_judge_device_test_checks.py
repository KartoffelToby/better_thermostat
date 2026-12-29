"""Which check decides a device test, and when nothing can be decided."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from custom_components.better_thermostat.core.write_log import TrvWriteLog, WriteEvent
from scripts.judge_device_test import NoLimit
from tests.device_test_download import (
    HOME_ZONE,
    LIMITS,
    NO_LIMITS,
    RECORD_MARK,
    TRV,
    WRITES_PER_DAY,
    Download,
    Judged,
    at,
    channel_log,
    days,
    judge,
    sound_download,
    sound_writes,
    write,
)

VERDICTS = ("cannot be judged", "passed", "failed")
CHECKS = (
    "Length",
    "Confirmed writes",
    "Failed writes",
    "Writes per day",
    "Recovery",
    "Status",
)


def verdicts(judged: Judged) -> dict[str, str]:
    """Return the result of each check in the table."""
    return {
        check: next(
            verdict for verdict in VERDICTS if judged.row(check).endswith(verdict)
        )
        for check in CHECKS
    }


def all_but(check: str, verdict: str) -> dict[str, str]:
    """Return the results when one check alone does not pass."""
    return dict.fromkeys(CHECKS, "passed") | {check: verdict}


def unconfirm(count: int) -> Callable[[Download], None]:
    """Leave the first writes without the report of the TRV."""

    def change(download: Download) -> None:
        for entry in channel_log(download)["entries"][:count]:
            entry.pop("confirmed_at", None)

    return change


def fail_writes(download: Download) -> None:
    channel_log(download)["days"]["2026-12-07"]["failed"] = 5


def write_often(download: Download) -> None:
    channel_log(download)["days"]["2026-12-07"]["writes"] = 41


def never_recover(download: Download) -> None:
    before = [
        write(18 + index % 7, at(5 + index // 4, 6 + index % 4), at(5 + index // 4, 11))
        for index in range(16)
    ]
    channel_log(download)["entries"] = [*before, write(25, at(9, 15))]


def set_status(status: str) -> Callable[[Download], None]:
    """Let the TRV be in another state at the time of the download."""

    def change(download: Download) -> None:
        download["data"]["trv_status"]["trvs"][TRV]["status"] = status

    return change


@pytest.mark.parametrize(
    ("change", "check", "row"),
    [
        pytest.param(
            unconfirm(3),
            "Confirmed writes",
            "Confirmed writes 81.2 % at least 90 % failed",
            id="confirmed-writes",
        ),
        pytest.param(
            fail_writes,
            "Failed writes",
            "Failed writes 8.4 % at most 5 % failed",
            id="failed-writes",
        ),
        pytest.param(
            write_often,
            "Writes per day",
            "Writes per day 41 at most 40 failed",
            id="writes-per-day",
        ),
        pytest.param(
            never_recover, "Recovery", "Recovery no yes failed", id="recovery"
        ),
        pytest.param(
            set_status("valve_refused"),
            "Status",
            "Status valve_refused ok failed",
            id="status",
        ),
    ],
)
def test_one_value_beyond_its_limit_fails_the_test_and_is_named(
    tmp_path, change, check, row
):
    download = sound_download()
    change(download)

    judged = judge(tmp_path, download)

    assert judged.exit_code == 1
    assert judged.row(check) == row
    assert verdicts(judged) == all_but(check, "failed")
    assert "Result: failed" in judged.output.splitlines()
    assert RECORD_MARK not in judged.output


def test_a_value_on_its_limit_passes(tmp_path):
    limits = replace(LIMITS, min_confirmed_writes_percent=93.75, max_writes_per_day=12)

    assert judge(tmp_path, sound_download(), limits=limits).exit_code == 0


def test_the_raw_share_is_judged_and_never_shown_as_better_than_it_is(tmp_path):
    """15 of 16 writes are 93.75 %, which rounds up to a limit of 93.8 %."""
    limits = replace(LIMITS, min_confirmed_writes_percent=93.8)

    judged = judge(tmp_path, sound_download(), limits=limits)

    assert judged.row("Confirmed writes") == (
        "Confirmed writes 93.7 % at least 93.8 % failed"
    )


def test_without_limits_all_values_are_shown_and_nothing_is_decided(tmp_path):
    judged = judge(tmp_path, sound_download(), limits=NO_LIMITS)

    assert judged.exit_code == 3
    assert "Result: cannot be judged" in judged.output.splitlines()
    assert judged.row("Length") == "Length 8 days at least 7 days passed"
    assert judged.row("Confirmed writes") == (
        "Confirmed writes 93.7 % not set cannot be judged"
    )
    assert judged.row("Failed writes") == "Failed writes 1.4 % not set cannot be judged"
    assert judged.row("Writes per day") == "Writes per day 12 not set cannot be judged"
    assert judged.row("Recovery") == "Recovery yes yes passed"
    assert judged.row("Status") == "Status ok ok passed"
    assert "- Writes per day: no limit is set" in judged.output.splitlines()
    assert RECORD_MARK not in judged.output


@pytest.mark.parametrize(
    "missing",
    ["min_confirmed_writes_percent", "max_failed_writes_percent", "max_writes_per_day"],
)
def test_one_forgotten_limit_keeps_the_test_from_passing(tmp_path, missing):
    limits = replace(LIMITS, **{missing: NoLimit.NOT_SET})

    judged = judge(tmp_path, sound_download(), limits=limits)

    assert judged.exit_code == 3
    assert RECORD_MARK not in judged.output


@pytest.mark.parametrize(
    ("calibration", "channel", "named"),
    [
        ("target_temp_based", "temperature", "Target Temperature Based"),
        ("local_calibration_based", "offset", "Offset Based"),
        ("direct_valve_based", "valve override", "Direct Valve Based"),
        ("direct_valve_based", "valve adapter", "Direct Valve Based"),
    ],
)
def test_the_calibration_type_names_the_regulating_channel(
    tmp_path, calibration, channel, named
):
    """The other channels write more often and confirm nothing here."""
    download = sound_download(calibration, channel)
    valve = {"valve override", "valve adapter"}
    regulating = valve if channel in valve else {channel}
    for other in {"temperature", "offset", *valve} - regulating:
        download["data"]["write_log"][TRV][other] = {
            "days": days([60] * 8),
            "entries": [write(5, at(6, 1))],
        }

    judged = judge(tmp_path, download)

    assert judged.exit_code == 0
    assert judged.row("Confirmed writes").startswith("Confirmed writes 93.7 %")
    assert judged.row("Writes per day").startswith("Writes per day 12 ")
    assert named in judged.output


def test_both_valve_channels_count_as_one(tmp_path):
    """A quirk that fails leaves its write on one channel, the adapter on the other."""
    download = sound_download("direct_valve_based", "valve adapter")
    writes = sound_writes()
    logs = download["data"]["write_log"][TRV]
    logs["valve adapter"] = {"days": days(WRITES_PER_DAY), "entries": writes[8:]}
    logs["valve override"] = {
        "days": days(WRITES_PER_DAY),
        "entries": [*writes[:4], write(40, at(8, 20)) | {"event": "failed"}],
    }

    judged = judge(
        tmp_path, download, limits=replace(LIMITS, min_confirmed_writes_percent=80)
    )

    assert judged.row("Confirmed writes").startswith("Confirmed writes 84.6 %")
    assert judged.row("Writes per day").startswith("Writes per day 24 ")


def test_reports_and_the_start_of_a_burst_are_no_writes(tmp_path):
    download = sound_download()
    log = channel_log(download)
    log["entries"].append(write(7, at(12, 20)) | {"event": "reported"})
    log["burst_start"] = [write(5, at(6, index)) for index in range(10)]
    log["in_burst"] = False

    assert (
        judge(tmp_path, download)
        .row("Confirmed writes")
        .startswith("Confirmed writes 93.7 %")
    )


def test_a_write_that_is_still_under_way_is_not_counted(tmp_path):
    download = sound_download()
    channel_log(download)["entries"].append(write(7, at(12, 20)) | {"event": "pending"})

    assert (
        judge(tmp_path, download)
        .row("Confirmed writes")
        .startswith("Confirmed writes 93.7 %")
    )


def test_a_run_of_equal_writes_is_read_the_way_the_write_log_exports_it(tmp_path):
    """The TRV took the same value again after it came back, and nothing else."""
    log = TrvWriteLog()
    moments = [
        datetime(2026, 12, day, hour, tzinfo=HOME_ZONE)
        for day, hour in ((5, 6), (9, 12), (9, 15), (12, 6))
    ]
    for moment in moments:
        logged = log.begin("temperature", 21, moment)
        log.confirm("temperature", moment + timedelta(seconds=5))
        log.finish("temperature", logged, WriteEvent.SENT)
    download = sound_download()
    download["data"]["write_log"][TRV] = log.export()

    judged = judge(tmp_path, download)

    assert judged.exit_code == 0
    assert judged.row("Recovery") == "Recovery yes yes passed"
    assert judged.row("Length") == "Length 8 days at least 7 days passed"
    assert "share of the 1 entries" in judged.output
    assert "They stand for 4 writes." in judged.output
