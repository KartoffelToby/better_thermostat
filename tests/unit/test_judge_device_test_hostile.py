"""The download comes from a stranger: a malformed one never passes.

It is data and nothing else. It is parsed once into typed values, and what is
printed of it cannot steer the terminal.
"""

from collections.abc import Callable, Iterator
from copy import deepcopy
import json
import os
from pathlib import Path
from typing import Any

from hypothesis import assume, given, settings, strategies as st
import pytest

from tests.device_test_download import (
    RECORD_MARK,
    TRV,
    Download,
    Judged,
    at,
    channel_log,
    judge,
    judge_file,
    sound_download,
    write,
)

MIB = 1024 * 1024


def assert_refused(judged: Judged, reason: str = "") -> None:
    """Hold a run against the result of a download nobody can judge."""
    assert judged.exit_code == 3
    assert "Result: cannot be judged" in judged.output.splitlines()
    assert reason in judged.output
    assert RECORD_MARK not in judged.output


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        pytest.param(b"", "is not JSON", id="empty"),
        pytest.param(b"not json", "is not JSON", id="no-json"),
        pytest.param(b'{"data": "\xff\xfe"}', "is not UTF-8 text", id="no-utf-8"),
        pytest.param(b"[" * 200_000, "is nested too deeply", id="deep-lists"),
        pytest.param(b'{"a":' * 200_000, "is nested too deeply", id="deep-objects"),
        pytest.param(b"9" * 5_000, "is not JSON", id="endless-number"),
        pytest.param(b"[]", "the download is not an object", id="list"),
        pytest.param(b"null", "the download is not an object", id="null"),
        pytest.param(b"{}", "data is not an object", id="empty-object"),
    ],
)
def test_a_file_that_is_no_download_cannot_be_judged(tmp_path, content, reason):
    file = tmp_path / "download.json"
    file.write_bytes(content)
    assert_refused(judge_file(file), reason)


def test_a_missing_file_cannot_be_judged(tmp_path):
    assert_refused(
        judge_file(tmp_path / "gone.json"), "The download cannot be read: No such file"
    )


def test_a_directory_cannot_be_judged(tmp_path):
    assert_refused(judge_file(tmp_path), "is not a file")


def test_a_pipe_nobody_writes_to_is_not_waited_for(tmp_path):
    pipe = tmp_path / "download.json"
    os.mkfifo(pipe)
    assert_refused(judge_file(pipe), "is not a file")


@pytest.mark.parametrize("name", ["a\0b", "x" * 5_000])
def test_a_path_no_file_can_have_cannot_be_judged(name):
    assert_refused(judge_file(Path(name)), "cannot be read")


def test_a_file_above_the_size_limit_is_refused_before_it_is_read(tmp_path):
    """The file claims 8 TiB, so reading it ends at once for want of memory."""
    file = tmp_path / "download.json"
    file.touch()
    os.truncate(file, 8 * 1024 * 1024 * MIB)
    assert_refused(judge_file(file), "is larger than 10 MiB")


def test_the_size_limit_refuses_a_download_that_would_pass(tmp_path):
    file = tmp_path / "download.json"
    sound = json.dumps(sound_download()).encode()
    file.write_bytes(sound.ljust(10 * MIB))
    assert judge_file(file).exit_code == 0
    file.write_bytes(sound.ljust(10 * MIB + 1))
    assert_refused(judge_file(file), "is larger than 10 MiB")


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        pytest.param('"value": 19', '"value": NaN', "NaN", id="nan"),
        pytest.param('"value": 19', '"value": Infinity', "Infinity", id="infinity"),
        pytest.param('"value": 19', '"value": -1e999', "-1e999", id="overflow"),
        pytest.param(
            '"status": "ok"',
            '"status": "offline", "status": "ok"',
            "names status twice",
            id="double-key",
        ),
    ],
)
def test_json_that_reads_in_two_ways_is_refused(tmp_path, old, new, reason):
    """Python takes these where the JSON standard knows no answer."""
    text = json.dumps(sound_download())
    assert old in text
    file = tmp_path / "download.json"
    file.write_text(text.replace(old, new, 1), encoding="utf-8")
    assert_refused(judge_file(file), reason)


