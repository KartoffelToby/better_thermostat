"""Each recorded target change is announced on the bus and in the logbook.

``better_thermostat_target_changed`` carries the thermostat, the cause and
the attributes of the *Last target change* sensor, under the context of the
call or report that caused it, so the logbook names the user or the
automation behind it and an automation can trigger on it.
"""

from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, Event
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant.common import async_capture_events

from custom_components.better_thermostat.logbook import (
    async_describe_events,
    target_change_message,
)
from custom_components.better_thermostat.utils.const import EVENT_TARGET_CHANGED

from .conftest import (
    BT_ENTITY,
    DOMAIN,
    WRITE_BUDGET,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV


async def _room(hass):
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and all(
                trv.system_mode_received and trv.target_temperature_received
                for trv in bt.real_trvs.values()
            )
        ),
    )
    return bt, device


async def test_a_users_target_is_announced_under_the_users_call(hass, hass_admin_user):
    events = async_capture_events(hass, EVENT_TARGET_CHANGED)
    bt, _ = await _room(hass)
    assert events == []
    before = bt.heat_target_temperature
    call = Context(user_id=hass_admin_user.id)

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: BT_ENTITY, "temperature": 23.0},
            blocking=True,
            context=call,
        )
        await hass.async_block_till_done()

    (event,) = events
    assert event.context.id == call.id
    assert event.data["entity_id"] == BT_ENTITY
    assert event.data["cause"] == "set_temperature"
    assert event.data["actor"] == "user"
    assert event.data["heat_target_before"] == before
    assert event.data["heat_target_after"] == 23.0
    assert event.data["temperature_unit"] == "°C"


async def test_a_turn_at_the_trv_is_announced_under_the_report(hass):
    events = async_capture_events(hass, EVENT_TARGET_CHANGED)
    bt, device = await _room(hass)
    turned = bt.heat_target_temperature + 2.0
    report = Context()

    with patch(WRITE_BUDGET, 0.0):
        device._attr_native_target_temperature = turned
        device.async_set_context(report)
        device.async_write_ha_state()
        await hass.async_block_till_done()

    assert await wait_for(hass, lambda: len(events) == 1)
    (event,) = events
    assert event.context.id == report.id
    assert event.data["cause"] == "trv"
    assert event.data["source_entity_id"] == device.entity_id


def _describer(hass):
    described = {}

    def collect(domain, event_type, describe):
        described[(domain, event_type)] = describe

    async_describe_events(hass, collect)
    return described[(DOMAIN, EVENT_TARGET_CHANGED)]


_DATA: dict[str, object] = {
    "entity_id": BT_ENTITY,
    "cause": "trv",
    "actor": "device",
    "heat_target_before": 20.0,
    "heat_target_after": 22.5,
    "cool_target_before": None,
    "cool_target_after": None,
}


async def test_the_logbook_names_the_thermostat_and_the_change(hass):
    await _room(hass)
    await async_get_translations(hass, "en", "entity", {DOMAIN})

    entry = _describer(hass)(Event(EVENT_TARGET_CHANGED, _DATA))

    assert entry == {
        "name": hass.states.get(BT_ENTITY).name,
        "message": (
            "changed the target temperature from 20 °C to 22.5 °C "
            "(Thermostat valve, Device)"
        ),
        "entity_id": BT_ENTITY,
    }


async def test_the_logbook_speaks_the_users_language(hass):
    await _room(hass)
    hass.config.language = "de"
    await async_get_translations(hass, "de", "entity", {DOMAIN})

    entry = _describer(hass)(Event(EVENT_TARGET_CHANGED, _DATA))

    assert entry["message"] == (
        "hat die Solltemperatur von 20 °C auf 22.5 °C geändert "
        "(Thermostatventil, Gerät)"
    )


def test_a_cooling_change_names_the_cooling_target():
    data = _DATA | {
        "cause": "cooler",
        "heat_target_after": 20.0,
        "cool_target_before": 25.0,
        "cool_target_after": 23.0,
    }

    assert target_change_message(data, {}, "°F") == (
        "changed the cooling target from 25 °F to 23 °F (cooler, device)"
    )


def test_a_missing_target_reads_as_a_dash():
    data = _DATA | {"heat_target_before": None}

    assert target_change_message(data, {}, "°C").startswith(
        "changed the target temperature from - to 22.5 °C"
    )


def test_a_thermostat_without_a_state_is_named_by_its_id(hass):
    entry = _describer(hass)(Event(EVENT_TARGET_CHANGED, _DATA))

    assert entry["name"] == BT_ENTITY


async def test_the_logbook_reads_an_event_in_the_unit_it_was_fired_in(hass):
    await _room(hass)

    entry = _describer(hass)(
        Event(EVENT_TARGET_CHANGED, _DATA | {"temperature_unit": "°F"})
    )

    assert entry["message"].startswith(
        "changed the target temperature from 20 °F to 22.5 °F"
    )


def test_a_heating_move_beside_a_cooling_target_names_the_heating_target():
    """With both targets set, the one that moved is the one the sentence names."""
    data = _DATA | {
        "heat_target_before": 20.0,
        "heat_target_after": 21.5,
        "cool_target_before": 24.0,
        "cool_target_after": 24.0,
    }

    assert target_change_message(data, {}, "°C").startswith(
        "changed the target temperature from 20 °C to 21.5 °C"
    )


async def test_an_event_on_a_fahrenheit_system_carries_fahrenheit(hass):
    hass.config.units = US_CUSTOMARY_SYSTEM
    events = async_capture_events(hass, EVENT_TARGET_CHANGED)
    await _room(hass)

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            # 22 °C, on the thermostat's half-degree grid.
            {ATTR_ENTITY_ID: BT_ENTITY, "temperature": 71.6},
            blocking=True,
        )
        await hass.async_block_till_done()

    (event,) = events
    assert event.data["temperature_unit"] == "°F"
    assert event.data["heat_target_after"] == 71.6
