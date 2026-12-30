"""Each write to a device carries the context of what caused it.

Home Assistant traces a state change back to its cause through the context it
carries. A target the user sets reaches the device under a context that names
the user's call as its parent, so the device's history and the logbook lead
back to who moved it. The write carries no user of its own, so a service
Home Assistant reserves for administrators still takes a write a household
member's change caused. A cycle nothing asked for writes under a context of
its own, without a parent.
"""

from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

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
from .device_profiles import COOLER_ID, GENERIC_HEAT_TRV, SEPARATE_COOLER


@pytest.fixture(autouse=True)
def _no_write_budget():
    """Let a write follow the previous one without waiting out the budget."""
    with patch(WRITE_BUDGET, 0.0):
        yield


async def _room(hass):
    """Set up a room with one TRV and let it settle."""
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    return bt, device


async def test_a_users_target_reaches_the_device_named_after_the_users_call(
    hass, hass_admin_user
):
    """The device's state names the user's call as parent, without the user."""
    bt, device = await _room(hass)
    call = Context(user_id=hass_admin_user.id)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {"entity_id": BT_ENTITY, "temperature": 23.0},
        blocking=True,
        context=call,
    )
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states and (device.native_target_temperature or 0.0) >= 23.0
        ),
    )

    written = hass.states.get(device.entity_id).context
    assert written.parent_id == call.id
    assert written.user_id is None
    assert written in bt.command_contexts


async def test_a_cycle_nothing_asked_for_writes_under_a_context_of_its_own(hass):
    """A room reading moves the device under a context without user or parent."""
    bt, device = await _room(hass)
    before = device.native_target_temperature

    set_room_sensor(hass, 15.0)
    assert await wait_for(
        hass,
        lambda: not bt.ignore_states and device.native_target_temperature != before,
    )

    written = hass.states.get(device.entity_id).context
    assert written.user_id is None
    assert written.parent_id is None
    assert written in bt.command_contexts


async def test_a_write_between_cycles_answers_no_earlier_call(hass, hass_admin_user):
    """Once the cycle that answered a user's call ends, BT's context is its own."""
    bt, device = await _room(hass)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {"entity_id": BT_ENTITY, "temperature": 23.0},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and (device.native_target_temperature or 0.0) >= 23.0
            and bt.control_cycle_started_monotonic is None
        ),
    )

    between = bt.context
    assert between is not None
    assert between.user_id is None
    assert between.parent_id is None
    assert between in bt.command_contexts


@pytest.mark.parametrize(
    "switch_suffix",
    [
        pytest.param("{trv}_release", id="one_trv"),
        pytest.param("release_devices", id="all_devices"),
    ],
)
async def test_taking_a_trv_back_writes_under_the_switch_call(
    hass, hass_admin_user, switch_suffix
):
    """The cycle a release switch asks for answers the switch's call."""
    bt, device = await _room(hass)
    switch_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{bt.unique_id}_{switch_suffix.format(trv=device.entity_id)}"
    )
    assert switch_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {"entity_id": BT_ENTITY, "temperature": 24.0},
        blocking=True,
    )
    call = Context(user_id=hass_admin_user.id)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch_id}, blocking=True, context=call
    )

    assert await wait_for(
        hass, lambda: hass.states.get(device.entity_id).context.parent_id == call.id
    )


async def test_releasing_the_devices_publishes_the_room_under_the_switch_call(
    hass, hass_admin_user
):
    """The room's state after the devices are released names the switch's call."""
    bt, _device = await _room(hass)
    switch_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{bt.unique_id}_release_devices"
    )
    assert switch_id is not None
    call = Context(user_id=hass_admin_user.id)

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True, context=call
    )

    room = hass.states.get(BT_ENTITY)
    assert room.attributes["devices_released"] is True
    assert room.context.id == call.id


async def test_a_heat_preset_number_writes_under_the_numbers_call(
    hass, hass_admin_user
):
    """The cycle the active preset's number asks for answers the number's call."""
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    data = dict(make_entry(GENERIC_HEAT_TRV).data)
    data["presets"] = ["away"]
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        "set_preset_mode",
        {"entity_id": BT_ENTITY, "preset_mode": "away"},
        blocking=True,
    )
    number_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{bt.unique_id}_preset_away"
    )
    assert number_id is not None
    call = Context(user_id=hass_admin_user.id)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": number_id, "value": 24.0},
        blocking=True,
        context=call,
    )

    assert await wait_for(
        hass, lambda: hass.states.get(device.entity_id).context.parent_id == call.id
    )


@pytest.mark.parametrize("device_role", [SEPARATE_COOLER], indirect=True)
async def test_a_cool_preset_number_writes_under_the_numbers_call(
    hass, hass_admin_user, device_role
):
    """The cycle the active preset's cooling number asks for answers its call."""
    set_room_sensor(hass, 28.0)
    entry = make_entry(device_role.scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    for service, data in (
        ("set_hvac_mode", {"hvac_mode": HVACMode.HEAT_COOL}),
        ("set_preset_mode", {"preset_mode": "comfort"}),
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN, service, {"entity_id": BT_ENTITY} | data, blocking=True
        )
    await hass.async_block_till_done()
    number_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{bt.unique_id}_preset_comfort_cool"
    )
    assert number_id is not None
    call = Context(user_id=hass_admin_user.id)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": number_id, "value": 23.0},
        blocking=True,
        context=call,
    )

    assert bt.cool_target_temperature == 23.0
    assert await wait_for(
        hass, lambda: hass.states.get(COOLER_ID).context.parent_id == call.id
    )
