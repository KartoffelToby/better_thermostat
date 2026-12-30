"""A new entry suggests the outdoor sensor and weather entity the others use.

The suggestion comes from the entries that exist: the value most of them store
wins, a tie goes to the newest entry, and an entity Home Assistant no longer
knows is never offered. It is a suggested value on the form field, so the user
can clear it. The options flow of an existing entry shows its stored values.
"""

from datetime import UTC, datetime, timedelta

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.better_thermostat.utils.const import (
    CONF_FLOW_TEMPERATURE_SENSOR,
    CONF_OUTDOOR_SENSOR,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CONF_WEATHER,
)

from .conftest import (
    DOMAIN,
    SENSOR_ID,
    form_default,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, TRV_ID
from .setup_mode import open_full_user_form, open_setup_mode

SECTION_KEY = "sensors"
OUTDOOR_A = "sensor.outdoor_a"
OUTDOOR_B = "sensor.outdoor_b"
WEATHER_1 = "weather.home_one"
WEATHER_2 = "weather.home_two"
START = datetime(2026, 1, 1, tzinfo=UTC)


def _add_entry(hass, day: int, **settings: str | None) -> None:
    """Add an entry created on ``day`` that stores ``settings`` in its options."""
    MockConfigEntry(
        domain=DOMAIN,
        version=18,
        minor_version=2,
        title=f"Existing {day}",
        options=settings,
        created_at=START + timedelta(days=day),
    ).add_to_hass(hass)


def _exist(hass, *entity_ids: str) -> None:
    for entity_id in entity_ids:
        hass.states.async_set(entity_id, "10")


def _suggestion(form, key: str) -> object:
    """Return the suggested value of ``key`` in the form, or ``None`` without one."""
    schema = form["data_schema"].schema
    fields = schema
    for marker in schema:
        if marker == SECTION_KEY:
            fields = schema[marker].schema.schema
    for marker in fields:
        if marker == key:
            description = getattr(marker, "description", None) or {}
            return description.get("suggested_value")
    raise AssertionError(f"step {form['step_id']} publishes no field {key!r}")


async def _quick_form(hass):
    return await open_setup_mode(hass, "quick")


async def _full_form(hass):
    return await open_full_user_form(hass)


async def test_the_outdoor_sensor_most_entries_use_is_suggested(hass):
    _exist(hass, OUTDOOR_A, OUTDOOR_B)
    for day in (1, 2, 3):
        _add_entry(hass, day, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    _add_entry(hass, 4, **{CONF_OUTDOOR_SENSOR: OUTDOOR_B})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_A


async def test_a_tie_suggests_the_weather_entity_of_the_newest_entry(hass):
    _exist(hass, WEATHER_1, WEATHER_2)
    _add_entry(hass, 1, **{CONF_WEATHER: WEATHER_1})
    _add_entry(hass, 2, **{CONF_WEATHER: WEATHER_2})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_WEATHER) == WEATHER_2


async def test_the_creation_time_decides_a_tie_not_the_order_of_the_entries(hass):
    _exist(hass, WEATHER_1, WEATHER_2)
    _add_entry(hass, 5, **{CONF_WEATHER: WEATHER_2})
    _add_entry(hass, 1, **{CONF_WEATHER: WEATHER_1})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_WEATHER) == WEATHER_2


async def test_outdoor_sensor_and_weather_are_chosen_independently(hass):
    _exist(hass, OUTDOOR_A, OUTDOOR_B, WEATHER_1, WEATHER_2)
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    _add_entry(hass, 2, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    _add_entry(hass, 3, **{CONF_OUTDOOR_SENSOR: OUTDOOR_B, CONF_WEATHER: WEATHER_1})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_A
    assert _suggestion(form, CONF_WEATHER) == WEATHER_1


async def test_the_flow_sensor_of_the_other_entries_is_suggested(hass):
    """The rooms of one heating system share its flow sensor."""
    _exist(hass, "sensor.flow")
    _add_entry(hass, 1, **{CONF_FLOW_TEMPERATURE_SENSOR: "sensor.flow"})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_FLOW_TEMPERATURE_SENSOR) == "sensor.flow"


