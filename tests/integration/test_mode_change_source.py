"""The thermostat names what last switched its mode or preset, and who did.

The *Last mode change* sensor, the ``better_thermostat_mode_changed`` event
and the logbook do for the HVAC mode and the preset what their target
counterparts do for the target temperature.
"""

from typing import cast
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, Event, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    mock_restore_cache,
)

from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.better_thermostat.logbook import (
    async_describe_events,
    mode_change_message,
)
from custom_components.better_thermostat.utils.const import EVENT_MODE_CHANGED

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
from .device_profiles import GENERIC_HEAT_TRV, ROOM_AC_COOLER, SEPARATE_COOLER


async def _room(hass, presets=("away",)):
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    data = dict(make_entry(GENERIC_HEAT_TRV).data)
    data["presets"] = list(presets)
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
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


def _sensor(hass, bt) -> State:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{bt.unique_id}_mode_change"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def _call(hass, service: str, data: dict[str, object], context: Context):
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {ATTR_ENTITY_ID: BT_ENTITY} | data,
            blocking=True,
            context=context,
        )
        await hass.async_block_till_done()


async def test_a_users_mode_names_the_user(hass, hass_admin_user):
    events = async_capture_events(hass, EVENT_MODE_CHANGED)
    bt, _ = await _room(hass)
    assert events == []
    call = Context(user_id=hass_admin_user.id)

    await _call(hass, SERVICE_SET_HVAC_MODE, {"hvac_mode": HVACMode.OFF}, call)

    state = _sensor(hass, bt)
    assert state.state == "set_hvac_mode"
    assert state.attributes["actor"] == "user"
    assert state.attributes["hvac_mode_before"] == "heat"
    assert state.attributes["hvac_mode_after"] == "off"
    (event,) = events
    assert event.context.id == call.id
    assert event.data["entity_id"] == BT_ENTITY
    assert event.data["cause"] == "set_hvac_mode"


async def test_turning_off_is_a_mode_set(hass):
    bt, _ = await _room(hass)

    await _call(hass, SERVICE_TURN_OFF, {}, Context(parent_id="the-trigger"))

    state = _sensor(hass, bt)
    assert state.state == "set_hvac_mode"
    assert state.attributes["actor"] == "automation"


async def test_a_preset_names_the_preset(hass, hass_admin_user):
    events = async_capture_events(hass, EVENT_MODE_CHANGED)
    bt, _ = await _room(hass)
    call = Context(user_id=hass_admin_user.id)

    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "away"}, call)

    state = _sensor(hass, bt)
    assert state.state == "preset"
    assert state.attributes["actor"] == "user"
    assert state.attributes["user_id"] == hass_admin_user.id
    assert state.attributes["preset_before"] == "none"
    assert state.attributes["preset_after"] == "away"
    (event,) = events
    assert event.context.id == call.id
    assert event.data["cause"] == "preset"


async def test_a_target_that_leaves_the_preset_names_the_target(hass):
    bt, _ = await _room(hass)
    bt.preset_mgr.update_temperature("away", 16.0)
    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "away"}, Context())

    await _call(
        hass, SERVICE_SET_TEMPERATURE, {"temperature": 22.5}, Context(parent_id="x")
    )

    state = _sensor(hass, bt)
    assert state.state == "set_temperature"
    assert state.attributes["actor"] == "automation"
    assert state.attributes["preset_before"] == "away"
    assert state.attributes["preset_after"] == "none"


async def test_a_trv_switched_off_at_the_device_names_the_trv(hass):
    bt, device = await _room(hass)

    with patch(WRITE_BUDGET, 0.0):
        device._attr_hvac_mode = HVACMode.OFF
        device.async_set_context(Context())
        device.async_write_ha_state()
        await hass.async_block_till_done()

    assert await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF)
    state = _sensor(hass, bt)
    assert state.state == "trv"
    assert state.attributes["actor"] == "device"
    assert state.attributes["source_entity_id"] == device.entity_id


async def test_the_diagnostics_list_the_recent_mode_changes(hass, hass_admin_user):
    bt, _ = await _room(hass)
    await _call(
        hass,
        SERVICE_SET_HVAC_MODE,
        {"hvac_mode": HVACMode.OFF},
        Context(user_id=hass_admin_user.id),
    )

    download = await async_get_config_entry_diagnostics(
        hass, hass.config_entries.async_entries(DOMAIN)[0]
    )

    changes = cast("list[dict[str, object]]", download["mode_changes"])
    assert [change["cause"] for change in changes] == ["set_hvac_mode"]
    assert "user_id" not in changes[0]
    assert "context_id" not in changes[0]


