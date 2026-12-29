"""What the script says around its table, and what it takes from the command line."""

from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from scripts.judge_device_test import EXIT_CODES
from tests.device_test_download import (
    TRV,
    TYPED_IN,
    Download,
    Judged,
    at,
    channel_log,
    command,
    judge,
    sound_download,
    write,
)

REPOSITORY = Path(__file__).resolve().parents[2]
PRINTED_RECORD = REPOSITORY / "website/tests/fixtures/printed-record.yaml"


def lines(judged: Judged) -> list[str]:
    return judged.output.splitlines()


def test_the_tested_trv_is_named_with_what_the_device_list_needs(tmp_path):
    assert f"TRV: {TRV}, model SPZB0001 under Zigbee2MQTT" in lines(
        judge(tmp_path, sound_download())
    )


def test_the_share_says_what_it_counts(tmp_path):
    """The log holds entries, and an entry stands for a run of equal writes."""
    download = sound_download()
    channel_log(download)["entries"][5] |= {"count": 4}

    assert (
        "Confirmed writes is the share of the 16 entries the write log still holds."
        " They stand for 19 writes."
        " The oldest is from 2026-12-05 06:00:00+01:00."
    ) in lines(judge(tmp_path, download))


def test_a_write_replaced_before_the_trv_could_report_is_counted(tmp_path):
    """Only a write replaced within the time a TRV gets to report has an excuse."""
    download = sound_download()
    channel_log(download)["entries"] = [
        write(18, at(5, 6), at(5, 6, 1)),
        write(19, at(6, 6)),
        write(20, at(6, 6, 5), at(6, 6, 7)),
        write(21, at(7, 6)),
        write(22, at(7, 6, 7), at(7, 6, 8)),
        write(23, at(8, 6), at(8, 6, 1)),
        write(24, at(8, 6, 2), at(8, 6, 3)),
        write(25, at(10, 6)),
    ]

    judged = judge(tmp_path, download)

    assert judged.row("Confirmed writes").startswith("Confirmed writes 62.5 %")
    assert (
        "Unconfirmed entries: 3. Replaced within 6 minutes, before the TRV could"
        " report: 1."
    ) in lines(judged)


def test_the_wait_of_a_run_starts_with_its_last_write(tmp_path):
    download = sound_download()
    channel_log(download)["entries"] = [
        write(18, at(5, 6), at(5, 6, 1)),
        write(19, at(6, 6), last_at=at(6, 9), count=9),
        write(20, at(6, 9, 1), at(6, 9, 2)),
    ]

    assert "before the TRV could report: 1." in judge(tmp_path, download).output


def test_failed_writes_say_what_they_count(tmp_path):
    assert (
        "Failed writes is the share of all 72 writes on every channel of the TRV in"
        " the recorded days, without the day of"
        " the disconnection."
    ) in lines(judge(tmp_path, sound_download()))


def test_an_answer_during_the_disconnection_is_pointed_out(tmp_path):
    """A TRV that is off the network confirms nothing, so the noted times are off."""
    download = sound_download()
    channel_log(download)["entries"] = [
        write(18, at(5, 6), at(5, 6, 1)),
        write(19, at(9, 14, 5), at(9, 14, 6)),
        write(20, at(9, 18), at(9, 18, 1)),
    ]
    warning = (
        "The TRV confirmed a write during the noted disconnection. Check its times"
        " before you use the result."
    )

    assert warning in lines(judge(tmp_path, download))
    assert warning not in lines(judge(tmp_path, sound_download()))


VALVE_TOLERANCE = (
    "A valve write that moves the valve by less than 5 % of its range is confirmed by"
    " a report of the old position too."
)
OFFSET_TOLERANCE = (
    "An offset that moves by one step of the TRV, on deCONZ 1 K, is confirmed by a"
    " report of the old offset too."
)


@pytest.mark.parametrize(
    ("calibration", "channel", "expected"),
    [
        ("target_temp_based", "temperature", set()),
        ("local_calibration_based", "offset", {OFFSET_TOLERANCE}),
        ("direct_valve_based", "valve adapter", {VALVE_TOLERANCE}),
    ],
)
def test_the_tolerance_of_a_confirmation_is_named(
    tmp_path, calibration, channel, expected
):
    judged = judge(tmp_path, sound_download(calibration, channel))

    assert {VALVE_TOLERANCE, OFFSET_TOLERANCE} & set(lines(judged)) == expected


def test_the_days_with_a_write_on_the_regulating_channel_are_told(tmp_path):
    """An offset can rest for days, so the length counts every channel."""
    download = sound_download()
    del channel_log(download)["days"]["2026-12-08"]

    assert (
        "Recorded: 2026-12-05 to 2026-12-12, with writes of the setpoint on 7 days"
        in lines(judge(tmp_path, download))
    )


