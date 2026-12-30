"""The replay command counts the switches of the two source sensors in an export.

Each test writes a small synthetic export of ``/api/history/period`` and runs
``scripts/replay_source_classification.py`` as a process. The exports are
modelled on the measured numbers in the detection hardening notes, never on a
recorded home.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest

from custom_components.better_thermostat.utils.const import ATTR_MPC_V2_GROUP_VALVE

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE = "scripts.replay_source_classification"
DISTURBANCE = "sensor.room_mpc_v2_disturbance"
CLIMATE = "climate.room"
START = datetime(2026, 12, 10, tzinfo=UTC)
STEP = timedelta(minutes=5)


def disturbance_day(*, bump_kelvin_per_min: float = 0.010) -> list[float]:
    """Return one day of disturbance steps: a gain, then a loss, each of 4 hours.

    The day starts with 8 quiet hours, so the radiator comes to rest, and
    ends with 4 quiet hours. Steps are 5 minutes apart, 289 steps span 24 h.
    """
    hours = [0.0] * 8 + [bump_kelvin_per_min] * 4 + [0.0] * 4
    hours += [-bump_kelvin_per_min] * 4 + [0.0] * 4
    steps = [value for value in hours for _ in range(12)]
    return [*steps, 0.0]


def disturbance_series(values: Sequence[float | str]) -> list[dict[str, object]]:
    """Return the disturbance rows, minimal after the first one."""
    rows: list[dict[str, object]] = []
    for index, value in enumerate(values):
        stamp = (START + index * STEP).isoformat()
        row: dict[str, object] = {
            "state": value if isinstance(value, str) else f"{value:.4f}",
            "last_changed": stamp,
            "last_updated": stamp,
        }
        if index == 0:
            row["entity_id"] = DISTURBANCE
            row["attributes"] = {"unit_of_measurement": "K/min"}
        rows.append(row)
    return rows


def climate_row(
    at: timedelta, *, state: str = "heat", **attributes: object
) -> dict[str, object]:
    """Return one row of the climate entity ``at`` after the start."""
    stamp = (START + at).isoformat()
    return {
        "entity_id": CLIMATE,
        "state": state,
        "attributes": attributes,
        "last_changed": stamp,
        "last_updated": stamp,
    }


def group_valve_row(at: timedelta, *, percent: float) -> dict[str, object]:
    """Return an idle climate row that publishes the commanded group opening."""
    row = climate_row(at, hvac_action="idle")
    row["attributes"] = {"hvac_action": "idle", ATTR_MPC_V2_GROUP_VALVE: percent}
    return row


def idle_climate() -> list[dict[str, object]]:
    """Return a climate entity that stays idle in a room that follows the day.

    The room moves by the disturbance of ``disturbance_day``, so it confirms
    the gain. It records a cooling rate too small to cool the room by itself.
    """
    rows = []
    room_temperature = 20.0
    for index, disturbance in enumerate(disturbance_day()):
        room_temperature += disturbance * STEP.total_seconds() / 60.0
        rows.append(
            climate_row(
                index * STEP,
                hvac_action="idle",
                current_temperature=round(room_temperature, 2),
                heat_loss=0.0001,
            )
        )
    return rows


def write_export(tmp_path: Path, *series: list[dict[str, object]]) -> Path:
    """Write ``series`` as one history export and return its path."""
    path = tmp_path / "history.json"
    path.write_text(json.dumps(list(series)), encoding="utf-8")
    return path


def replay(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the replay command from the repository root."""
    return subprocess.run(
        [sys.executable, "-m", MODULE, *arguments],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def replay_export(path: Path) -> subprocess.CompletedProcess[str]:
    """Run the replay command on ``path`` for the two test entities."""
    return replay(str(path), "--disturbance", DISTURBANCE, "--climate", CLIMATE)


def test_a_gain_and_a_loss_at_rest_each_switch_their_sensor_on_and_off(tmp_path):
    """A day with one gain and one loss at rest prints two switches for each sensor."""
    path = write_export(tmp_path, disturbance_series(disturbance_day()), idle_climate())

    result = replay_export(path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "heat source: 2 switches, 2.0 per day",
        "loss: 2 switches, 2.0 per day",
    ]


def test_a_recorded_valve_opening_keeps_the_radiator_from_rest(tmp_path):
    """An opening recorded during the gain holds the sensors, though the action reads idle."""
    climate = [
        group_valve_row(timedelta(0), percent=0),
        group_valve_row(timedelta(hours=7), percent=40),
    ]
    path = write_export(tmp_path, disturbance_series(disturbance_day()), climate)

    result = replay_export(path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "heat source: 0 switches, 0.0 per day",
        "loss: 0 switches, 0.0 per day",
    ]


def test_without_a_recorded_opening_the_heating_action_stands_in(tmp_path):
    """Heating from the seventh hour on holds both sensors at their first value."""
    climate = [
        climate_row(timedelta(0), hvac_action="idle"),
        climate_row(timedelta(hours=7), hvac_action="heating"),
    ]
    path = write_export(tmp_path, disturbance_series(disturbance_day()), climate)

    result = replay_export(path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "heat source: 0 switches, 0.0 per day",
        "loss: 0 switches, 0.0 per day",
    ]


def test_unavailable_and_unknown_states_are_skipped(tmp_path):
    """Gaps of the sensor and the climate entity change no count."""
    day: list[float | str] = list(disturbance_day())
    for hour, gap in ((3, "unavailable"), (10, "unknown"), (14, "unavailable")):
        day.insert(hour * 12, gap)
    climate = [
        *idle_climate(),
        climate_row(timedelta(hours=7), state="unavailable"),
        climate_row(timedelta(hours=7, minutes=30), state="unknown"),
    ]
    path = write_export(tmp_path, disturbance_series(day), climate)

    result = replay_export(path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0].startswith("heat source: 2 switches")
    assert result.stdout.splitlines()[1].startswith("loss: 2 switches")


def assert_refused(result: subprocess.CompletedProcess[str], message: str) -> None:
    """Assert that the command printed nothing, named ``message`` and failed."""
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.startswith("replay: ")
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert message in result.stderr


def test_a_missing_file_is_refused(tmp_path):
    """A path that does not exist ends the command with a message."""
    assert_refused(replay_export(tmp_path / "absent.json"), "cannot read")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json at all", "not JSON"),
        ('{"entity_id": "sensor.x"}', "not a list of series"),
        ("[[]]", "not a list of rows"),
        ('[[{"state": "1"}]]', "names no entity_id"),
        (
            '[[{"entity_id": "sensor.x", "state": "1", "last_updated": "noon"}]]',
            "no ISO time",
        ),
        (
            '[[{"entity_id": "sensor.x", "state": "1",'
            ' "last_updated": "2026-12-10T00:00:00"}]]',
            "without zone",
        ),
        ('[[{"entity_id": "sensor.x", "last_updated": "x"}]]', "no state"),
        ('[[{"entity_id": "sensor.x", "state": "1", "attributes": []}]]', "no object"),
        (
            '[[{"entity_id": "sensor.x", "state": "1",'
            ' "last_updated": "2026-12-10T00:00:00+00:00"}, 7]]',
            "not an object",
        ),
    ],
)
def test_a_file_that_is_no_history_export_is_refused(tmp_path, content, message):
    """Each way a file can fail to be an export ends the command with its message."""
    path = tmp_path / "history.json"
    path.write_text(content, encoding="utf-8")

    assert_refused(replay_export(path), message)


def test_a_disturbance_that_is_no_number_is_refused(tmp_path):
    """A state other than a number or a skipped state ends the command."""
    path = write_export(tmp_path, disturbance_series([0.0, "high"]), idle_climate())

    assert_refused(replay_export(path), "no number: 'high'")


@pytest.mark.parametrize("entity_id", [DISTURBANCE, CLIMATE])
def test_an_entity_without_rows_is_refused(tmp_path, entity_id):
    """An entity id the export does not hold ends the command with its name."""
    path = write_export(tmp_path, disturbance_series(disturbance_day()), idle_climate())
    arguments = {"--disturbance": DISTURBANCE, "--climate": CLIMATE}
    flag = "--disturbance" if entity_id == DISTURBANCE else "--climate"
    arguments[flag] = "sensor.elsewhere"

    result = replay(str(path), *(part for pair in arguments.items() for part in pair))

    assert_refused(result, "no rows of sensor.elsewhere")


def test_a_disturbance_that_was_never_available_is_refused(tmp_path):
    """A sensor with only skipped states leaves nothing to replay."""
    path = write_export(
        tmp_path, disturbance_series(["unavailable", "unknown"]), idle_climate()
    )

    assert_refused(replay_export(path), "no recorded value")
