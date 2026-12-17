"""Each anomaly repair says how to switch its reports off.

A repair issue the user cannot act on is noise. The four anomaly repairs
name the Anomaly Detection switch, under the name the language shows it by,
and the device it stands on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

COMPONENT = Path(__file__).parents[2] / "custom_components" / "better_thermostat"
ANOMALY_REPAIRS = (
    "heating_supply_failure",
    "trv_no_heat_response",
    "valve_leak_detected",
    "night_setback_detected",
)
LANGUAGE_FILES = [
    COMPONENT / "strings.json",
    *sorted((COMPONENT / "translations").glob("*.json")),
]


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda path: path.name)
@pytest.mark.parametrize("repair", ANOMALY_REPAIRS)
def test_the_repair_names_the_switch_that_ends_its_reports(path: Path, repair: str):
    """The last paragraph names the switch and the device."""
    texts = json.loads(path.read_text(encoding="utf-8"))
    switch_name = texts["entity"]["switch"]["anomaly_detection"]["name"]

    hint = texts["issues"][repair]["description"].rsplit("\n\n", 1)[-1]

    assert switch_name in hint
    assert "{name}" in hint


@pytest.mark.parametrize("repair", ANOMALY_REPAIRS)
def test_the_english_hint_reads_as_an_instruction(repair: str):
    """The sentence says what to do and where."""
    texts = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))

    assert texts["issues"][repair]["description"].endswith(
        '\n\nTo stop these reports, turn off the "Anomaly Detection" switch on the '
        "device page of {name}."
    )
