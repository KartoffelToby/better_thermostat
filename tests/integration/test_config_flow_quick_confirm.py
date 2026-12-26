"""The confirm step after the quick step, and the options flow of a quick entry.

The quick path shows what Better Thermostat chose before the entry exists. The
full path keeps its confirm step and its "no off mode" error.
"""

from dataclasses import replace
import json
from pathlib import Path
import re
from unittest.mock import patch

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest

from custom_components.better_thermostat.config_flow import room_settings
from custom_components.better_thermostat.utils.const import (
    CONF_DOOR_OFF_DELAY,
    CONF_DOOR_OFF_DELAY_AFTER,
    CONF_OFF_TEMPERATURE,
    CONF_PREDICTIVE_DISTURBANCE,
    CONF_THERMOSTAT,
    CONF_TOLERANCE,
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
)
from custom_components.better_thermostat.utils.helpers import (
    REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
)

from .conftest import (
    DOMAIN,
    SENSOR_ID,
    build_devices,
    click_through_the_options,
    form_default,
    set_room_sensor,
)
from .device_profiles import (
    GENERIC_HEAT_TRV,
    MQTT_OFFSET_TRV,
    SHELLY_BLU_THERMOSTAT_TRV,
    SPARE_HEAT_TRV,
    SPARE_TRV_ID,
    TRV_ID,
    VALVE_TRV,
)
from .setup_mode import open_full_user_form, open_setup_mode
from .test_trv_facts_detection import MATTER_BOUND_TRV

CATALOG = json.loads(
    (
        Path(__file__).parents[2]
        / "custom_components"
        / "better_thermostat"
        / "strings.json"
    ).read_text(encoding="utf-8")
)
SELECTOR_LABELS = CATALOG["selector"]


EXPECTED_BATHROOM = {
    "tolerance": "0.1 °C",
    "window_open_delay": "1:00",
    "window_close_delay": "1:00",
    "door_open_delay": "2:30",
    "door_close_delay": "1:30",
    "summer_cutoff": "17 °C",
}


def _label(selector: str, value: str) -> str:
    return SELECTOR_LABELS[selector]["options"][value]


def _quick_input(*thermostats: str, **overrides) -> dict[str, object]:
    return {
        "name": "Quick room",
        CONF_THERMOSTAT: list(thermostats or [TRV_ID]),
        "temperature_sensor": SENSOR_ID,
        "room_type": "living",
        "room_size": "medium",
    } | overrides


async def _quick_confirm(hass, quick_input):
    form = await open_setup_mode(hass, "quick")
    return await hass.config_entries.flow.async_configure(form["flow_id"], quick_input)


async def _create_entry(hass, result):
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    return entry


def _placeholders_of(step: str) -> set[str]:
    description = CATALOG["config"]["step"][step]["description"]
    return set(re.findall(r"\{(\w+)\}", description))


async def test_the_quick_confirm_names_each_trv_with_its_calibration(hass):
    await build_devices(
        hass,
        MQTT_OFFSET_TRV,
        replace(VALVE_TRV, name="spare_valve_trv", entity_id=SPARE_TRV_ID),
    )
    set_room_sensor(hass, 19.0)

    with patch(
        "custom_components.better_thermostat.config_flow.get_trv_intigration",
        autospec=True,
        return_value="mqtt",
    ):
        result = await _quick_confirm(
            hass, _quick_input(TRV_ID, SPARE_TRV_ID, room_size="large")
        )

    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "quick_confirm"
    trvs = result["description_placeholders"]["trvs"].splitlines()
    mode = _label("calibration_mode", "mpc_v2_calibration")
    preset = _label("mpc_v2_plant_preset", "large_room")
    assert trvs == [
        f"- `{TRV_ID}`: {_label('calibration_output', 'local_calibration_based')}"
        f" · {mode} · {preset}",
        f"- `{SPARE_TRV_ID}`: {_label('calibration_output', 'direct_valve_based')}"
        f" · {mode} · {preset}",
    ]


async def test_the_quick_confirm_shows_a_dash_for_a_preset_the_mode_ignores(hass):
    await build_devices(hass, SHELLY_BLU_THERMOSTAT_TRV)
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input(room_type="bathroom"))

    (line,) = result["description_placeholders"]["trvs"].splitlines()
    assert line.endswith(f" · {_label('calibration_mode', 'fix_calibration')} · –")


