"""An absence changes the preset, and nothing it must not touch.

A room that is off stays off. Devices the user holds, valves maintenance is
exercising and a room with an open window get no write from it; they take the
room's settings once that is over.
"""

import asyncio
from dataclasses import replace
from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Context
import pytest
from pytest_homeassistant.common import async_capture_events

from .conftest import WINDOW_ID, WRITE_BUDGET, set_room_sensor, wait_for
from .device_profiles import GENERIC_HEAT_TRV
from .presence_room import ANNA, AWAY_TARGET, COMFORT_TARGET, presence_room

MAINTENANCE_EXERCISE = (
    "custom_components.better_thermostat.climate.run_valve_maintenance"
)
HEAD_WITHOUT_OFF = replace(
    GENERIC_HEAT_TRV, name="head_without_off", hvac_modes=(HVACMode.HEAT,)
)


def _device_calls(events, device) -> list[str]:
    """Return the services called on ``device``, in order."""
    return [
        event.data["service"]
        for event in events
        if device.entity_id in str(event.data["service_data"].get("entity_id"))
    ]


async def test_a_room_that_is_off_stays_off(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.call("set_hvac_mode", hvac_mode=HVACMode.OFF)
    assert await wait_for(hass, lambda: room.device.hvac_mode == HVACMode.OFF)
    events = async_capture_events(hass, EVENT_CALL_SERVICE)

    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)
    await room.come_home()

    assert room.shown == ("comfort", COMFORT_TARGET)
    assert room.bt.bt_hvac_mode == HVACMode.OFF
    assert room.device.hvac_mode == HVACMode.OFF
    assert _device_calls(events, room.device) == []


@pytest.mark.parametrize("switched_off_by", ["thermostat", "head"])
async def test_a_trv_without_an_off_mode_stays_at_its_minimum(hass, switched_off_by):
    """Its setpoint is its only switch, and nobody asked for heat."""
    room = await presence_room(
        hass, HEAD_WITHOUT_OFF, advanced={"no_off_system_mode": True}
    )
    if switched_off_by == "thermostat":
        await room.call("set_hvac_mode", hvac_mode=HVACMode.OFF)
    else:
        room.device._attr_native_target_temperature = 5.0
        room.device.async_set_context(Context())
        room.device.async_write_ha_state()
    assert await wait_for(
        hass, lambda: room.bt.bt_hvac_mode == HVACMode.OFF and room.setpoint == 5.0
    )

    await room.leave()
    assert room.phase == "away"
    assert (room.bt.bt_hvac_mode, room.setpoint) == (HVACMode.OFF, 5.0)

    await room.come_home()
    await room.let_pass(minutes=6)
    assert (room.bt.bt_hvac_mode, room.setpoint) == (HVACMode.OFF, 5.0)


async def test_an_open_window_keeps_the_heating_off(hass):
    room = await presence_room(hass, make={"with_window": True})
    hass.states.async_set(WINDOW_ID, "off")
    await room.select("comfort")
    await room.report(WINDOW_ID, "on")
    assert await wait_for(hass, lambda: room.device.hvac_mode == HVACMode.OFF)
    events = async_capture_events(hass, EVENT_CALL_SERVICE)

    await room.leave()
    during = room.shown
    await room.come_home()

    assert (during, room.shown[0]) == (("away", AWAY_TARGET), "comfort")
    assert _device_calls(events, room.device) == []
    await room.report(WINDOW_ID, "off")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)


async def test_released_devices_get_no_write(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    release = {"entity_id": room.entity("switch", "release_devices")}
    await hass.services.async_call("switch", "turn_on", release, blocking=True)
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_CALL_SERVICE)

    await room.leave()

    assert room.shown == ("away", AWAY_TARGET)
    assert _device_calls(events, room.device) == []
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call("switch", "turn_off", release, blocking=True)
        assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)


async def test_valve_maintenance_gets_no_write(hass):
    room = await presence_room(hass, replace(GENERIC_HEAT_TRV, valve_maintenance=True))
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    await room.report(ANNA, "not_home")
    exercising = asyncio.Event()
    release = asyncio.Event()

    async def held_exercise(*_args, **_kwargs):
        exercising.set()
        await release.wait()

    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    with patch(MAINTENANCE_EXERCISE, held_exercise), patch(WRITE_BUDGET, 0.0):
        # Not a Home Assistant task: waiting for the loop to settle must not
        # wait for the exercise, which is held open on purpose.
        run = asyncio.ensure_future(
            room.bt._run_valve_maintenance([room.device.entity_id])
        )
        try:
            await exercising.wait()
            await room.fire(minutes=11)
            during = (
                room.bt.in_maintenance,
                room.shown,
                _device_calls(events, room.device),
            )
        finally:
            release.set()
            await run
        assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)

    assert during == (True, ("away", AWAY_TARGET), [])


async def test_an_absence_does_not_wait_for_the_room_sensor(hass):
    """Without a room temperature the room is lowered all the same."""
    room = await presence_room(hass)
    await room.select("comfort")
    set_room_sensor(hass, "unavailable")

    await room.leave()

    assert room.shown == ("away", AWAY_TARGET)