def entry(**fields: object) -> Callable[[Download], None]:
    """Change the fields of one entry of the regulating channel."""

    def change(download: Download) -> None:
        channel_log(download)["entries"][5] |= fields

    return change


def day(**fields: object) -> Callable[[Download], None]:
    """Change the counts of one day of the regulating channel."""

    def change(download: Download) -> None:
        channel_log(download)["days"]["2026-12-07"] |= fields

    return change


def extra_day(name: str) -> Callable[[Download], None]:
    """Add a day of a name of its own."""

    def change(download: Download) -> None:
        counted = {"writes": 1, "attempts": 1, "failed": 0}
        channel_log(download)["days"][name] = counted

    return change


def count_no_day(download: Download) -> None:
    channel_log(download)["days"] = {}


def reverse_entries(download: Download) -> None:
    channel_log(download)["entries"].reverse()


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(entry(first_at="2026-12-07T18:00:00"), id="time-without-zone"),
        pytest.param(entry(first_at="yesterday"), id="time-in-words"),
        pytest.param(entry(first_at=1_796_000_000), id="time-as-number"),
        pytest.param(entry(first_at=None), id="no-time"),
        pytest.param(
            entry(confirmed_at="9999-12-31T23:59:59-23:59"), id="far-in-the-future"
        ),
        pytest.param(
            entry(confirmed_at="0001-01-01T00:00:00+23:59"), id="far-in-the-past"
        ),
        pytest.param(entry(confirmed_at=at(7, 17)), id="confirmed-before-it-was-sent"),
        pytest.param(
            entry(last_confirmed_at=at(7, 18)), id="last-confirmed-before-the-first"
        ),
        pytest.param(
            entry(confirmed_at=None, last_confirmed_at=at(9, 18)),
            id="last-confirmation-alone",
        ),
        pytest.param(entry(last_at=at(7, 17)), id="ends-before-it-starts"),
        pytest.param(entry(last_at=at(8, 7)), id="reaches-into-the-next-write"),
        pytest.param(entry(value=True), id="value-is-a-boolean"),
        pytest.param(entry(value="21"), id="value-is-a-text"),
        pytest.param(entry(value=None), id="no-value"),
        pytest.param(entry(value=10**400), id="endless-value"),
        pytest.param(entry(event="done"), id="unknown-event"),
        pytest.param(entry(event=["sent"]), id="event-is-a-list"),
        pytest.param(entry(count=True), id="count-is-a-boolean"),
        pytest.param(entry(count=0), id="count-of-nothing"),
        pytest.param(entry(count=1.5), id="half-a-count"),
        pytest.param(reverse_entries, id="entries-out-of-order"),
        pytest.param(day(writes=True), id="writes-is-a-boolean"),
        pytest.param(day(writes=-10), id="negative-writes"),
        pytest.param(day(writes=0), id="a-day-without-a-write"),
        pytest.param(day(writes=10**4000), id="endless-writes"),
        pytest.param(day(writes="10"), id="writes-is-a-text"),
        pytest.param(day(failed=-1), id="negative-failures"),
        pytest.param(day(failed=11), id="more-failures-than-writes"),
        pytest.param(day(failed=None), id="no-failures"),
        pytest.param(extra_day("1970-01-01"), id="day-before-there-was-a-log"),
        pytest.param(extra_day("9999-12-31"), id="day-in-the-future"),
        pytest.param(extra_day("20261213"), id="day-in-another-form"),
        pytest.param(extra_day("someday"), id="day-in-words"),
    ],
)
def test_a_damaged_write_log_is_never_a_pass(tmp_path, change):
    download = sound_download()
    change(download)
    assert_refused(judge(tmp_path, download), f"data.write_log.{TRV}.temperature")


@pytest.mark.parametrize(
    "version",
    ["2", "2.1", "latest", "", "2.1.0\n", "٢.١.٠", "9" * 5000 + ".1.0", 2.1, None],
)
@pytest.mark.parametrize("product", ["better_thermostat", "home_assistant"])
def test_a_version_that_is_none_is_never_a_pass(tmp_path, product, version):
    download = sound_download()
    download["data"]["versions"][product] = version
    assert_refused(judge(tmp_path, download), f"data.versions.{product}")


