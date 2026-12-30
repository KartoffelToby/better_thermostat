"""The quick path's confirm texts exist, translated, in every catalog."""

import json
from pathlib import Path
import re
from typing import Any

import pytest

TRANSLATIONS = (
    Path(__file__).parents[2]
    / "custom_components"
    / "better_thermostat"
    / "translations"
)
LANGUAGES = sorted(path.stem for path in TRANSLATIONS.glob("*.json"))
SUMMARY_PLACEHOLDERS = {
    "name",
    "trvs",
    "tolerance",
    "window_open_delay",
    "window_close_delay",
    "door_open_delay",
    "door_close_delay",
    "summer_cutoff",
}


def _step(language: str, step: str) -> dict[str, Any]:
    catalog = json.loads(
        (TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8")
    )
    return catalog["config"]["step"][step]


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_quick_confirm_names_the_summary_values(language):
    description = _step(language, "quick_confirm")["description"]

    assert set(re.findall(r"\{(\w+)\}", description)) == SUMMARY_PLACEHOLDERS


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_no_off_mode_confirm_adds_the_thermostats_without_an_off_mode(language):
    description = _step(language, "quick_confirm_no_off_mode")["description"]

    assert set(re.findall(r"\{(\w+)\}", description)) == SUMMARY_PLACEHOLDERS | {
        "trv_without_off_mode"
    }


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_confirm_titles_are_not_the_full_paths_title(language):
    quick_title = _step(language, "quick_confirm")["title"]

    assert quick_title == _step(language, "quick_confirm_no_off_mode")["title"]
    assert quick_title.strip()
    assert quick_title != _step(language, "confirm")["title"]


@pytest.mark.parametrize("step", ["quick_confirm", "quick_confirm_no_off_mode"])
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_thermostat_column_names_the_plant_preset_label(language, step):
    plant_preset_label = _step(language, "advanced")["data"]["mpc_v2_plant_preset"]
    header = next(
        line
        for line in _step(language, step)["description"].splitlines()
        if "·" in line
    )

    assert re.search(rf"·\s*{re.escape(plant_preset_label)}\s*[)）]", header)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_thermostats_without_an_off_mode_follow_a_list_colon(language):
    description = _step(language, "quick_confirm_no_off_mode")["description"]

    assert re.search(r"[:：]\s*\{trv_without_off_mode\}", description)


_FORBIDDEN_ALGORITHM_TERMS = re.compile(r"\b(?:MPC|Kalman|QP|PID|TPI)\b", re.IGNORECASE)


@pytest.mark.parametrize("step", ["quick_confirm", "quick_confirm_no_off_mode"])
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_quick_confirm_room_learning_option_uses_plain_language(language, step):
    """The room-learning toggle has non-empty plain labels without algorithm jargon."""
    catalog_step = _step(language, step)
    label = catalog_step["data"]["predictive_disturbance"]
    description = catalog_step["data_description"]["predictive_disturbance"]

    assert isinstance(label, str) and label.strip()
    assert isinstance(description, str) and description.strip()
    assert not _FORBIDDEN_ALGORITHM_TERMS.search(label)
    assert not _FORBIDDEN_ALGORITHM_TERMS.search(description)
