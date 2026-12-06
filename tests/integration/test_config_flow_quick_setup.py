"""The setup mode menu and the quick step, driven through Home Assistant's flow helpers.

A new entry starts at a menu: the quick step first, the user step second.
The quick step asks for the devices and the room, derives each TRV's
settings and creates an entry with the shape a full entry has.
"""

from collections.abc import Mapping
from dataclasses import replace
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er
import probatio as vol
import pytest

from custom_components.better_thermostat.config_flow import (
    ConfigFlow,
    _detected_channels_and_facts,
    _new_trv_draft,
    _quick_trv_facts,
)
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CONF_CALIBRATION_MODE,
    CONF_CHILD_LOCK,
    CONF_COOLER,
    CONF_HEAT_AUTO_SWAPPED,
    CONF_KEEP_SENSOR_SELECTION,
    CONF_MPC_V2_PLANT_PRESET,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CalibrationMode,
    CalibrationOutput,
    MpcV2PlantPreset,
)
from custom_components.better_thermostat.utils.trv_facts import TrvFacts

from .conftest import DOMAIN, SENSOR_ID, build_devices, form_default, set_room_sensor
from .device_profiles import (
    GENERIC_HEAT_TRV,
    MQTT_OFFSET_TRV,
    SPARE_HEAT_TRV,
    SPARE_TRV_ID,
    TRV_ID,
    VALVE_TRV,
)
from .setup_mode import NOT_DERIVED_ROOM_SETTINGS, open_setup_mode, run_full_flow

ENTRY_NAME = "Quick room"
FAN_ONLY_ID = "climate.fan_only"
QUICK_FIELDS = [
    "name",
    CONF_THERMOSTAT,
    CONF_COOLER,
    CONF_TEMPERATURE_SENSOR,
    "room_type",
    "room_size",
]
NOT_STORED = {"setup_mode", "room_type", "room_size"}
NOT_DERIVED_TRV_SETTINGS = [
    CONF_HEAT_AUTO_SWAPPED,
    CONF_CHILD_LOCK,
    CONF_KEEP_SENSOR_SELECTION,
]


def _quick_input(*thermostats: str, **overrides) -> dict[str, object]:
    """Return a quick step submission for a living room of unknown size."""
    return {
        "name": ENTRY_NAME,
        CONF_THERMOSTAT: list(thermostats),
        CONF_TEMPERATURE_SENSOR: SENSOR_ID,
        "room_type": "living",
        "room_size": "auto",
    } | overrides


def _full_input(*thermostats: str) -> dict[str, object]:
    """Return the user step submission naming what ``_quick_input`` names."""
    return {
        "name": ENTRY_NAME,
        CONF_THERMOSTAT: list(thermostats),
        CONF_TEMPERATURE_SENSOR: SENSOR_ID,
    }


async def _submit_quick(hass, quick_input):
    """Open the quick step, submit ``quick_input`` and return the result."""
    form = await open_setup_mode(hass, "quick")
    assert form["step_id"] == "quick", form
    return await hass.config_entries.flow.async_configure(form["flow_id"], quick_input)


async def _run_quick_flow(hass, quick_input) -> tuple[list[str], ConfigEntry]:
    """Run menu, quick step and confirm step; return the shown steps and the entry."""
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    shown = [menu["step_id"]]
    result = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": "quick"}
    )
    while result["type"] is FlowResultType.FORM:
        shown.append(result["step_id"])
        submission = quick_input if result["step_id"] == "quick" else {}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], submission
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return shown, result["result"]


async def _remove(hass, entry) -> None:
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()


def _stored_advanced(entry, index: int = 0) -> Mapping[str, object]:
    advanced = entry.options[CONF_THERMOSTAT][index]["advanced"]
    assert isinstance(advanced, Mapping)
    return advanced


def _all_keys(value: object) -> set[str]:
    """Return every mapping key anywhere in a stored value."""
    if isinstance(value, Mapping):
        return {str(key) for key in value} | {
            key for item in value.values() for key in _all_keys(item)
        }
    if isinstance(value, list):
        return {key for item in value for key in _all_keys(item)}
    return set()