@pytest.mark.parametrize(("minute", "replaced"), [(1, 1), (10, 0)])
def test_a_failed_quirk_write_is_replaced_by_the_one_of_the_adapter(
    tmp_path, minute, replaced
):
    """They lie on two channels, and the time between them counts all the same."""
    download = sound_download("direct_valve_based", "valve adapter")
    logs = download["data"]["write_log"][TRV]
    logs["valve override"] = {
        "days": logs["valve adapter"]["days"],
        "entries": [write(40, at(6, 20)) | {"event": "failed"}],
    }
    logs["valve adapter"]["entries"] = [
        write(30, at(5, 6), at(5, 6, 1)),
        write(40, at(6, 20, minute), at(6, 20, 30)),
        write(50, at(10, 6), at(10, 6, 1)),
    ]

    assert (
        "Unconfirmed entries: 1. Replaced within 6 minutes, before the TRV could"
        f" report: {replaced}."
    ) in lines(judge(tmp_path, download))


def test_a_time_without_an_offset_takes_the_one_the_home_had_then(tmp_path):
    """The clock at home was set forward between the two writes around it."""
    download = sound_download()
    channel_log(download)["entries"] = [
        write(18, at(5, 6), at(5, 6, 1)),
        write(19, "2026-12-09T12:00:00+02:00", "2026-12-09T12:01:00+02:00"),
        write(20, "2026-12-10T12:00:00+02:00", "2026-12-10T12:01:00+02:00"),
    ]

    assert (
        "Disconnected: 2026-12-09 14:00:00+02:00 to 2026-12-09 14:30:00+02:00"
        in lines(judge(tmp_path, download))
    )


def test_the_disconnection_is_shown_as_it_was_understood(tmp_path):
    typed_in = {
        "--disconnected-from": "2026-12-09T13:00Z",
        "--disconnected-until": "2026-12-09 14:30",
    }

    assert (
        "Disconnected: 2026-12-09 14:00:00+01:00 to 2026-12-09 14:30:00+01:00"
        in lines(judge(tmp_path, sound_download(), typed_in))
    )


def with_room(download: Download, readings: list[object]) -> Download:
    download["data"]["flight_recorder"] = readings
    return download


def reading(target: object, room: object, mode: str = "heat") -> Download:
    return {
        "snapshot": {
            "hvac_mode": mode,
            "heat_target_temperature": target,
            "room_temperature": room,
        }
    }


def test_the_distance_of_the_room_from_its_target_is_told(tmp_path):
    """20.5 °C and 21.25 °C are 0.5 K and 0.25 K away from 21 °C."""
    assert (
        "Room: 0.38 K from its target on average of the last 2 control decisions"
        " (information, no check)"
    ) in lines(judge(tmp_path, sound_download()))


@pytest.mark.parametrize(
    "readings",
    [
        pytest.param([], id="none"),
        pytest.param(None, id="null"),
        pytest.param("text", id="text"),
        pytest.param([None, 3, {}, {"snapshot": []}], id="no-snapshots"),
        pytest.param([reading(21, None), reading("21", 20)], id="no-numbers"),
        pytest.param([reading(True, 20), reading(21, 10**400)], id="no-temperatures"),
        pytest.param([reading(21, 5, "off")], id="switched-off"),
    ],
)
def test_a_room_without_readings_changes_no_result(tmp_path, readings):
    judged = judge(tmp_path, with_room(sound_download(), readings))

    assert judged.exit_code == 0
    assert "Room: the distance from its target is not known" in lines(judged)


def test_a_room_far_from_its_target_changes_no_result(tmp_path):
    judged = judge(tmp_path, with_room(sound_download(), [reading(21, 5)]))

    assert judged.exit_code == 0
    assert "Room: 16 K from its target" in judged.output


def test_a_record_without_an_issue_holds_a_placeholder_and_says_so(tmp_path):
    judged = judge(tmp_path, sound_download(), {"--issue": None})

    assert judged.exit_code == 0
    record = judged.record()
    assert isinstance(record, dict)
    assert record["issue"] == "[[PLACEHOLDER: link to the issue with the download]]"
    assert (
        "Put the link to the issue with the download in place of the placeholder:"
        " the website does not build with it." in lines(judged)
    )


def test_a_record_with_an_issue_needs_nothing_more(tmp_path):
    assert "placeholder" not in judge(tmp_path, sound_download()).output.casefold()


@pytest.mark.parametrize(
    "firmware",
    [
        '9"2.1',
        "9'2.1",
        "92.1 # comment",
        "a: b, c: {d: [e]}",
        "- integration: zha",
        "!!python/object/apply:os.system [id]",
        "&a *a",
        "\\n    issue: x",
        "%YAML 1.1 ---",
        "null",
        "1.10",
        "Zigbee module: 1.1.5, MCU module: 1.0.0",
        "größer 中 😀",
        pytest.param("😀" * 80, id="longest"),
    ],
)
def test_a_typed_in_firmware_stays_one_text_of_the_record(tmp_path, firmware):
    """It is copied from the issue of a stranger into the data file."""
    judged = judge(tmp_path, sound_download(), {"--firmware": firmware})

    assert judged.exit_code == 0
    assert judged.printed_record().isascii()
    parsed = yaml.safe_load(f"tests:\n{judged.printed_record()}")
    ((record,),) = parsed.values()
    assert record["firmware"] == firmware
    assert list(record) == [
        "integration",
        "calibration_type",
        "firmware",
        "date",
        "better_thermostat_version",
        "home_assistant_version",
        "measured",
        "issue",
    ]


