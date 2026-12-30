"""A download that gives no answer says why, and is never a pass."""

import pytest

from tests.device_test_download import (
    RECORD_MARK,
    TRV,
    TYPED_IN,
    Download,
    Judged,
    at,
    channel_log,
    judge,
    sound_download,
    trv_facts,
    write,
)

SECOND_TRV = "climate.study_trv_window"


def assert_undecided(judged: Judged, reason: str) -> None:
    """Hold a run against the one result it may have, and its reason."""
    assert judged.exit_code == 3
    assert "Result: cannot be judged" in judged.output.splitlines()
    assert reason in judged.output
    assert RECORD_MARK not in judged.output


def with_version(version: str) -> Download:
    download = sound_download()
    download["data"]["versions"]["better_thermostat"] = version
    return download


@pytest.mark.parametrize("version", ["2.0.1", "1.9.4", "2.0.0-Beta2", "0.0.0"])
def test_a_version_before_the_write_log_cannot_be_judged(tmp_path, version):
    assert_undecided(
        judge(tmp_path, with_version(version)),
        f"Better Thermostat {version} is too old: a device test needs 2.1.0 or newer",
    )


@pytest.mark.parametrize("version", ["2.1.0-dev", "2.1.0-Beta1", "2.1.0", "2.10.0"])
def test_a_version_from_2_1_0_on_is_judged(tmp_path, version):
    """A pre-release of 2.1.0 counts as 2.1.0."""
    assert judge(tmp_path, with_version(version)).exit_code == 0


def test_a_download_without_a_write_log_cannot_be_judged(tmp_path):
    download = sound_download()
    del download["data"]["write_log"]
    assert_undecided(judge(tmp_path, download), "The download has no write log")


def test_a_trv_without_a_write_log_cannot_be_judged(tmp_path):
    download = sound_download()
    download["data"]["write_log"] = {}
    assert_undecided(
        judge(tmp_path, download), f"The download has no write log of {TRV}"
    )


def test_a_regulating_channel_without_a_write_cannot_be_judged(tmp_path):
    """The TRV was switched to another calibration type only before the download."""
    download = sound_download()
    download["data"]["thermostat"][TRV] = trv_facts("local_calibration_based")
    assert_undecided(
        judge(tmp_path, download), "The write log holds no write of the offset"
    )


def test_fewer_than_seven_calendar_days_cannot_be_judged(tmp_path):
    download = sound_download()
    counted = channel_log(download)["days"]
    for day in ("2026-12-11", "2026-12-12"):
        del counted[day]

    judged = judge(tmp_path, download)

    assert_undecided(judged, "- Length: ")
    assert judged.row("Length") == "Length 6 days at least 7 days cannot be judged"


def test_a_day_without_a_write_does_not_break_the_seven_days(tmp_path):
    """The length runs from the first to the last recorded day on any channel."""
    download = sound_download()
    counted = channel_log(download)["days"]
    for day in ("2026-12-07", "2026-12-11", "2026-12-12"):
        del counted[day]
    download["data"]["write_log"][TRV]["hvac_mode"]["days"] = {
        "2026-12-05": {"writes": 1, "attempts": 1, "failed": 0},
        "2026-12-11": {"writes": 1, "attempts": 1, "failed": 0},
    }

    judged = judge(tmp_path, download)

    assert judged.row("Length") == "Length 7 days at least 7 days passed"
    assert judged.exit_code == 0


def test_a_channel_that_is_never_confirmed_cannot_be_judged(tmp_path):
    download = sound_download("direct_valve_based", "valve adapter")
    for entry in channel_log(download, "valve adapter")["entries"]:
        entry.pop("confirmed_at", None)

    judged = judge(tmp_path, download)

    assert_undecided(judged, "- Confirmed writes: the TRV never confirmed a write")
    assert judged.row("Confirmed writes") == (
        "Confirmed writes 0 % at least 90 % cannot be judged"
    )