async def test_the_first_step_is_a_menu_with_quick_before_full(hass):
    """The config flow opens on the setup mode menu, the quick step first."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )

    assert result["type"] is FlowResultType.MENU, result
    assert result["step_id"] == "menu"
    assert list(result["menu_options"]) == ["quick", "full"]


async def test_quick_creates_an_entry_shaped_like_a_full_entry(hass, fake_trv):
    """Menu, quick and confirm create the entry; the advanced step is skipped."""
    set_room_sensor(hass, 19.0)
    full_entry = await run_full_flow(hass, _full_input(TRV_ID))
    full_options = dict(full_entry.options)
    await _remove(hass, full_entry)

    shown, entry = await _run_quick_flow(hass, _quick_input(TRV_ID))

    assert shown == ["menu", "quick", "quick_confirm"]
    assert entry.title == ENTRY_NAME
    assert entry.data == {}
    assert entry.options.keys() == full_options.keys()
    (quick_trv,) = entry.options[CONF_THERMOSTAT]
    (full_trv,) = full_options[CONF_THERMOSTAT]
    assert quick_trv.keys() == full_trv.keys()
    assert quick_trv["advanced"].keys() == full_trv["advanced"].keys()


async def test_quick_entry_keeps_the_full_entrys_values_it_does_not_derive(
    hass, fake_trv
):
    """A setting the quick step does not derive holds the full flow's default."""
    set_room_sensor(hass, 19.0)
    full_entry = await run_full_flow(hass, _full_input(TRV_ID))
    full_options = dict(full_entry.options)
    await _remove(hass, full_entry)

    _shown, entry = await _run_quick_flow(hass, _quick_input(TRV_ID))

    assert {key: entry.options[key] for key in NOT_DERIVED_ROOM_SETTINGS} == {
        key: full_options[key] for key in NOT_DERIVED_ROOM_SETTINGS
    }
    quick_advanced = _stored_advanced(entry)
    full_advanced = full_options[CONF_THERMOSTAT][0]["advanced"]
    assert {key: quick_advanced[key] for key in NOT_DERIVED_TRV_SETTINGS} == {
        key: full_advanced[key] for key in NOT_DERIVED_TRV_SETTINGS
    }


async def test_quick_entry_stores_no_setup_mode_room_type_or_room_size(hass, fake_trv):
    """The quick answers derive the settings and are not stored themselves."""
    set_room_sensor(hass, 19.0)

    _shown, entry = await _run_quick_flow(
        hass, _quick_input(TRV_ID, room_type="bathroom", room_size="large")
    )

    assert not NOT_STORED & _all_keys(dict(entry.options))
    assert entry.version == ConfigFlow.VERSION == 18
    assert entry.minor_version == ConfigFlow.MINOR_VERSION == 2


async def test_quick_form_requires_the_room_temperature_sensor(hass, fake_trv):
    """The room temperature sensor is a required field next to name and TRVs."""
    set_room_sensor(hass, 19.0)
    form = await open_setup_mode(hass, "quick")

    assert set(QUICK_FIELDS) <= {str(marker) for marker in form["data_schema"].schema}
    (sensor_marker,) = [
        marker
        for marker in form["data_schema"].schema
        if marker == CONF_TEMPERATURE_SENSOR
    ]
    assert isinstance(sensor_marker, vol.Required)
    without_sensor = _quick_input(TRV_ID)
    del without_sensor[CONF_TEMPERATURE_SENSOR]
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(form["flow_id"], without_sensor)


async def test_quick_form_defaults_the_room_size_to_learning(hass, fake_trv):
    """The room size "Learn automatically" is preselected."""
    form = await open_setup_mode(hass, "quick")

    assert form_default(form, "room_size") == "auto"


async def test_quick_entry_stores_the_room_sensor_under_the_user_step_key(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)

    _shown, entry = await _run_quick_flow(hass, _quick_input(TRV_ID))

    assert entry.options[CONF_TEMPERATURE_SENSOR] == SENSOR_ID


async def test_quick_entry_stores_the_cooler(hass):
    await build_devices(hass, GENERIC_HEAT_TRV, SPARE_HEAT_TRV)
    set_room_sensor(hass, 19.0)

    _shown, entry = await _run_quick_flow(
        hass, _quick_input(TRV_ID, **{CONF_COOLER: SPARE_TRV_ID})
    )

    assert entry.options[CONF_COOLER] == SPARE_TRV_ID


@pytest.mark.parametrize(
    ("overrides", "errors", "placeholder"),
    [
        ({"name": ""}, {"base": "no_name"}, None),
        ({CONF_THERMOSTAT: []}, {CONF_THERMOSTAT: "no_heater"}, None),
        (
            {CONF_THERMOSTAT: ["climate.not_there"]},
            {CONF_THERMOSTAT: "trv_not_found"},
            ("trv", "climate.not_there"),
        ),
        (
            {CONF_THERMOSTAT: [FAN_ONLY_ID]},
            {CONF_THERMOSTAT: "trv_no_target_temperature"},
            ("trv", FAN_ONLY_ID),
        ),
        (
            {CONF_COOLER: FAN_ONLY_ID},
            {CONF_COOLER: "cooler_no_target_temperature"},
            ("cooler", FAN_ONLY_ID),
        ),
    ],
    ids=["no-name", "no-heater", "trv-not-found", "unusable-trv", "unusable-cooler"],
)
async def test_quick_form_reports_the_user_step_errors(
    hass, fake_trv, overrides, errors, placeholder
):
    """The quick step sends a submission back with the user step's errors."""
    set_room_sensor(hass, 19.0)
    hass.states.async_set(FAN_ONLY_ID, "fan_only", {"supported_features": 0})

    result = await _submit_quick(hass, _quick_input(TRV_ID) | overrides)

    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "quick"
    assert result["errors"] == errors
    if placeholder is not None:
        key, value = placeholder
        assert result["description_placeholders"][key] == value