async def test_an_entity_missing_from_home_assistant_is_never_suggested(hass):
    _exist(hass, OUTDOOR_B, WEATHER_1, WEATHER_2)
    for day in (1, 2, 3):
        _add_entry(hass, day, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    _add_entry(hass, 4, **{CONF_OUTDOOR_SENSOR: OUTDOOR_B})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_B


async def test_without_a_live_candidate_nothing_is_suggested(hass):
    for day in (1, 2):
        _add_entry(hass, day, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) is None


async def test_a_registered_entity_without_a_state_is_still_suggested(hass):
    er.async_get(hass).async_get_or_create(
        "sensor", "test", "a", suggested_object_id="outdoor_a"
    )
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_A


async def test_the_only_weather_entity_is_suggested_without_an_entry(hass):
    _exist(hass, WEATHER_1)

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_WEATHER) == WEATHER_1


async def test_two_weather_entities_and_no_entry_suggest_none(hass):
    _exist(hass, WEATHER_1, WEATHER_2)

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_WEATHER) is None


async def test_the_only_weather_entity_replaces_a_candidate_that_is_gone(hass):
    _exist(hass, WEATHER_2)
    _add_entry(hass, 1, **{CONF_WEATHER: WEATHER_1})

    form = await _quick_form(hass)

    assert _suggestion(form, CONF_WEATHER) == WEATHER_2


async def test_the_user_step_of_a_new_entry_shows_the_suggestion(hass):
    _exist(hass, OUTDOOR_A, WEATHER_1)
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A, CONF_WEATHER: WEATHER_1})

    form = await _full_form(hass)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_A
    assert _suggestion(form, CONF_WEATHER) == WEATHER_1


async def test_the_options_flow_keeps_the_stored_values_of_the_entry(hass, fake_trv):
    set_room_sensor(hass, 19.0)
    _exist(hass, OUTDOOR_A, OUTDOOR_B, WEATHER_1, WEATHER_2)
    for day in (1, 2, 3):
        _add_entry(
            hass, day, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A, CONF_WEATHER: WEATHER_1}
        )
    base = make_entry(GENERIC_HEAT_TRV)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=18,
        title=base.title,
        data={**base.data, CONF_OUTDOOR_SENSOR: OUTDOOR_B, CONF_WEATHER: WEATHER_2},
    )
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    form = await hass.config_entries.options.async_init(entry.entry_id)

    assert form_default(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_B
    assert form_default(form, CONF_WEATHER) == WEATHER_2


async def test_the_options_flow_of_an_entry_without_them_suggests_nothing(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)
    _exist(hass, OUTDOOR_A, WEATHER_1)
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A, CONF_WEATHER: WEATHER_1})
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    form = await hass.config_entries.options.async_init(entry.entry_id)

    assert _suggestion(form, CONF_OUTDOOR_SENSOR) is None
    assert _suggestion(form, CONF_WEATHER) is None


async def test_a_cleared_suggestion_creates_a_quick_entry_without_it(hass, fake_trv):
    set_room_sensor(hass, 19.0)
    _exist(hass, OUTDOOR_A)
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    form = await _quick_form(hass)
    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_A

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            "name": "Quick room",
            CONF_THERMOSTAT: [TRV_ID],
            CONF_TEMPERATURE_SENSOR: SENSOR_ID,
            SECTION_KEY: {},
            "room_type": "living",
            "room_size": "auto",
        },
    )
    while result["type"] is FlowResultType.FORM:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["result"].options[CONF_OUTDOOR_SENSOR] is None


async def test_a_cleared_suggestion_stays_cleared_after_a_quick_validation_error(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)
    _exist(hass, OUTDOOR_A)
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    form = await _quick_form(hass)

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            "name": "Quick room",
            CONF_THERMOSTAT: ["climate.not_there"],
            CONF_TEMPERATURE_SENSOR: SENSOR_ID,
            SECTION_KEY: {},
            "room_type": "living",
            "room_size": "auto",
        },
    )

    assert result["errors"] == {CONF_THERMOSTAT: "trv_not_found"}
    assert _suggestion(result, CONF_OUTDOOR_SENSOR) is None


async def test_a_cleared_suggestion_stays_cleared_after_a_user_step_error(
    hass, fake_trv
):
    set_room_sensor(hass, 19.0)
    _exist(hass, OUTDOOR_A)
    _add_entry(hass, 1, **{CONF_OUTDOOR_SENSOR: OUTDOOR_A})
    form = await _full_form(hass)
    assert _suggestion(form, CONF_OUTDOOR_SENSOR) == OUTDOOR_A

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            "name": "Full room",
            CONF_THERMOSTAT: ["climate.not_there"],
            CONF_TEMPERATURE_SENSOR: SENSOR_ID,
        },
    )

    assert result["errors"] == {CONF_THERMOSTAT: "trv_not_found"}
    assert _suggestion(result, CONF_OUTDOOR_SENSOR) is None