@pytest.mark.parametrize(
    ("typed_in", "reason"),
    [
        pytest.param(
            {"--disconnected-until": "2026-12-09 14:09"},
            "the disconnection lasted less than 10 minutes",
            id="too-short",
        ),
        pytest.param(
            {"--disconnected-until": "2026-12-09 13:00"},
            "the disconnection lasted less than 10 minutes",
            id="ends-before-it-starts",
        ),
        pytest.param(
            {"--disconnected-from": "2026-12-04 23:50"},
            "the disconnection lies outside the recorded days",
            id="before-the-log",
        ),
        pytest.param(
            {
                "--disconnected-from": "2026-12-12 23:30",
                "--disconnected-until": "2026-12-13 00:10",
            },
            "the disconnection lies outside the recorded days",
            id="after-the-log",
        ),
        pytest.param(
            {
                "--disconnected-from": "2026-12-12 19:00",
                "--disconnected-until": "2026-12-12 19:30",
            },
            "no write of the setpoint follows the disconnection",
            id="nothing-written-since",
        ),
    ],
)
def test_a_disconnection_that_shows_nothing_cannot_be_judged(
    tmp_path, typed_in, reason
):
    judged = judge(tmp_path, sound_download(), typed_in)

    assert_undecided(judged, f"- Recovery: {reason}")
    assert judged.row("Recovery") == "Recovery unknown yes cannot be judged"


def test_a_disconnection_of_ten_minutes_is_enough(tmp_path):
    typed_in = {"--disconnected-until": "2026-12-09 14:10"}
    assert judge(tmp_path, sound_download(), typed_in).exit_code == 0


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param("2026-12-04 23:30", "2026-12-05 00:30", id="local"),
        pytest.param("2026-12-04T22:30+00:00", "2026-12-04T23:30+00:00", id="utc"),
    ],
)
def test_the_days_of_the_disconnection_are_those_of_the_home(tmp_path, start, end):
    """It began on 4 December at home, one day before the first recorded one."""
    typed_in = {"--disconnected-from": start, "--disconnected-until": end}
    assert_undecided(
        judge(tmp_path, sound_download(), typed_in), "outside the recorded days"
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param("2026-12-05 00:00", "2026-12-05 00:30", id="local"),
        pytest.param("2026-12-04T23:00+00:00", "2026-12-04T23:30+00:00", id="utc"),
    ],
)
def test_a_typed_offset_names_the_same_moment(tmp_path, start, end):
    typed_in = {"--disconnected-from": start, "--disconnected-until": end}
    assert judge(tmp_path, sound_download(), typed_in).exit_code == 0


BEFORE = [
    write(18 + day % 2, at(day, hour), at(day, hour, 1))
    for day in range(5, 10)
    for hour in range(6, 10)
]
"""Twenty confirmed writes before the disconnection; the last one is 19."""


@pytest.mark.parametrize(
    ("since", "row"),
    [
        pytest.param(
            [write(21, at(9, 15), at(9, 15, 1))], "yes yes passed", id="confirmed"
        ),
        pytest.param(
            [write(21, at(9, 15))], "no yes failed", id="another-value-unconfirmed"
        ),
        pytest.param(
            [write(21, at(9, 14, 10), last_at=at(9, 15), count=2)],
            "no yes failed",
            id="first-sent-while-the-trv-was-away",
        ),
        pytest.param(
            [write(21, at(9, 14, 10), at(9, 14, 40))],
            "unknown yes cannot be judged",
            id="confirmed-but-sent-while-the-trv-was-away",
        ),
        pytest.param(
            [write(19, at(9, 15))],
            "unknown yes cannot be judged",
            id="only-the-value-it-held",
        ),
        pytest.param(
            [write(19, at(9, 15)), write(21, at(9, 16))],
            "no yes failed",
            id="held-value-then-another",
        ),
        pytest.param([], "unknown yes cannot be judged", id="nothing-written"),
    ],
)
def test_recovery_needs_a_confirmed_write_after_the_disconnection(tmp_path, since, row):
    download = sound_download()
    channel_log(download)["entries"] = [*BEFORE, *since]

    assert judge(tmp_path, download).row("Recovery") == f"Recovery {row}"


@pytest.mark.parametrize(
    ("confirmations", "row"),
    [
        pytest.param(
            {"last_confirmed_at": at(9, 15, 1)}, "yes yes passed", id="confirmed-again"
        ),
        pytest.param({}, "unknown yes cannot be judged", id="not-confirmed-again"),
        pytest.param(
            {"last_confirmed_at": at(9, 13)},
            "unknown yes cannot be judged",
            id="confirmed-again-before",
        ),
    ],
)
def test_a_value_sent_again_shows_recovery_by_its_last_confirmation(
    tmp_path, confirmations, row
):
    """Equal writes share an entry, which keeps the time of its first confirmation."""
    run = write(19, at(9, 12), at(9, 12, 1), last_at=at(9, 15), count=3)
    download = sound_download()
    channel_log(download)["entries"] = [*BEFORE[:-4], run | confirmations]

    assert judge(tmp_path, download).row("Recovery") == f"Recovery {row}"


