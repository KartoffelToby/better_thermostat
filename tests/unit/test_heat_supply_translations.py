"""Examples at the translation catalogue: the night setback reads in every language.

The "Heat supply" sensor names each state it can show, with an icon, and the
repair issue that names the learned window carries the room and its hours.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from custom_components.better_thermostat.core.fsm.night_setback import HeatSupply

COMPONENT = Path(__file__).parents[2] / "custom_components" / "better_thermostat"
LANGUAGE_FILES = [
    COMPONENT / "strings.json",
    *sorted((COMPONENT / "translations").glob("*.json")),
]
STATES = {supply.value for supply in HeatSupply}


def _texts(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda path: path.name)
def test_the_heat_supply_sensor_names_every_state(path: Path):
    sensor = _texts(path)["entity"]["sensor"]["heat_supply"]

    assert sensor["name"]
    assert set(sensor["state"]) == STATES
    assert all(sensor["state"].values())


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda path: path.name)
def test_the_night_setback_issue_names_the_room_and_the_hours(path: Path):
    issue = _texts(path)["issues"]["night_setback_detected"]

    assert "{name}" in issue["title"]
    for placeholder in ("{name}", "{start}", "{end}"):
        assert placeholder in issue["description"]


def test_every_heat_supply_state_has_an_icon():
    icons = _texts(COMPONENT / "icons.json")["entity"]["sensor"]["heat_supply"]

    assert icons["default"].startswith("mdi:")
    assert set(icons["state"]) == STATES


def test_the_german_names_read_as_agreed():
    german = _texts(COMPONENT / "translations" / "de.json")
    sensor = german["entity"]["sensor"]["heat_supply"]

    assert sensor["name"] == "Wärmeversorgung"
    assert sensor["state"] == {
        "normal": "Normal",
        "night_setback": "Nachtabsenkung",
        "failure": "Ausfall",
    }
    assert german["issues"]["night_setback_detected"]["title"] == (
        "BT: {name} - Nachtabsenkung erkannt"
    )
