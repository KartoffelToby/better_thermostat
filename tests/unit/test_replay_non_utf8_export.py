"""A file that is no UTF-8 text ends the replay command with one ``replay:`` line.

The command parses the file a developer names. A malformed file ends it with
an error message and a non-zero exit code, never with a traceback.
"""

from tests.unit.test_replay_source_classification import replay_export


def test_a_file_that_is_not_utf_8_ends_with_a_replay_message(tmp_path):
    path = tmp_path / "history.json"
    path.write_bytes(b'[[{"state": "\xff\xfe"}]]')

    result = replay_export(path)

    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.startswith("replay: ")
    assert len(result.stderr.splitlines()) == 1
    assert "Traceback" not in result.stderr