def test_the_reason_for_an_unknown_recovery_names_the_equal_value(tmp_path):
    download = sound_download()
    channel_log(download)["entries"] = [*BEFORE, write(19, at(9, 15))]

    assert_undecided(
        judge(tmp_path, download),
        "- Recovery: since the disconnection the TRV was only sent the setpoint it"
        " already held",
    )


@pytest.mark.parametrize("value", [19, 22])
def test_a_value_the_trv_may_have_held_is_no_failure(tmp_path, value):
    """It confirmed 19 and was sent 22 before it left: it may hold either."""
    download = sound_download()
    channel_log(download)["entries"] = [
        *BEFORE,
        write(22, at(9, 10)),
        write(value, at(9, 15)),
    ]

    assert judge(tmp_path, download).row("Recovery") == (
        "Recovery unknown yes cannot be judged"
    )


def test_a_log_that_starts_after_the_disconnection_does_not_tell_the_recovery(tmp_path):
    """A busy channel keeps its last 100 entries, which can be a day or less."""
    download = sound_download()
    channel_log(download)["entries"] = [
        write(19, at(9, 14, 10), at(9, 14, 20)),
        write(21, at(9, 15)),
    ]

    assert_undecided(
        judge(tmp_path, download),
        "- Recovery: the write log no longer holds a write from before the"
        " disconnection",
    )


def room_of_two() -> Download:
    download = sound_download()
    data = download["data"]
    data["thermostat"][SECOND_TRV] = trv_facts() | {"model": "TRVZB"}
    data["trv_status"]["trvs"][SECOND_TRV] = {"status": "offline"}
    data["write_log"][SECOND_TRV] = {}
    return download


def test_a_room_with_several_trvs_needs_the_choice_of_one(tmp_path):
    judged = judge(tmp_path, room_of_two())

    assert_undecided(judged, "Name one of them with --trv")
    assert f"{TRV} (SPZB0001), {SECOND_TRV} (TRVZB)" in judged.output


def test_a_trv_the_room_does_not_have_is_refused_with_the_list(tmp_path):
    judged = judge(tmp_path, room_of_two(), {"--trv": "climate.attic"})

    assert_undecided(judged, "climate.attic")
    assert f"{TRV} (SPZB0001), {SECOND_TRV} (TRVZB)" in judged.output


def test_the_chosen_trv_alone_is_judged(tmp_path):
    judged = judge(tmp_path, room_of_two(), {"--trv": TRV})

    assert judged.exit_code == 0
    assert TRV in judged.output
    assert SECOND_TRV not in judged.output


def showing(firmware: object) -> Download:
    download = sound_download()
    download["data"]["thermostat"][TRV]["device"]["sw_version"] = firmware
    return download


def test_the_version_of_zigbee2mqtt_needs_a_firmware_typed_in(tmp_path, capsys):
    """Home Assistant shows it as the firmware of some TRVs."""
    download = showing("Zigbee2MQTT 2.14.4")

    with pytest.raises(SystemExit) as usage:
        judge(tmp_path, download, {"--firmware": None})
    assert usage.value.code == 2
    assert "--firmware" in capsys.readouterr().err

    assert_undecided(
        judge(tmp_path, download, {"--firmware": "Zigbee2MQTT 2.14.4"}),
        "Zigbee2MQTT 2.14.4 is the version of Zigbee2MQTT and not the firmware",
    )

    judged = judge(tmp_path, download)
    assert judged.exit_code == 0
    record = judged.record()
    assert isinstance(record, dict)
    assert record["firmware"] == TYPED_IN["--firmware"]
    assert (
        "Firmware: 22190930, as typed in. The download shows the version of"
        " Zigbee2MQTT in its place: Zigbee2MQTT 2.14.4"
    ) in judged.output.splitlines()


def test_a_download_that_shows_another_firmware_says_so(tmp_path):
    judged = judge(tmp_path, showing("18181120"))

    assert judged.exit_code == 0
    assert (
        "Firmware: 22190930, as typed in. The download shows another one: 18181120"
        in judged.output.splitlines()
    )


@pytest.mark.parametrize("shown", [None, 7, "", "22190930"])
def test_no_or_the_same_firmware_in_the_download_is_no_difference(tmp_path, shown):
    judged = judge(tmp_path, showing(shown))

    assert judged.exit_code == 0
    assert "Firmware: 22190930, as typed in" in judged.output.splitlines()


def test_an_integration_the_device_list_does_not_know_cannot_be_judged(tmp_path):
    download = sound_download()
    download["data"]["thermostat"][TRV]["bt_integration"] = "generic_thermostat"
    assert_undecided(
        judge(tmp_path, download),
        "The device list knows no integration generic_thermostat",
    )
