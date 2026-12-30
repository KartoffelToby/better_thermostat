"""The quick step's sensor section and its room-level settings.

The optional sensors sit in a collapsible section; the room temperature
sensor stays a required field outside it. The room type derives tolerance,
the window and door delays and the summer cutoff, stored in the system unit.
"""

from homeassistant.data_entry_flow import FlowResultType, section
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import probatio as vol
import pytest

from custom_components.better_thermostat.utils.const import (
    CONF_DOOR_OFF_DELAY,
    CONF_DOOR_OFF_DELAY_AFTER,
    CONF_DOOR_SENSORS,
    CONF_FLOW_TEMPERATURE_SENSOR,
    CONF_HUMIDITY_SENSOR,
    CONF_OFF_TEMPERATURE,
    CONF_OUTDOOR_SENSOR,
    CONF_PRESETS,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CONF_TOLERANCE,
    CONF_WEATHER,
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
    CONF_WINDOW_SENSORS,
)

from .conftest import SENSOR_ID, set_room_sensor
from .device_profiles import TRV_ID
from .setup_mode import NOT_DERIVED_ROOM_SETTINGS, open_setup_mode, run_full_flow

SECTION_KEY = "sensors"
SECTION_FIELDS = {
    CONF_HUMIDITY_SENSOR,
    CONF_WINDOW_SENSORS,
    CONF_DOOR_SENSORS,
    CONF_OUTDOOR_SENSOR,
    CONF_FLOW_TEMPERATURE_SENSOR,
    CONF_WEATHER,
    "persons",
    "presence_sensors",
}
PICKED_SENSORS = {
    CONF_HUMIDITY_SENSOR: "sensor.bathroom_humidity",
    CONF_WINDOW_SENSORS: "binary_sensor.bathroom_window",
    CONF_DOOR_SENSORS: "binary_sensor.bathroom_door",
    CONF_OUTDOOR_SENSOR: "sensor.garden_temperature",
    CONF_WEATHER: "weather.home",
}
DEFAULT_OFF_TEMPERATURE = 20


def _quick_input(sensors: dict[str, str] | None = None, **overrides):
    """Return a quick submission for the TRV, with ``sensors`` in the section."""
    submission: dict[str, object] = {
        "name": "Quick room",
        CONF_THERMOSTAT: [TRV_ID],
        CONF_TEMPERATURE_SENSOR: SENSOR_ID,
        "room_type": "living",
        "room_size": "auto",
    } | overrides
    if sensors is not None:
        submission[SECTION_KEY] = sensors
    return submission


async def _create_quick_entry(hass, submission):
    """Run menu, quick step and confirm step; return the created entry."""
    form = await open_setup_mode(hass, "quick")
    result = await hass.config_entries.flow.async_configure(form["flow_id"], submission)
    while result["type"] is FlowResultType.FORM:
        assert result["step_id"] == "quick_confirm", result
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return result["result"]


async def test_quick_form_groups_the_optional_sensors_in_a_collapsed_section(
    hass, fake_trv
):
    form = await open_setup_mode(hass, "quick")

    schema = form["data_schema"].schema
    (section_marker,) = [marker for marker in schema if marker == SECTION_KEY]
    sensors = schema[section_marker]
    assert isinstance(sensors, section)
    assert sensors.options["collapsed"] is True
    assert {str(marker) for marker in sensors.schema.schema} == SECTION_FIELDS
    assert all(isinstance(marker, vol.Optional) for marker in sensors.schema.schema)


async def test_the_room_temperature_sensor_stays_required_outside_the_section(
    hass, fake_trv
):
    form = await open_setup_mode(hass, "quick")

    schema = form["data_schema"].schema
    (marker,) = [marker for marker in schema if marker == CONF_TEMPERATURE_SENSOR]
    assert isinstance(marker, vol.Required)
    section_schema = schema[next(key for key in schema if key == SECTION_KEY)].schema
    assert CONF_TEMPERATURE_SENSOR not in {str(key) for key in section_schema.schema}


async def test_each_picked_sensor_is_stored_under_the_user_step_key(hass, fake_trv):
    set_room_sensor(hass, 19.0)

    entry = await _create_quick_entry(hass, _quick_input(PICKED_SENSORS))

    assert {key: entry.options[key] for key in PICKED_SENSORS} == PICKED_SENSORS
    assert SECTION_KEY not in entry.options


async def test_a_submission_without_the_section_stores_no_sensor(hass, fake_trv):
    set_room_sensor(hass, 19.0)

    entry = await _create_quick_entry(hass, _quick_input())

    assert {entry.options[key] for key in PICKED_SENSORS} == {None}


