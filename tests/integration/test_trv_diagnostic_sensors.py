"""Integration checks for per-TRV diagnostic sensor naming, states, and entity IDs.

Each TRV diagnostic sensor delegates its display name and entity ID generation
to Home Assistant's translation keys and placeholder substitution. Single-TRV
rooms omit the TRV name from both sensors, whereas multi-TRV rooms include it
on both the action and battery sensors.
"""

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import DOMAIN, make_entry, set_room_sensor, setup_entry, wait_for_startup
from .device_profiles import GENERIC_HEAT_TRV, GROUP_OF_THREE


async def test_single_trv_registers_named_action_and_battery_sensors(
    hass, fake_trv
) -> None:
    """Single-TRV rooms register named action and battery sensors that track updates."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    registry = er.async_get(hass)
    trv_entity_id = fake_trv.profile.entity_id

    battery_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{trv_entity_id}_battery"
    )
    assert battery_entity_id == "sensor.bt_test_trv_battery"
    battery_reg = registry.async_get(battery_entity_id)
    assert battery_reg is not None
    assert battery_reg.translation_key == "trv_battery_no_trv"

    battery_state = hass.states.get(battery_entity_id)
    assert battery_state is not None
    assert battery_state.state == STATE_UNAVAILABLE
    assert battery_state.name == "BT Test TRV Battery"

    bt_climate = entry.runtime_data.climate
    assert bt_climate is not None
    bt_climate.devices_states[trv_entity_id] = {
        "battery": "87",
        "battery_id": "sensor.trv_battery",
    }
    bt_climate.async_write_ha_state()
    await hass.async_block_till_done()

    updated_battery = hass.states.get(battery_entity_id)
    assert updated_battery is not None
    assert float(updated_battery.state) == 87.0

    action_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{trv_entity_id}_operating_status"
    )
    assert action_entity_id == "sensor.bt_test_trv_action"
    action_reg = registry.async_get(action_entity_id)
    assert action_reg is not None
    assert action_reg.translation_key == "trv_operating_status_no_trv"

    action_state = hass.states.get(action_entity_id)
    assert action_state is not None
    assert action_state.name == "BT Test TRV Action"

    hass.states.async_set(trv_entity_id, "heat", {"hvac_action": "heating"})
    await hass.async_block_till_done()
    assert hass.states.get(action_entity_id).state == "heating"

    hass.states.async_set(trv_entity_id, "heat", {"hvac_action": "idle"})
    await hass.async_block_till_done()
    assert hass.states.get(action_entity_id).state == "idle"

    hass.states.async_set(trv_entity_id, "off")
    await hass.async_block_till_done()
    assert hass.states.get(action_entity_id).state == "off"

    hass.states.async_set(trv_entity_id, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get(action_entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("trv_group", [GROUP_OF_THREE], indirect=True)
async def test_multi_trv_registers_distinct_named_action_and_battery_sensors(
    hass, trv_group
) -> None:
    """Multi-TRV rooms register named action and battery sensors for each TRV."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(trv_group.scenario)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    registry = er.async_get(hass)
    for trv in trv_group.entities:
        action_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{trv.entity_id}_operating_status"
        )
        battery_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{trv.entity_id}_battery"
        )
        assert action_entity_id is not None
        assert battery_entity_id is not None
        assert action_entity_id.endswith("_action")
        assert battery_entity_id.endswith("_battery")

        action_reg = registry.async_get(action_entity_id)
        battery_reg = registry.async_get(battery_entity_id)
        assert action_reg is not None
        assert battery_reg is not None
        assert action_reg.translation_key == "trv_operating_status"
        assert battery_reg.translation_key == "trv_battery"

        action_state = hass.states.get(action_entity_id)
        battery_state = hass.states.get(battery_entity_id)
        assert action_state is not None
        assert battery_state is not None
        assert "Action" in action_state.name
        assert "Battery" in battery_state.name
