"""The replay command reads the recorded room, so its count follows the room's confirmation.

A heat source needs the room to cool less than it does by itself. The
command takes the room's temperature, its learned cooling rate and its
contacts from the climate entity's recorded attributes, and the outdoor
temperature from a sensor the caller names. The exports are synthetic.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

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

OUTDOOR = "sensor.outdoor_temperature"
OUTDOOR_TEMPERATURE = 5.0
HEAT_LOSS = 0.00225
PASSIVE_KELVIN_PER_MIN = -HEAT_LOSS


def outdoor_series(*states: str) -> list[dict[str, object]]:
    """Return an outdoor sensor that records ``states`` an hour apart."""
    rows: list[dict[str, object]] = []
    for hour, state in enumerate(states):
        row = climate_row(timedelta(hours=hour), state=state)
        row["entity_id"] = OUTDOOR
        row["attributes"] = {"unit_of_measurement": "°C"}
        rows.append(row)
    return rows


def room_series(
    *, confirms: bool, **attributes_from_ninth_hour: object
) -> list[dict[str, object]]:
    """Return an idle room that cools passively, plus the day's gain if it confirms it."""
    rows: list[dict[str, object]] = []
    room_temperature = 20.0
    for index, disturbance in enumerate(disturbance_day()):
        gain = disturbance if confirms else 0.0
        room_temperature += (PASSIVE_KELVIN_PER_MIN + gain) * 5.0
        attributes: dict[str, object] = {
            "hvac_action": "idle",
            "current_temperature": round(room_temperature, 1),
            "heat_loss": HEAT_LOSS,
        }
        if index >= 9 * 12:
            attributes |= attributes_from_ninth_hour
        row = climate_row(index * STEP)
        row["attributes"] = attributes
        rows.append(row)
    return rows


def replay_room(
    tmp_path: Path, room: list[dict[str, object]], *arguments: str
) -> list[str]:
    """Replay the synthetic day over ``room`` and return the printed lines."""
    path = write_export(
        tmp_path,
        disturbance_series(disturbance_day()),
        room,
        outdoor_series(str(OUTDOOR_TEMPERATURE)),
    )
    result = replay(
        str(path), "--disturbance", DISTURBANCE, "--climate", CLIMATE, *arguments
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_a_gain_the_room_shows_is_counted(tmp_path: Path) -> None:
    """The room warms with the gain: the heat source switches on and off."""
    lines = replay_room(tmp_path, room_series(confirms=True), "--outdoor", OUTDOOR)

    assert lines[0] == "heat source: 2 switches, 2.0 per day"


def test_a_gain_the_cooling_room_denies_is_not_counted(tmp_path: Path) -> None:
    """The room keeps cooling at its passive rate: no heat source, the loss as before."""
    lines = replay_room(tmp_path, room_series(confirms=False), "--outdoor", OUTDOOR)

    assert lines == [
        "heat source: 0 switches, 0.0 per day",
        "loss: 2 switches, 2.0 per day",
    ]


@pytest.mark.parametrize("contact", ["window_open", "door_open"])
def test_an_open_contact_leaves_the_gain_unconfirmed(
    tmp_path: Path, contact: str
) -> None:
    """The room's cooling is not read while a contact is open, so the flag is held."""
    room = room_series(confirms=True, **{contact: True})

    lines = replay_room(tmp_path, room, "--outdoor", OUTDOOR)

    assert lines[0].startswith("heat source: 1 switches")


def test_a_room_without_a_recorded_temperature_confirms_nothing(tmp_path: Path) -> None:
    """Without the room's temperature the cooling residual stays unknown."""
    lines = replay_room(
        tmp_path, [climate_row(timedelta(0), hvac_action="idle", heat_loss=HEAT_LOSS)]
    )

    assert lines[0] == "heat source: 0 switches, 0.0 per day"


def test_an_outdoor_sensor_without_rows_is_refused(tmp_path: Path) -> None:
    """An outdoor sensor the export does not hold ends the command with its name."""
    path = write_export(
        tmp_path, disturbance_series(disturbance_day()), room_series(confirms=True)
    )

    result = replay(
        str(path),
        "--disturbance",
        DISTURBANCE,
        "--climate",
        CLIMATE,
        "--outdoor",
        OUTDOOR,
    )

    assert_refused(result, f"no rows of {OUTDOOR}")


def test_an_outdoor_state_that_is_no_number_is_refused(tmp_path: Path) -> None:
    """A state other than a number or a skipped state ends the command."""
    path = write_export(
        tmp_path,
        disturbance_series(disturbance_day()),
        room_series(confirms=True),
        outdoor_series("5.0", "unavailable", "mild"),
    )

    result = replay(
        str(path),
        "--disturbance",
        DISTURBANCE,
        "--climate",
        CLIMATE,
        "--outdoor",
        OUTDOOR,
    )

    assert_refused(result, "no number: 'mild'")
