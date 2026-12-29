"""The recovery follows from what was sent and confirmed, in the order it happened.

One entry of the write log stands for a run of equal writes, so it can begin
before the disconnection and end after it. Two valve channels each keep their own
entries, so their runs can overlap.
"""

import pytest

from tests.device_test_download import (
    Download,
    at,
    channel_log,
    days,
    judge,
    sound_download,
    write,
)

UNKNOWN = "Recovery unknown yes cannot be judged"
RECOVERED = "Recovery yes yes passed"
FAILED = "Recovery no yes failed"
BEFORE = [write(19, at(day, 6), at(day, 6, 1)) for day in range(5, 10)]


def _after(*entries: Download) -> Download:
    download = sound_download()
    channel_log(download)["entries"] = [*BEFORE, *entries]
    return download


@pytest.mark.parametrize(
    ("run", "row"),
    [
        pytest.param(
            write(21, at(9, 14, 10), at(9, 14, 40), last_at=at(9, 15), count=2),
            UNKNOWN,
            id="the-answer-came-before-the-resend",
        ),
        pytest.param(
            write(
                21,
                at(9, 14, 10),
                at(9, 14, 40),
                last_at=at(9, 15),
                count=2,
                last_confirmed_at=at(9, 15, 1),
            ),
            RECOVERED,
            id="the-resend-was-answered",
        ),
        pytest.param(
            write(21, at(9, 15), at(9, 15, 1), last_at=at(9, 16), count=2),
            RECOVERED,
            id="every-write-followed-the-disconnection",
        ),
    ],
)
def test_only_an_answer_to_a_write_after_the_disconnection_counts(tmp_path, run, row):
    assert judge(tmp_path, _after(run)).row("Recovery") == row


def test_a_new_value_without_an_answer_still_fails_after_an_earlier_answer(tmp_path):
    download = _after(
        write(21, at(9, 14, 10), at(9, 14, 40), last_at=at(9, 15), count=2),
        write(23, at(9, 16)),
    )

    assert judge(tmp_path, download).row("Recovery") == FAILED


def test_a_value_replaced_before_the_disconnection_is_not_the_one_it_held(tmp_path):
    """The run of 22 spans the disconnection, so 20 was no longer the last value."""
    download = _after(
        write(20, at(9, 10)),
        write(22, at(9, 13), last_at=at(9, 15), count=2),
        write(20, at(9, 16)),
    )

    assert judge(tmp_path, download).row("Recovery") == FAILED


@pytest.mark.parametrize(
    ("value", "row"),
    [
        pytest.param(30, UNKNOWN, id="the-value-sent-last"),
        pytest.param(55, FAILED, id="another-value"),
    ],
)
def test_the_value_sent_last_is_found_across_both_valve_channels(tmp_path, value, row):
    """The run of 30 began before the write of 40 and went on after it."""
    download = sound_download("direct_valve_based", "valve override")
    channel_log(download, "valve override")["entries"] = [
        write(30, at(5, 8), last_at=at(9, 13), count=2)
    ]
    channel_log(download, "valve override")["days"] = days([1] * 5)
    download["data"]["write_log"]["climate.study_trv"]["valve adapter"] = {
        "days": days([1] * 5),
        "entries": [write(40, at(6, 8), at(6, 8, 1)), write(value, at(9, 15))],
    }

    assert judge(tmp_path, download).row("Recovery") == row


def test_a_confirmation_during_the_disconnection_is_named_after_a_later_one(tmp_path):
    """It says that the noted times are wrong, whatever the TRV confirmed since."""
    download = _after(
        write(
            21,
            at(9, 13),
            at(9, 14, 20),
            last_at=at(9, 15),
            count=2,
            last_confirmed_at=at(9, 15, 1),
        )
    )

    output = judge(tmp_path, download).output

    assert "The TRV confirmed a write during the noted disconnection." in output