async def test_the_quick_confirm_shows_the_room_settings_in_the_system_unit(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(
        hass, _quick_input(room_type="bathroom", sensors={"weather": "weather.home"})
    )

    placeholders = result["description_placeholders"]
    assert {key: placeholders[key] for key in EXPECTED_BATHROOM} == EXPECTED_BATHROOM


async def test_the_quick_confirm_shows_a_dash_without_an_outdoor_source(hass, fake_trv):
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input())

    placeholders = result["description_placeholders"]
    assert placeholders["summer_cutoff"] == "–"
    assert placeholders["tolerance"] == "0.3 °C"
    assert placeholders["window_open_delay"] == "2:00"
    assert placeholders["window_close_delay"] == "3:00"


async def test_a_fahrenheit_system_shows_the_converted_values(hass, fake_trv):
    hass.config.units = US_CUSTOMARY_SYSTEM
    set_room_sensor(hass, 66.0, "°F")

    result = await _quick_confirm(
        hass, _quick_input(sensors={"weather": "weather.home"})
    )

    placeholders = result["description_placeholders"]
    assert placeholders["tolerance"] == "0.54 °F"
    assert placeholders["summer_cutoff"] == "61 °F"


async def test_a_trv_without_an_off_mode_is_information_and_the_entry_is_created(hass):
    await build_devices(hass, SHELLY_BLU_THERMOSTAT_TRV)
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input())

    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "quick_confirm_no_off_mode"
    assert not result["errors"]
    assert result["description_placeholders"]["trv_without_off_mode"] == f"`{TRV_ID}`"
    entry = await _create_entry(hass, result)
    assert entry.options[CONF_THERMOSTAT][0]["advanced"]["no_off_system_mode"] is True


async def test_the_full_path_still_shows_the_no_off_mode_error(hass):
    await build_devices(hass, SHELLY_BLU_THERMOSTAT_TRV)
    set_room_sensor(hass, 19.0)
    result = await open_full_user_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "Full room",
            CONF_THERMOSTAT: [TRV_ID],
            "temperature_sensor": SENSOR_ID,
        },
    )

    while result["step_id"] != "confirm":
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["errors"] == {"base": "no_off_mode"}


async def test_the_quick_confirm_text_names_the_placeholders_the_flow_passes(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input())

    assert result["step_id"] == "quick_confirm"
    assert set(result["description_placeholders"]) == _placeholders_of("quick_confirm")


async def test_the_no_off_mode_text_names_the_placeholders_the_flow_passes(hass):
    await build_devices(hass, SHELLY_BLU_THERMOSTAT_TRV)
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input())

    assert result["step_id"] == "quick_confirm_no_off_mode"
    assert set(result["description_placeholders"]) == _placeholders_of(
        "quick_confirm_no_off_mode"
    )


async def test_the_options_flow_of_a_quick_entry_shows_the_derived_values(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)
    result = await _quick_confirm(
        hass, _quick_input(room_type="bathroom", sensors={"weather": "weather.home"})
    )
    entry = await _create_entry(hass, result)

    forms = await click_through_the_options(hass, entry)

    user_form, advanced_form = forms
    assert (user_form["step_id"], advanced_form["step_id"]) == ("user", "advanced")
    assert form_default(user_form, "tolerance") == 0.1
    assert form_default(user_form, "off_temperature") == 17
    assert form_default(advanced_form, "calibration_mode") == "fix_calibration"


@pytest.mark.parametrize("fahrenheit", [False, True], ids=["celsius", "fahrenheit"])
async def test_submitting_the_options_flow_unchanged_keeps_the_stored_options(
    hass, fake_trv, fahrenheit
):
    if fahrenheit:
        hass.config.units = US_CUSTOMARY_SYSTEM
        set_room_sensor(hass, 66.0, "°F")
    else:
        set_room_sensor(hass, 19.0)
    result = await _quick_confirm(
        hass, _quick_input(sensors={"weather": "weather.home"})
    )
    entry = await _create_entry(hass, result)
    stored = json.dumps(dict(entry.options))

    await click_through_the_options(hass, entry)

    assert json.dumps(dict(entry.options)) == stored