async def test_the_last_mode_change_comes_back_after_a_restart(hass):
    mock_restore_cache(
        hass,
        [
            State(
                "sensor.bt_test_last_mode_change",
                "trv",
                {"actor": "device", "options": ["trv"], "hvac_mode_after": "off"},
            )
        ],
    )
    bt, _ = await _room(hass)

    state = _sensor(hass, bt)
    assert state.entity_id == "sensor.bt_test_last_mode_change"
    assert state.state == "trv"
    assert state.attributes["hvac_mode_after"] == "off"
    assert "other" in state.attributes["options"]


def _describer(hass):
    described = {}

    def collect(domain, event_type, describe):
        described[(domain, event_type)] = describe

    async_describe_events(hass, collect)
    return described[(DOMAIN, EVENT_MODE_CHANGED)]


_MODE_DATA: dict[str, object] = {
    "entity_id": BT_ENTITY,
    "cause": "trv",
    "actor": "device",
    "hvac_mode_before": "heat",
    "hvac_mode_after": "off",
    "preset_before": "none",
    "preset_after": "none",
}


async def test_the_logbook_names_a_mode_switch(hass):
    await _room(hass)
    await async_get_translations(hass, "en", "entity", {DOMAIN})
    await async_get_translations(hass, "en", "entity_component", {"climate"})

    entry = _describer(hass)(Event(EVENT_MODE_CHANGED, _MODE_DATA))

    assert entry == {
        "name": hass.states.get(BT_ENTITY).name,
        "message": "switched the mode from Heat to Off (Thermostat valve, Device)",
        "entity_id": BT_ENTITY,
    }


def test_a_preset_change_names_the_preset():
    data = _MODE_DATA | {
        "cause": "preset",
        "actor": "user",
        "hvac_mode_after": "heat",
        "preset_after": "away",
    }

    assert mode_change_message(data, {}) == (
        "changed the preset from none to away (preset, user)"
    )


def test_a_thermostat_without_a_state_is_named_by_its_id(hass):
    entry = _describer(hass)(Event(EVENT_MODE_CHANGED, _MODE_DATA))

    assert entry["name"] == BT_ENTITY


async def test_the_logbook_names_modes_and_presets_in_the_users_language(hass):
    await _room(hass)
    hass.config.language = "de"
    await async_get_translations(hass, "de", "entity", {DOMAIN})
    await async_get_translations(hass, "de", "entity_component", {"climate"})

    mode = _describer(hass)(Event(EVENT_MODE_CHANGED, _MODE_DATA))
    preset = _describer(hass)(
        Event(
            EVENT_MODE_CHANGED,
            _MODE_DATA
            | {"hvac_mode_after": "heat", "preset_after": "away", "cause": "preset"},
        )
    )

    assert mode["message"] == (
        "hat den Modus von Heizen auf Aus umgeschaltet (Thermostatventil, Gerät)"
    )
    assert preset["message"].startswith(
        "hat die Voreinstellung von Ohne auf Abwesend geändert"
    )


async def test_a_mode_set_with_a_target_names_the_target_call(hass):
    bt, _ = await _room(hass)

    await _call(
        hass,
        SERVICE_SET_TEMPERATURE,
        {"temperature": 21.0, "hvac_mode": HVACMode.OFF},
        Context(parent_id="x"),
    )

    state = _sensor(hass, bt)
    assert state.state == "set_temperature"
    assert state.attributes["actor"] == "automation"
    assert state.attributes["hvac_mode_after"] == "off"


async def test_turning_on_is_a_mode_set(hass, hass_admin_user):
    bt, _ = await _room(hass)
    await _call(hass, SERVICE_TURN_OFF, {}, Context())

    await _call(hass, SERVICE_TURN_ON, {}, Context(user_id=hass_admin_user.id))

    state = _sensor(hass, bt)
    assert state.state == "set_hvac_mode"
    assert state.attributes["actor"] == "user"
    assert state.attributes["hvac_mode_after"] == "heat"


async def test_a_room_with_a_cooler_records_the_mode_it_shows(hass):
    """The mode recorded is the one the entity publishes, not the stored intent."""
    await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    set_room_sensor(hass, 22.0)
    entry = make_entry(SEPARATE_COOLER)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _call(hass, SERVICE_SET_HVAC_MODE, {"hvac_mode": HVACMode.OFF}, Context())

    await _call(
        hass, SERVICE_SET_HVAC_MODE, {"hvac_mode": HVACMode.HEAT_COOL}, Context()
    )

    state = _sensor(hass, bt)
    assert hass.states.get(BT_ENTITY).state == "heat_cool"
    assert state.attributes["hvac_mode_after"] == "heat_cool"


def test_a_mode_the_event_does_not_name_reads_as_a_dash():
    data = _MODE_DATA | {"hvac_mode_before": None}

    assert mode_change_message(data, {}).startswith("switched the mode from - to off")