def count_nothing_at_all(download: Download) -> None:
    count_no_day(download)
    channel_log(download, "hvac_mode")["days"] = {}


@pytest.mark.parametrize("change", [count_no_day, count_nothing_at_all])
def test_a_write_log_without_a_day_cannot_be_judged(tmp_path, change):
    download = sound_download()
    change(download)
    assert_refused(judge(tmp_path, download), "counts no day of the setpoint")


def test_a_download_without_a_trv_cannot_be_judged(tmp_path):
    download = sound_download()
    download["data"]["thermostat"] = {}
    assert_refused(judge(tmp_path, download), "The download names no TRV")


HOSTILE = "\x1b]0;owned\x07\x1b[2J\x9b31m\r\n\x00\u202epassed\u2066\u200b\ud800"


def is_plain(output: str) -> bool:
    """Return whether a terminal shows a text as it is and does nothing else."""
    return output.replace("\n", "").isascii() and output.replace("\n", "").isprintable()


def rename_trv(download: Download) -> None:
    data = download["data"]
    for trvs in (data["thermostat"], data["trv_status"]["trvs"], data["write_log"]):
        trvs[HOSTILE] = trvs.pop(TRV)


def set_fact(name: str, value: object) -> Callable[[Download], None]:
    """Change a fact about the TRV."""

    def change(download: Download) -> None:
        download["data"]["thermostat"][TRV][name] = value

    return change


def add_hostile_trv(download: Download) -> None:
    download["data"]["thermostat"][HOSTILE] = {"model": HOSTILE}


def name_hostile_channel(download: Download) -> None:
    download["data"]["write_log"][TRV][HOSTILE] = {"days": {HOSTILE: {}}}


def name_hostile_version(download: Download) -> None:
    download["data"]["versions"]["better_thermostat"] = HOSTILE


@pytest.mark.parametrize(
    "change",
    [
        rename_trv,
        add_hostile_trv,
        name_hostile_channel,
        name_hostile_version,
        set_fact("model", HOSTILE),
        set_fact("device", {"sw_version": HOSTILE}),
        set_fact("bt_integration", HOSTILE),
        set_fact("bt_config", {"calibration": HOSTILE}),
    ],
)
def test_text_of_the_download_cannot_steer_the_terminal(tmp_path, change):
    download = sound_download()
    change(download)

    judged = judge(tmp_path, download)

    assert is_plain(judged.output)
    assert "Traceback" not in judged.output


def test_text_of_the_download_is_shown_and_shortened(tmp_path):
    download = sound_download()
    set_fact("device", {"sw_version": "\x1b[31m" + "9" * MIB})(download)

    judged = judge(tmp_path, download)

    assert "The download shows another one: \\x1b[31m999" in judged.output
    assert len(judged.output) < 5_000


def test_a_room_of_a_thousand_trvs_does_not_flood_the_terminal(tmp_path):
    download = sound_download()
    trvs = {f"climate.trv_{number}": {"model": "x" * 500} for number in range(1000)}
    download["data"]["thermostat"] = trvs

    judged = judge(tmp_path, download)

    assert_refused(judged, "The room has several TRVs")
    assert len(judged.output) < 5_000


EMPTY = (
    st.dictionaries(st.text(), st.none(), max_size=0)
    | st.lists(st.none(), max_size=0)
    | st.just("")
)
JSON_SCALARS = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=8)
    | st.sampled_from([10**400, -1, 0, HOSTILE, at(9, 14), "ok", "sent"])
)
JSON_VALUES = st.recursive(
    JSON_SCALARS,
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(
            st.sampled_from(["data", "versions", "write_log", "thermostat", TRV])
            | st.text(max_size=5),
            children,
            max_size=4,
        )
    ),
    max_leaves=12,
)


