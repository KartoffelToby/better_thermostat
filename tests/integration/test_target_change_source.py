"""The thermostat names what last moved its target, and who stood behind it.

The *Last target change* sensor shows the cause of the latest move of the
heating or cooling target, and its attributes the actor, the device whose
report caused it and both targets around it. A target that moves "by
itself" then names its source.
"""

import asyncio
from typing import cast
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache

from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.better_thermostat.utils.target_changes import attribute_changes

from .conftest import (
    BT_ENTITY,
    COOLER_RESEND,
    DOMAIN,
    WRITE_BUDGET,
    SimulatedClimate,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import (
    DUAL_ROLE,
    DUAL_ROLE_AC,
    GENERIC_HEAT_TRV,
    ROOM_AC_COOLER,
    SEPARATE_COOLER,
)


def _sensor_id(hass, bt) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{bt.unique_id}_target_change"
    )
    assert entity_id is not None
    return entity_id


async def _room(hass):
    """Set up a room with one TRV and let it settle."""
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)
    return bt, device


async def _settle(hass, bt) -> None:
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


async def _set_target(hass, temperature: float, context: Context) -> None:
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: BT_ENTITY, "temperature": temperature},
            blocking=True,
            context=context,
        )
        await hass.async_block_till_done()


async def _turn(hass, device: SimulatedClimate, temperature: float, context: Context):
    """Publish a new setpoint of the TRV under ``context``."""
    with patch(WRITE_BUDGET, 0.0):
        device._attr_native_target_temperature = temperature
        device.async_set_context(context)
        device.async_write_ha_state()
        await hass.async_block_till_done()


async def test_a_users_target_names_the_user(hass, hass_admin_user):
    bt, _ = await _room(hass)
    before = bt.heat_target_temperature
    call = Context(user_id=hass_admin_user.id)

    await _set_target(hass, 23.0, call)

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "set_temperature"
    assert state.attributes["actor"] == "user"
    assert state.attributes["user_id"] == hass_admin_user.id
    assert state.attributes["context_id"] == call.id
    assert state.attributes["heat_target_before"] == before
    assert state.attributes["heat_target_after"] == 23.0
    assert state.attributes["source_entity_id"] is None


async def test_an_automations_target_names_the_automation(hass):
    bt, _ = await _room(hass)

    await _set_target(hass, 22.0, Context(parent_id="the-trigger"))

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "set_temperature"
    assert state.attributes["actor"] == "automation"
    assert state.attributes["user_id"] is None


async def test_a_turn_at_the_trv_names_the_trv_and_the_device(hass):
    bt, device = await _room(hass)
    turned = bt.heat_target_temperature + 2.0

    await _turn(hass, device, turned, Context())

    assert await wait_for(hass, lambda: bt.heat_target_temperature == turned)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "trv"
    assert state.attributes["actor"] == "device"
    assert state.attributes["source_entity_id"] == device.entity_id
    assert state.attributes["heat_target_after"] == turned


async def test_an_automation_that_sets_the_trv_is_named_behind_the_trv(hass):
    """A setpoint set on the TRV entity reports under the call that set it."""
    bt, device = await _room(hass)
    turned = bt.heat_target_temperature + 2.0

    await _turn(hass, device, turned, Context(parent_id="the-trigger"))

    assert await wait_for(hass, lambda: bt.heat_target_temperature == turned)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "trv"
    assert state.attributes["actor"] == "automation"


async def test_a_preset_names_the_preset(hass, hass_admin_user):
    bt, _ = await _room(hass)
    bt.preset_mgr.update_temperature("away", 16.0)

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_PRESET_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "preset_mode": "away"},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "preset"
    assert state.attributes["actor"] == "user"
    assert state.attributes["heat_target_after"] == 16.0


async def test_the_startup_target_is_no_change(hass):
    bt, _ = await _room(hass)

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "unknown"
    assert bt.target_changes.latest is None


async def test_the_last_change_comes_back_after_a_restart(hass):
    attributes = {"actor": "device", "source_entity_id": "climate.somewhere"}
    mock_restore_cache(
        hass, [State("sensor.bt_test_last_target_change", "trv", attributes)]
    )
    bt, _ = await _room(hass)

    state = hass.states.get(_sensor_id(hass, bt))
    assert _sensor_id(hass, bt) == "sensor.bt_test_last_target_change"
    assert state.state == "trv"
    assert state.attributes["source_entity_id"] == "climate.somewhere"


async def test_a_move_on_a_path_without_a_cause_is_the_thermostats(hass):
    bt, _ = await _room(hass)

    bt.heat_target_temperature = 18.0
    bt.async_write_ha_state()
    await hass.async_block_till_done()

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "other"
    assert state.attributes["actor"] == "better_thermostat"


async def test_a_narrower_range_names_the_range(hass):
    bt, device = await _room(hass)
    with patch(WRITE_BUDGET, 0.0):
        await _set_target(hass, 24.0, Context())
        await _settle(hass, bt)

        device._attr_max_temp = 22.0
        device.async_set_context(Context())
        device.async_write_ha_state()
        await hass.async_block_till_done()

        assert await wait_for(hass, lambda: bt.heat_target_temperature == 22.0)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "range"
    assert state.attributes["actor"] == "better_thermostat"
    assert state.attributes["heat_target_before"] == 24.0


