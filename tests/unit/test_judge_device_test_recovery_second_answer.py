"""A second confirmation of a run answers a second write.

The write log takes no further confirmation until the value is written again. A
run that was confirmed twice after the disconnection was therefore also written
after it, whatever became of a third write.
"""

import pytest

from tests.device_test_download import at, channel_log, judge, sound_download, write

BEFORE = [write(19, at(day, 6), at(day, 6, 1)) for day in range(5, 10)]


@pytest.mark.parametrize(
    ("first_answer", "row"),
    [
        pytest.param(
            at(9, 14, 40), "Recovery yes yes passed", id="both-after-the-disconnection"
        ),
        pytest.param(
            at(9, 14, 20),
            "Recovery unknown yes cannot be judged",
            id="the-first-one-during-it",
        ),
    ],
)
def test_two_answers_after_the_disconnection_show_the_recovery(
    tmp_path, first_answer, row
):
    """The last write, at 16:00, stays without an answer."""
    run = write(
        21,
        at(9, 14, 10),
        first_answer,
        last_at=at(9, 16),
        count=3,
        last_confirmed_at=at(9, 15, 1),
    )
    download = sound_download()
    channel_log(download)["entries"] = [*BEFORE, run]

    assert judge(tmp_path, download).row("Recovery") == row