def _minutes_seconds(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


async def test_the_quick_confirm_shows_the_values_the_entry_stores(hass, fake_trv):
    """The summary reads the stored settings, not a second run of the rules."""
    set_room_sensor(hass, 19.0)
    calls = 0

    def rules_that_change_after_the_first_run(room):
        nonlocal calls
        calls += 1
        settings = room_settings(room)
        if calls == 1:
            return settings
        return replace(
            settings,
            tolerance=0.7,
            window_open_delay_seconds=600,
            window_close_delay_seconds=601,
            door_open_delay_seconds=602,
            door_close_delay_seconds=603,
            off_temperature=25,
        )

    with patch(
        "custom_components.better_thermostat.config_flow.room_settings",
        side_effect=rules_that_change_after_the_first_run,
    ):
        result = await _quick_confirm(
            hass, _quick_input(sensors={"weather": "weather.home"})
        )
        entry = await _create_entry(hass, result)

    options = entry.options
    assert result["description_placeholders"] | {"name": "", "trvs": ""} == {
        "name": "",
        "trvs": "",
        "tolerance": f"{options[CONF_TOLERANCE]:g} °C",
        "window_open_delay": _minutes_seconds(options[CONF_WINDOW_OFF_DELAY]),
        "window_close_delay": _minutes_seconds(options[CONF_WINDOW_OFF_DELAY_AFTER]),
        "door_open_delay": _minutes_seconds(options[CONF_DOOR_OFF_DELAY]),
        "door_close_delay": _minutes_seconds(options[CONF_DOOR_OFF_DELAY_AFTER]),
        "summer_cutoff": f"{options[CONF_OFF_TEMPERATURE]} °C",
    }


async def test_quick_confirm_offers_room_learning_for_mpc_v2_and_defaults_off(
    hass, fake_trv
):
    """MPC v2 rooms show the room-learning toggle on quick_confirm, off by default."""
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input())

    assert result["step_id"] == "quick_confirm"
    assert result["data_schema"] is not None
    assert form_default(result, CONF_PREDICTIVE_DISTURBANCE) is False
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert (
        entry.options[CONF_THERMOSTAT][0]["advanced"][CONF_PREDICTIVE_DISTURBANCE]
        is False
    )


async def test_quick_confirm_stores_room_learning_for_every_trv_when_enabled(hass):
    """Enabling the toggle in quick_confirm stores predictive_disturbance on each TRV."""
    await build_devices(hass, GENERIC_HEAT_TRV, SPARE_HEAT_TRV)
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input(TRV_ID, SPARE_TRV_ID))
    assert result["step_id"] == "quick_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PREDICTIVE_DISTURBANCE: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert [
        trv["advanced"][CONF_PREDICTIVE_DISTURBANCE]
        for trv in entry.options[CONF_THERMOSTAT]
    ] == [True, True]


async def test_quick_confirm_no_off_mode_offers_room_learning_for_mpc_v2(hass):
    """MPC v2 TRVs without an off mode still show and store the room-learning toggle."""
    await build_devices(hass, SHELLY_BLU_THERMOSTAT_TRV)
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input())
    assert result["step_id"] == "quick_confirm_no_off_mode"
    assert result["data_schema"] is not None
    assert form_default(result, CONF_PREDICTIVE_DISTURBANCE) is False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PREDICTIVE_DISTURBANCE: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert (
        entry.options[CONF_THERMOSTAT][0]["advanced"][CONF_PREDICTIVE_DISTURBANCE]
        is True
    )


async def test_quick_confirm_hides_room_learning_for_non_mpc_v2_bathroom(hass):
    """Rooms whose quick setup selects aggressive mode omit the MPC v2 toggle."""
    await build_devices(hass, SHELLY_BLU_THERMOSTAT_TRV)
    set_room_sensor(hass, 19.0)

    result = await _quick_confirm(hass, _quick_input(room_type="bathroom"))

    assert result["step_id"] == "quick_confirm_no_off_mode"
    assert result["data_schema"] is None


async def test_quick_confirm_hides_room_learning_for_bound_sensor_trv(hass):
    """Rooms whose TRV regulates on a bound sensor omit the MPC v2 toggle."""
    await build_devices(hass, MATTER_BOUND_TRV)
    set_room_sensor(hass, 19.0)
    registry = er.async_get(hass)
    climate_entry = registry.async_get(TRV_ID)
    assert climate_entry is not None and climate_entry.device_id is not None
    registry.async_get_or_create(
        "binary_sensor",
        "matter",
        "fake_trv_remote_sensing_local_temperature",
        device_id=climate_entry.device_id,
        translation_key=REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
        suggested_object_id="fake_trv_remote_sensing",
    )
    hass.states.async_set("binary_sensor.fake_trv_remote_sensing", "on")

    with patch(
        "custom_components.better_thermostat.config_flow.get_trv_intigration",
        autospec=True,
        return_value="matter",
    ):
        result = await _quick_confirm(hass, _quick_input())

    assert result["step_id"] == "quick_confirm"
    assert result["data_schema"] is None