def test_the_website_reads_the_record_as_it_is_printed(tmp_path):
    """``website/tests/printed-record.test.ts`` loads this file with the real schema."""
    typed_in = {"--firmware": "9\"2.1\\ # '- x: {y}' &a *b !!c %d größer 😀"}

    judged = judge(tmp_path, sound_download(), typed_in)

    assert PRINTED_RECORD.read_text(encoding="utf-8") == (
        "devices:\n"
        "  - manufacturer: Acme\n"
        "    model: Cloud Head\n"
        "    model_ids: [ACME-CLOUD]\n"
        "    integrations: [mqtt]\n"
        "    tests:\n"
        f"{judged.printed_record()}"
    )


def usage_error(tmp_path, capsys, typed_in) -> str:
    """Return what the script says to an argument it does not take."""
    with pytest.raises(SystemExit) as usage:
        judge(tmp_path, sound_download(), typed_in)
    assert usage.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize(
    ("argument", "value"),
    [
        pytest.param("--firmware", " ", id="blank-firmware"),
        pytest.param("--firmware", "1\n2", id="firmware-of-two-lines"),
        pytest.param("--firmware", "1" * 81, id="firmware-too-long"),
        pytest.param("--firmware", "1\u202e2", id="firmware-that-turns-the-text"),
        pytest.param("--firmware", "1\x1b[31m", id="firmware-with-an-escape"),
        pytest.param("--disconnected-from", "2026-12-09", id="day-without-a-time"),
        pytest.param("--disconnected-from", "14:00", id="time-without-a-day"),
        pytest.param("--disconnected-until", "noon", id="time-in-words"),
        pytest.param("--disconnected-from", "0001-01-01T00:00+23:59", id="year-one"),
        pytest.param("--disconnected-until", "9999-12-31T23:59-23:59", id="year-9999"),
        pytest.param("--issue", "https://evil.example/issues/1", id="foreign-issue"),
        pytest.param("--issue", f"{TYPED_IN['--issue']}\n", id="issue-and-a-line"),
        pytest.param("--issue", f"{TYPED_IN['--issue']}#1", id="issue-with-a-comment"),
    ],
)
def test_an_argument_that_cannot_be_meant_is_a_usage_error(
    tmp_path, capsys, argument, value
):
    message = usage_error(tmp_path, capsys, {argument: value})

    assert f"argument {argument}" in message
    assert "Traceback" not in message


def test_a_firmware_is_taken_without_the_blanks_around_it(tmp_path):
    judged = judge(tmp_path, sound_download(), {"--firmware": " 92.1 "})

    record = judged.record()
    assert isinstance(record, dict)
    assert record["firmware"] == "92.1"


def run(arguments: list[str], *python: str) -> subprocess.CompletedProcess[str]:
    """Run the script as a process of its own, the way the maintainer does."""
    return subprocess.run(
        [sys.executable, *python, *arguments],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


WITH_LIMITS = (
    "import sys; from scripts.judge_device_test import Limits, main;"
    " sys.exit(main(limits=Limits(min_confirmed_writes_percent={0},"
    " max_failed_writes_percent=5, max_writes_per_day=40)))"
)


def test_the_exit_code_tells_the_three_results_apart(tmp_path):
    """The limits are handed over, because the script holds none of its own yet."""
    judge(tmp_path, sound_download())
    arguments = command(tmp_path / "download.json")

    passed = run(arguments, "-c", WITH_LIMITS.format(90))
    failed = run(arguments, "-c", WITH_LIMITS.format(99))
    undecided = run([*arguments, "--trv", "climate.attic"], "-c", WITH_LIMITS.format(9))

    assert "Result: passed" in passed.stdout
    assert "Result: failed" in failed.stdout
    assert "Result: cannot be judged" in undecided.stdout
    assert [passed.returncode, failed.returncode, undecided.returncode] == [0, 1, 3]
    assert passed.stderr == failed.stderr == undecided.stderr == ""
    assert len(set(EXIT_CODES.values()) | {2}) == 4


def test_the_documented_command_answers_a_file_that_is_no_download(tmp_path):
    file = tmp_path / "download.json"
    file.write_text("{}", encoding="utf-8")

    result = run(command(file), "-m", "scripts.judge_device_test")
    usage = run([str(file)], "-m", "scripts.judge_device_test")

    assert result.returncode == 3
    assert result.stdout.splitlines() == [
        "Result: cannot be judged",
        "- data is not an object",
    ]
    assert result.stderr == ""
    assert usage.returncode == 2


def test_the_help_says_what_a_time_without_an_offset_means(capsys):
    from scripts.judge_device_test import main

    with pytest.raises(SystemExit) as usage:
        main(["--help"])

    assert usage.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "without an offset it is the clock at the tester's home" in text


def test_the_script_writes_no_file(tmp_path):
    judge(tmp_path, sound_download())
    before = {path: path.read_bytes() for path in tmp_path.iterdir()}

    judge(tmp_path, sound_download(), {"--trv": TRV})

    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before