async def test_quick_form_keeps_the_submission_after_an_error(hass, fake_trv):
    """A form sent back carries what the user picked."""
    set_room_sensor(hass, 19.0)

    result = await _submit_quick(
        hass, _quick_input(TRV_ID, name="", room_type="kitchen", room_size="small")
    )

    suggested = {
        str(marker): marker.description["suggested_value"]
        for marker in result["data_schema"].schema
        if marker.description and "suggested_value" in marker.description
    }
    assert suggested[CONF_THERMOSTAT] == [TRV_ID]
    assert suggested["room_type"] == "kitchen"
    assert suggested["room_size"] == "small"


async def test_quick_form_accepts_an_unavailable_cooler(hass, fake_trv):
    """An unavailable climate is not judged by its features, as in the user step."""
    set_room_sensor(hass, 19.0)
    hass.states.async_set(FAN_ONLY_ID, STATE_UNAVAILABLE, {"supported_features": 0})

    result = await _submit_quick(hass, _quick_input(TRV_ID, cooler=FAN_ONLY_ID))

    assert result["step_id"] == "quick_confirm", result


async def test_quick_aborts_for_a_trv_another_entry_controls(hass, fake_trv):
    """A TRV in use by another entry aborts the quick step as it aborts the user step."""
    set_room_sensor(hass, 19.0)
    await _run_quick_flow(hass, _quick_input(TRV_ID, name="First room"))

    result = await _submit_quick(hass, _quick_input(TRV_ID, name="Second room"))

    assert result["type"] is FlowResultType.ABORT, result
    assert result["reason"] == "trv_in_use"
    assert result["description_placeholders"]["trv"] == TRV_ID


async def test_quick_mixed_room_stores_each_trvs_own_calibration(hass):
    """An offset TRV and a valve TRV in one room each get their own calibration.

    The simulated devices are registered by the test integration, so the flow
    reads the integration a real Zigbee2MQTT head belongs to.
    """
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
        _shown, entry = await _run_quick_flow(
            hass, _quick_input(TRV_ID, SPARE_TRV_ID, room_size="large")
        )

    offset_trv, valve_trv = (_stored_advanced(entry, index) for index in (0, 1))
    assert offset_trv[CONF_CALIBRATION] == CalibrationOutput.LOCAL_BASED
    assert valve_trv[CONF_CALIBRATION] == CalibrationOutput.DIRECT_VALVE_BASED
    for advanced in (offset_trv, valve_trv):
        assert advanced[CONF_CALIBRATION_MODE] == CalibrationMode.MPC_V2_CALIBRATION
        assert advanced[CONF_MPC_V2_PLANT_PRESET] == MpcV2PlantPreset.LARGE_ROOM
    assert [trv["trv"] for trv in entry.options[CONF_THERMOSTAT]] == [
        TRV_ID,
        SPARE_TRV_ID,
    ]


async def test_quick_unidentified_trv_gets_target_temperature_with_mpc_v2(
    hass, fake_trv
):
    """A TRV without a detected channel is calibrated through its setpoint."""
    set_room_sensor(hass, 19.0)

    _shown, entry = await _run_quick_flow(hass, _quick_input(TRV_ID))

    advanced = _stored_advanced(entry)
    assert advanced[CONF_CALIBRATION] == CalibrationOutput.TARGET_TEMP_BASED
    assert advanced[CONF_CALIBRATION_MODE] == CalibrationMode.MPC_V2_CALIBRATION
    assert advanced[CONF_MPC_V2_PLANT_PRESET] == MpcV2PlantPreset.AUTO


async def test_quick_facts_of_a_trv_without_a_state_offer_the_off_mode(hass):
    """A TRV whose modes are unknown gets no min-temperature switch from quick."""
    er.async_get(hass).async_get_or_create(
        "climate", "generic_thermostat", "late_trv", suggested_object_id="late_trv"
    )
    flow = ConfigFlow()
    flow.hass = hass
    trv, _model = await _new_trv_draft(flow, "climate.late_trv")

    assert await _quick_trv_facts(flow, trv) == TrvFacts(offers_off_mode=True)


async def test_quick_facts_of_a_reporting_trv_are_the_detected_facts(hass, fake_trv):
    """A TRV that reports its modes keeps the facts the advanced step detects."""
    flow = ConfigFlow()
    flow.hass = hass
    trv, _model = await _new_trv_draft(flow, TRV_ID)

    _channels, facts = await _detected_channels_and_facts(flow, trv, new_entry=True)
    assert await _quick_trv_facts(flow, trv) == facts