async def test_the_active_presets_number_names_the_preset_temperature(
    hass, hass_admin_user
):
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    data = dict(make_entry(GENERIC_HEAT_TRV).data)
    data["presets"] = ["away"]
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_PRESET_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "preset_mode": "away"},
            blocking=True,
        )
    number_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{bt.unique_id}_preset_away"
    )
    assert number_id is not None

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "number",
            "set_value",
            {ATTR_ENTITY_ID: number_id, "value": 17.5},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "preset_temperature"
    assert state.attributes["actor"] == "user"
    assert state.attributes["heat_target_after"] == 17.5


async def test_a_press_on_the_cooler_names_the_cooler(hass):
    (_, cooler) = await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    set_room_sensor(hass, 27.0)
    entry = make_entry(SEPARATE_COOLER)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "hvac_mode": HVACMode.HEAT_COOL},
            blocking=True,
        )
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: BT_ENTITY,
                "target_temp_low": 20.0,
                "target_temp_high": 25.0,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
    assert await wait_for(hass, lambda: cooler.native_target_temperature == 25.0)

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        cooler._attr_native_target_temperature = 23.0
        cooler.async_set_context(Context())
        cooler.async_write_ha_state()
        await hass.async_block_till_done()

    assert await wait_for(hass, lambda: bt.cool_target_temperature == 23.0)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "cooler"
    assert state.attributes["actor"] == "device"
    assert state.attributes["source_entity_id"] == cooler.entity_id
    assert state.attributes["cool_target_before"] == 25.0


async def test_a_turn_under_bts_own_write_is_the_devices(hass, hass_admin_user):
    """A turn reported under the context of BT's write is not the user's."""
    bt, device = await _room(hass)
    call = Context(user_id=hass_admin_user.id)
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: BT_ENTITY, "temperature": 24.0},
            blocking=True,
            context=call,
        )
        assert await wait_for(
            hass,
            lambda: (
                not bt.ignore_states
                and hass.states.get(device.entity_id).context.parent_id == call.id
            ),
        )
        # A setpoint reported before the device has confirmed the write is
        # not read as a turn, so the turn waits for the confirmation.
        await _settle(hass, bt)
    own = hass.states.get(device.entity_id).context
    assert own in bt.command_contexts
    turned = 26.0

    await _turn(hass, device, turned, own)

    assert await wait_for(hass, lambda: bt.heat_target_temperature == turned)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "trv"
    assert state.attributes["actor"] == "device"
    assert state.attributes["user_id"] is None


async def test_a_restored_change_keeps_only_its_own_attributes(hass):
    mock_restore_cache(
        hass,
        [
            State(
                "sensor.bt_test_last_target_change",
                "trv",
                {"actor": "device", "options": ["trv"], "friendly_name": "old"},
            )
        ],
    )
    bt, _ = await _room(hass)

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.attributes["actor"] == "device"
    assert "other" in state.attributes["options"]
    assert state.attributes["friendly_name"] != "old"


async def test_the_diagnostics_list_the_recent_changes_without_the_user(
    hass, hass_admin_user
):
    bt, device = await _room(hass)
    await _set_target(hass, 23.0, Context(user_id=hass_admin_user.id))
    turned = 25.0
    await _turn(hass, device, turned, Context())
    assert await wait_for(hass, lambda: bt.heat_target_temperature == turned)

    download = await async_get_config_entry_diagnostics(
        hass, hass.config_entries.async_entries(DOMAIN)[0]
    )

    changes = cast("list[dict[str, object]]", download["target_changes"])
    assert [change["cause"] for change in changes] == ["set_temperature", "trv"]
    assert changes[0]["actor"] == "user"
    assert changes[1]["source_entity_id"] == device.entity_id
    assert all(
        "user_id" not in change and "context_id" not in change for change in changes
    )


async def test_a_target_set_while_startup_finishes_is_recorded(hass):
    """A call that arrives once the room takes calls again is no startup value.

    Startup lets calls and reports through before it has subscribed to every
    sensor; a target set in that window is a change like any later one.
    """
    (_device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    reached = asyncio.Event()
    release = asyncio.Event()

    async def held_sensor_wait(_bt) -> None:
        reached.set()
        await release.wait()

    with patch(
        "custom_components.better_thermostat.climate.await_optional_sensors",
        held_sensor_wait,
    ):
        await setup_entry(hass, entry)
        bt = entry.runtime_data.climate
        assert bt is not None
        await asyncio.wait_for(reached.wait(), timeout=10)
        assert not bt.startup_running

        await _set_target(hass, 23.0, Context(parent_id="a-start-automation"))
        release.set()
        await wait_for_startup(hass, entry)

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "set_temperature"
    assert state.attributes["actor"] == "automation"


async def _cooling_room(hass, scenario):
    """Set up a room on ``scenario`` and bring it into cooling at 25 °C."""
    set_room_sensor(hass, 27.0)
    entry = make_entry(scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "hvac_mode": HVACMode.HEAT_COOL},
            blocking=True,
        )
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: BT_ENTITY,
                "target_temp_low": 20.0,
                "target_temp_high": 25.0,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
    return bt