@settings(max_examples=150, deadline=None)
@given(content=st.binary(max_size=80) | JSON_VALUES.map(json.dumps).map(str.encode))
def test_no_made_up_file_passes(tmp_path_factory, content):
    file = tmp_path_factory.getbasetemp() / "made-up.json"
    file.write_bytes(content)

    judged = judge_file(file)

    assert_refused(judged)
    assert is_plain(judged.output)


type KeyPath = tuple[str | int, ...]


def paths(value: object, path: KeyPath = ()) -> Iterator[KeyPath]:
    """Return the way to every value inside a document."""
    children: Iterator[tuple[str | int, object]] = iter(())
    if isinstance(value, dict):
        children = iter(value.items())
    elif isinstance(value, list):
        children = iter(enumerate(value))
    for key, child in children:
        yield (*path, key)
        yield from paths(child, (*path, key))


def parent_of(document: Any, path: KeyPath) -> Any:
    """Return the object or the list a path ends in."""
    for key in path[:-1]:
        document = document[key]
    return document


SOUND = sound_download()
EVERY_PATH = sorted(paths(SOUND), key=str)
JUDGED = ("versions", "write_log", "trv_status")
UNREAD = {"attempts", "room"}
EVIDENCE = [
    path
    for path in EVERY_PATH
    if path[:1] == ("data",)
    and (len(path) == 1 or path[1] in JUDGED)
    and path[-1] not in UNREAD
    and "hvac_mode" not in path
] + [
    ("data", "thermostat", TRV, "bt_integration"),
    ("data", "thermostat", TRV, "bt_config"),
    ("data", "thermostat", TRV, "bt_config", "calibration"),
]


def kind(value: object) -> str:
    """Return the JSON type of a value."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return "number"
    return type(value).__name__


@settings(max_examples=400, deadline=None)
@given(path=st.sampled_from(EVIDENCE), other=JSON_VALUES)
def test_evidence_of_another_type_never_passes(tmp_path_factory, path, other):
    """An optional confirmation may be null, which says that there is none."""
    download = deepcopy(SOUND)
    parent = parent_of(download, path)
    assume(kind(other) != kind(parent[path[-1]]))
    assume(other is not None or path[-1] != "confirmed_at")
    parent[path[-1]] = other

    assert_refused(judge(tmp_path_factory.getbasetemp(), download))


@settings(max_examples=400, deadline=None)
@given(data=st.data())
def test_a_changed_download_passes_only_with_sound_values(tmp_path_factory, data):
    """What still passes shows values within every limit and a readable record."""
    download = deepcopy(SOUND)
    for _ in range(data.draw(st.integers(1, 3))):
        path = data.draw(st.sampled_from(sorted(paths(download), key=str)))
        parent = parent_of(download, path)
        if data.draw(st.booleans()):
            del parent[path[-1]]
        else:
            parent[path[-1]] = data.draw(EMPTY | JSON_VALUES)

    judged = judge(tmp_path_factory.getbasetemp(), download)

    assert judged.exit_code in {0, 1, 3}
    assert is_plain(judged.output)
    assert (judged.exit_code == 0) == (RECORD_MARK in judged.output)
    if judged.exit_code == 0:
        record: Any = judged.record()
        measured = record["measured"]
        assert measured["recorded_days"] in {7, 8}
        assert 90 <= measured["confirmed_writes_percent"] <= 100
        assert 0 <= measured["failed_writes_percent"] <= 5
        assert 0 < measured["writes_per_day"] <= 40
        assert measured["confirmed_after_disconnection"] is True
        assert measured["trv_status"] == "ok"
        assert record["firmware"] == "22190930"


def test_a_sound_download_is_what_the_changes_start_from(tmp_path):
    assert judge(tmp_path, SOUND).exit_code == 0
    assert len(EVIDENCE) > 100


def test_a_write_outside_the_regulating_channel_is_not_read(tmp_path):
    """The mode is a text on its own channel and says nothing against the TRV."""
    download = sound_download()
    download["data"]["write_log"][TRV]["hvac_mode"]["entries"] = [
        write(1, at(5, 6)) | {"value": "heat"}
    ]
    assert judge(tmp_path, download).exit_code == 0
