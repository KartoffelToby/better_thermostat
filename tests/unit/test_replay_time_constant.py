"""The replay command expects the fall the thermostat expected.

A thermostat that learned a time constant reads the room's passive rate from
it and from the outdoor temperature. The climate entity records only the
learned rate; the time constant is an attribute of the insulation sensor,
which the caller can name.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from tests.unit.test_replay_room_confirms_source import OUTDOOR, outdoor_series
from tests.unit.test_replay_source_classification import (
    CLIMATE,
    DISTURBANCE,
    STEP,
    assert_refused,
    climate_row,
    disturbance_day,
    disturbance_series,
    replay,
    write_export,
)

INSULATION = "sensor.room_insulation"
OUTDOOR_TEMPERATURE = 10.0
START_TEMPERATURE = 24.0
TIME_CONSTANT_MINUTES = 1000.0
RECORDED_RATE_KELVIN_PER_MIN = 0.002
RISE_WITH_THE_GAIN_KELVIN_PER_MIN = 0.0015


def _room_that_stops_falling_with_the_gain() -> list[dict[str, object]]:
    """Return an idle room that cools at its time constant, but for the day's gain."""
    rows: list[dict[str, object]] = []
    room_temperature = START_TEMPERATURE
    for index, disturbance in enumerate(disturbance_day()):
        slope = (
            RISE_WITH_THE_GAIN_KELVIN_PER_MIN
            if disturbance > 0.0
            else -(room_temperature - OUTDOOR_TEMPERATURE) / TIME_CONSTANT_MINUTES
        )
        room_temperature += slope * STEP.total_seconds() / 60.0
        rows.append(
            climate_row(
                index * STEP,
                hvac_action="idle",
                current_temperature=round(room_temperature, 1),
                heat_loss=RECORDED_RATE_KELVIN_PER_MIN,
            )
        )
    return rows


def _insulation_series(**attributes: object) -> list[dict[str, object]]:
    """Return an insulation sensor that recorded one reading."""
    row = climate_row(timedelta(0), state="average", **attributes)
    row["entity_id"] = INSULATION
    return [row]


def _replayed(tmp_path: Path, insulation: list[dict[str, object]], *arguments: str):
    """Replay the synthetic day with ``insulation`` in the export."""
    path = write_export(
        tmp_path,
        disturbance_series(disturbance_day()),
        _room_that_stops_falling_with_the_gain(),
        outdoor_series(str(OUTDOOR_TEMPERATURE)),
        insulation,
    )
    return replay(
        str(path),
        "--disturbance",
        DISTURBANCE,
        "--climate",
        CLIMATE,
        "--outdoor",
        OUTDOOR,
        *arguments,
    )


def test_the_recorded_time_constant_decides_what_the_room_is_expected_to_do(
    tmp_path: Path,
) -> None:
    """The room should fall by about 0.009 K/min and holds: something heats it."""
    insulation = _insulation_series(time_constant_minutes=TIME_CONSTANT_MINUTES)

    named = _replayed(tmp_path, insulation, "--insulation", INSULATION)
    unnamed = _replayed(tmp_path, insulation)

    assert named.stdout.splitlines()[0] == "heat source: 2 switches, 2.0 per day"
    assert unnamed.stdout.splitlines()[0] == "heat source: 0 switches, 0.0 per day"


def test_an_insulation_sensor_that_has_learned_nothing_changes_nothing(
    tmp_path: Path,
) -> None:
    """Without the attribute the learned rate stands alone, as in the thermostat."""
    result = _replayed(
        tmp_path, _insulation_series(reading="held"), "--insulation", INSULATION
    )

    assert result.stdout.splitlines()[0] == "heat source: 0 switches, 0.0 per day"


def test_an_insulation_sensor_without_rows_is_refused(tmp_path: Path) -> None:
    """A sensor the export does not hold ends the command with its name."""
    result = _replayed(
        tmp_path, _insulation_series(), "--insulation", "sensor.other_insulation"
    )

    assert_refused(result, "no rows of sensor.other_insulation")