async def _press(hass, device: SimulatedClimate, temperature: float, context: Context):
    """Publish a new setpoint of a device that cools under ``context``."""
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        device._attr_native_target_temperature = temperature
        device.async_set_context(context)
        device.async_write_ha_state()
        await hass.async_block_till_done()


async def test_a_turn_at_a_trv_that_cools_names_the_cooler(hass):
    """A device wired as thermostat and cooler is the cooler while it cools."""
    (device,) = await build_devices(hass, DUAL_ROLE_AC)
    bt = await _cooling_room(hass, DUAL_ROLE)
    assert await wait_for(
        hass,
        lambda: (
            device.hvac_mode == HVACMode.COOL
            and device.native_target_temperature == 25.0
        ),
    )

    await _press(hass, device, 23.0, Context())

    assert await wait_for(hass, lambda: bt.cool_target_temperature == 23.0)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "cooler"
    assert state.attributes["actor"] == "device"
    assert state.attributes["source_entity_id"] == device.entity_id
    assert state.attributes["cool_target_before"] == 25.0
    assert state.attributes["cool_target_after"] == 23.0


async def test_a_cooler_back_off_seeds_the_cool_target_as_the_cooler(hass):
    """The preset fills the cooling target a cooler back in OFF leaves unknown."""
    (_, cooler) = await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    cooler.set_available(False)
    set_room_sensor(hass, 22.0)
    entry = make_entry(SEPARATE_COOLER)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert bt.cool_target_temperature is None

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        cooler._attr_hvac_mode = HVACMode.OFF
        cooler.async_set_context(Context())
        cooler.set_available(True)
        await hass.async_block_till_done()

    assert await wait_for(hass, lambda: bt.cool_target_temperature is not None)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "cooler"
    assert state.attributes["source_entity_id"] == cooler.entity_id
    assert state.attributes["cool_target_before"] is None


async def test_a_cooler_back_with_a_setpoint_seeds_the_cool_target_as_the_cooler(hass):
    """A cooler away at the start names itself for the cooling target it seeds."""
    (_, cooler) = await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    cooler.set_available(False)
    set_room_sensor(hass, 22.0)
    entry = make_entry(SEPARATE_COOLER)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert bt.cool_target_temperature is None

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        cooler._attr_hvac_mode = HVACMode.COOL
        cooler._attr_native_target_temperature = 23.0
        cooler.async_set_context(Context())
        cooler.set_available(True)
        await hass.async_block_till_done()

    assert await wait_for(hass, lambda: bt.cool_target_temperature == 23.0)
    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "cooler"
    assert state.attributes["actor"] == "device"
    assert state.attributes["source_entity_id"] == cooler.entity_id
    assert state.attributes["cool_target_before"] is None
    assert state.attributes["cool_target_after"] == 23.0


async def test_the_active_presets_cool_number_names_the_preset_temperature(
    hass, hass_admin_user
):
    await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    set_room_sensor(hass, 22.0)
    data = dict(make_entry(SEPARATE_COOLER).data)
    data["presets"] = ["comfort"]
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "hvac_mode": HVACMode.HEAT_COOL},
            blocking=True,
        )
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_PRESET_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "preset_mode": "comfort"},
            blocking=True,
        )
        await hass.async_block_till_done()
    before = bt.cool_target_temperature
    assert before is not None
    number_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{bt.unique_id}_preset_comfort_cool"
    )
    assert number_id is not None
    call = Context(user_id=hass_admin_user.id)

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            "number",
            "set_value",
            {ATTR_ENTITY_ID: number_id, "value": before + 1.0},
            blocking=True,
            context=call,
        )
        await hass.async_block_till_done()

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "preset_temperature"
    assert state.attributes["actor"] == "user"
    assert state.attributes["context_id"] == call.id
    assert state.attributes["cool_target_before"] == before
    assert state.attributes["cool_target_after"] == before + 1.0


async def test_a_change_that_leaves_the_published_state_is_published(hass):
    """A recorded move reaches the sensor without a climate state change."""
    bt, _ = await _room(hass)

    bt.cool_target_temperature = 26.0
    attribute_changes(bt)
    await hass.async_block_till_done()

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.state == "other"
    assert state.attributes["cool_target_after"] == 26.0


async def test_a_change_saved_in_another_unit_comes_back_in_this_one(hass):
    mock_restore_cache(
        hass,
        [
            State(
                "sensor.bt_test_last_target_change",
                "trv",
                {
                    "actor": "device",
                    "heat_target_before": 68.0,
                    "heat_target_after": 71.6,
                    "temperature_unit": "°F",
                },
            )
        ],
    )
    bt, _ = await _room(hass)

    state = hass.states.get(_sensor_id(hass, bt))
    assert state.attributes["heat_target_before"] == 20.0
    assert state.attributes["heat_target_after"] == 22.0
    assert state.attributes["temperature_unit"] == "°C"
