"""The answers for the odd corner: no useful past, and a hidden preset list."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homeassistant.const import UnitOfTemperature
import pytest

from custom_components.better_thermostat.config_flow import _normalize_user_submission
from custom_components.better_thermostat.core.expected_return import (
    AbsenceSample,
    expected_return,
)


def test_a_usual_return_before_this_absence_began_is_no_expectation():
    """Somebody usually out from eight to nine left at half past nine today."""
    began = datetime(2026, 2, 2, 9, 30, tzinfo=ZoneInfo("Europe/Berlin"))
    samples = [AbsenceSample(datetime(2026, 1, day, 8, 0), 60) for day in (12, 19, 26)]

    assert expected_return(samples, began, began + timedelta(hours=1)) is None


@pytest.mark.parametrize(
    ("stored", "after"),
    [
        ({"presets": ["eco"]}, ["eco", "away"]),
        ({"presets": ["away", "eco"]}, ["away", "eco"]),
        ({"presets": None}, None),
        ({}, "left out"),
    ],
)
def test_a_source_adds_away_to_the_stored_presets(stored, after):
    """No stored list means that every preset is enabled already."""
    draft = _normalize_user_submission(
        {"persons": ["person.anna"]},
        mode="update",
        base=stored,
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert draft.get("presets", "left out") == after
