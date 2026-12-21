"""A target set at a device while a preset is active.

A target the user turns at a radiator valve or presses on an air
conditioner's remote is a manual target like one set through the
thermostat entity. One that does not match the active preset leaves the
preset, so the thermostat never reports a preset it is not running, and a
later return to PRESET_NONE keeps the target the user set rather than
bringing back the one from before the preset. One that matches the preset's
own temperature leaves the preset active.
"""

import logging
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context
from pytest_homeassistant.common import MockConfigEntry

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
    RoleScenario,
)

MANUAL_TARGET = 21.0
AWAY_TARGET = 16.0
HEAT_TARGET = 20.0
COOL_TARGET = 24.0
COMFORT_COOL_TARGET = 25.0


async def _call(hass, service, data):
    """Drive one climate service call on the thermostat to completion."""
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN, service, {ATTR_ENTITY_ID: BT_ENTITY} | data, blocking=True
        )
        await hass.async_block_till_done()


async def _press(hass, device: SimulatedClimate, temperature: float) -> None:
    """Turn the device's setpoint at the device and let it publish the turn."""
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        device._attr_native_target_temperature = temperature
        device.async_set_context(Context())
        device.async_write_ha_state()
        await hass.async_block_till_done()


def _published(hass, *attributes: str) -> tuple[object, ...]:
    """Return the published preset, followed by ``attributes``."""
    state = hass.states.get(BT_ENTITY).attributes
    return tuple(state[attribute] for attribute in ("preset_mode", *attributes))


async def _heating_room_in_away(hass):
    """Set up a heating room on a manual target, then switch it to away."""
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _call(hass, SERVICE_SET_TEMPERATURE, {"temperature": MANUAL_TARGET})
    bt.preset_mgr.update_temperature("away", AWAY_TARGET)
    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "away"})
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and device.native_target_temperature is not None
            and all(
                trv.system_mode_received and trv.target_temperature_received
                for trv in bt.real_trvs.values()
            )
        ),
    )
    assert _published(hass, "temperature") == ("away", AWAY_TARGET)
    return bt, device


async def test_a_turn_at_the_valve_leaves_the_preset(hass):
    """A turn off the preset's temperature leaves the preset and is kept.

    Returning to PRESET_NONE afterwards keeps the turned target: the target
    saved on entering the preset is not brought back over it.
    """
    bt, device = await _heating_room_in_away(hass)
    held = device.native_target_temperature
    assert held is not None
    turned = held + 3.0

    await _press(hass, device, turned)

    assert await wait_for(
        hass, lambda: bt.heat_target_temperature == turned, timeout_seconds=2.0
    )
    assert _published(hass, "temperature") == ("none", turned)
    assert bt.preset_mgr.get_temperature("none") == turned

    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "none"})

    assert _published(hass, "temperature") == ("none", turned)


async def test_a_turn_onto_the_preset_temperature_keeps_the_preset(hass, caplog):
    """A turn that lands on the preset's own temperature leaves it active.

    The calibration has the valve hold a setpoint off the room's target, so
    the user turning it onto the preset's temperature is a turn the
    thermostat adopts.
    """
    bt, device = await _heating_room_in_away(hass)
    assert device.native_target_temperature != AWAY_TARGET
    caplog.set_level(logging.DEBUG, logger="custom_components.better_thermostat")

    await _press(hass, device, AWAY_TARGET)

    assert await wait_for(
        hass,
        lambda: (
            f"decoded TRV target temp changed from {AWAY_TARGET} to {AWAY_TARGET}"
            in caplog.text
        ),
        timeout_seconds=2.0,
    )
    assert _published(hass, "temperature") == ("away", AWAY_TARGET)

    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "none"})

    assert _published(hass, "temperature") == ("none", MANUAL_TARGET)


async def _cooling_room_in_comfort(hass, scenario: RoleScenario):
    """Set up a cooling room on manual targets, then switch it to comfort."""
    set_room_sensor(hass, 22.0)
    data = dict(make_entry(scenario).data)
    data["presets"] = ["comfort"]
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _call(hass, SERVICE_SET_HVAC_MODE, {"hvac_mode": HVACMode.HEAT_COOL})
    await _call(
        hass,
        SERVICE_SET_TEMPERATURE,
        {"target_temp_low": HEAT_TARGET, "target_temp_high": COOL_TARGET},
    )
    bt.preset_mgr.update_temperature("comfort", HEAT_TARGET)
    bt._preset_cool_temperatures["comfort"] = COMFORT_COOL_TARGET
    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "comfort"})
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        set_room_sensor(hass, 27.0)
        await hass.async_block_till_done()
    return bt


async def test_a_press_on_the_cooler_leaves_the_preset(hass):
    """A cooling target pressed on a separate cooler leaves the preset."""
    (_, cooler) = await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    bt = await _cooling_room_in_comfort(hass, SEPARATE_COOLER)
    assert await wait_for(
        hass, lambda: cooler.native_target_temperature == COMFORT_COOL_TARGET
    )
    assert _published(hass, "target_temp_high") == ("comfort", COMFORT_COOL_TARGET)

    await _press(hass, cooler, 23.0)

    assert await wait_for(
        hass, lambda: bt.cool_target_temperature == 23.0, timeout_seconds=2.0
    )
    assert _published(hass, "target_temp_low", "target_temp_high") == (
        "none",
        HEAT_TARGET,
        23.0,
    )

    await _call(hass, SERVICE_SET_PRESET_MODE, {"preset_mode": "none"})

    assert _published(hass, "target_temp_high") == ("none", 23.0)


async def test_a_cooling_press_on_a_shared_device_leaves_the_preset(hass):
    """A press on a device that heats and cools, while it cools, leaves it."""
    (device,) = await build_devices(hass, DUAL_ROLE_AC)
    bt = await _cooling_room_in_comfort(hass, DUAL_ROLE)
    assert await wait_for(
        hass,
        lambda: (
            device.hvac_mode == HVACMode.COOL
            and device.native_target_temperature == COMFORT_COOL_TARGET
        ),
    )
    assert _published(hass, "target_temp_high") == ("comfort", COMFORT_COOL_TARGET)

    await _press(hass, device, 23.0)

    assert await wait_for(
        hass, lambda: bt.cool_target_temperature == 23.0, timeout_seconds=2.0
    )
    assert _published(hass, "target_temp_low", "target_temp_high") == (
        "none",
        HEAT_TARGET,
        23.0,
    )