@pytest.mark.parametrize(
    ("room_type", "tolerance", "window_delays", "door_delays"),
    [
        ("bathroom", 0.1, (60, 60), (150, 90)),
        ("living", 0.3, (120, 180), (150, 90)),
        ("kitchen", 0.3, (120, 180), (150, 90)),
    ],
)
async def test_the_room_type_derives_tolerance_and_delays(
    hass, fake_trv, room_type, tolerance, window_delays, door_delays
):
    set_room_sensor(hass, 19.0)

    entry = await _create_quick_entry(hass, _quick_input(room_type=room_type))

    assert entry.options[CONF_TOLERANCE] == tolerance
    assert (
        entry.options[CONF_WINDOW_OFF_DELAY],
        entry.options[CONF_WINDOW_OFF_DELAY_AFTER],
    ) == window_delays
    assert (
        entry.options[CONF_DOOR_OFF_DELAY],
        entry.options[CONF_DOOR_OFF_DELAY_AFTER],
    ) == door_delays


@pytest.mark.parametrize(
    ("room_type", "outdoor", "summer_cutoff"),
    [
        ("bathroom", {CONF_OUTDOOR_SENSOR: "sensor.garden_temperature"}, 17),
        ("living", {CONF_OUTDOOR_SENSOR: "sensor.garden_temperature"}, 16),
        ("bathroom", {CONF_WEATHER: "weather.home"}, 17),
        ("bedroom", {CONF_WEATHER: "weather.home"}, 16),
    ],
)
async def test_an_outdoor_source_sets_the_summer_cutoff(
    hass, fake_trv, room_type, outdoor, summer_cutoff
):
    set_room_sensor(hass, 19.0)

    entry = await _create_quick_entry(hass, _quick_input(outdoor, room_type=room_type))

    assert entry.options[CONF_OFF_TEMPERATURE] == summer_cutoff


@pytest.mark.parametrize("room_type", ["bathroom", "living"])
async def test_without_an_outdoor_source_the_summer_cutoff_keeps_the_user_step_default(
    hass, fake_trv, room_type
):
    set_room_sensor(hass, 19.0)

    entry = await _create_quick_entry(
        hass,
        _quick_input(
            {CONF_WINDOW_SENSORS: "binary_sensor.window"}, room_type=room_type
        ),
    )

    assert entry.options[CONF_OFF_TEMPERATURE] == DEFAULT_OFF_TEMPERATURE


@pytest.mark.parametrize(
    ("room_type", "tolerance"), [("bathroom", 0.18), ("living", 0.54)]
)
async def test_a_fahrenheit_system_stores_the_converted_tolerance_and_cutoff(
    hass, fake_trv, room_type, tolerance
):
    hass.config.units = US_CUSTOMARY_SYSTEM
    set_room_sensor(hass, 66.0, "°F")
    outdoor = {CONF_WEATHER: "weather.home"}

    entry = await _create_quick_entry(hass, _quick_input(outdoor, room_type=room_type))

    assert entry.options[CONF_TOLERANCE] == tolerance
    assert entry.options[CONF_OFF_TEMPERATURE] == (
        63 if room_type == "bathroom" else 61
    )


async def test_a_fahrenheit_system_without_an_outdoor_source_keeps_the_default(
    hass, fake_trv
):
    hass.config.units = US_CUSTOMARY_SYSTEM
    set_room_sensor(hass, 66.0, "°F")

    entry = await _create_quick_entry(hass, _quick_input())

    assert entry.options[CONF_OFF_TEMPERATURE] == 68


async def test_the_other_room_settings_keep_the_user_step_defaults(hass, fake_trv):
    set_room_sensor(hass, 19.0)
    full = await run_full_flow(
        hass,
        {
            "name": "Full room",
            CONF_THERMOSTAT: [TRV_ID],
            CONF_TEMPERATURE_SENSOR: SENSOR_ID,
        },
    )
    full_options = dict(full.options)
    await hass.config_entries.async_remove(full.entry_id)
    await hass.async_block_till_done()

    entry = await _create_quick_entry(
        hass, _quick_input(PICKED_SENSORS, room_type="bathroom")
    )

    assert {key: entry.options[key] for key in NOT_DERIVED_ROOM_SETTINGS} == {
        key: full_options[key] for key in NOT_DERIVED_ROOM_SETTINGS
    }
    assert entry.options[CONF_PRESETS] == ["eco"]


async def test_a_form_sent_back_keeps_the_picked_sensors(hass, fake_trv):
    set_room_sensor(hass, 19.0)
    form = await open_setup_mode(hass, "quick")

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], _quick_input(PICKED_SENSORS, name="")
    )

    assert result["step_id"] == "quick"
    assert result["errors"] == {"base": "no_name"}
    schema = result["data_schema"].schema
    sensors = schema[next(key for key in schema if key == SECTION_KEY)]
    suggested = {
        str(marker): marker.description["suggested_value"]
        for marker in sensors.schema.schema
        if marker.description and "suggested_value" in marker.description
    }
    assert suggested == PICKED_SENSORS
