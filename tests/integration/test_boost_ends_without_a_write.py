"""The end of a boost changes the room's preset and nothing it must not touch.

A room that is off stays off. Devices the user holds, and valves maintenance
is exercising, get no write; they take the room's settings once that is over.
"""

import asyncio
from dataclasses import replace
from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import async_capture_events

from .boost_room import (
    BOOST_TARGET,
    ECO_TARGET,
    TimeMachine,
    boost_entry,
    boost_room,
    call,
    select_preset,
    setpoint_of,
    shown,
)
from .conftest import (
    BT_ENTITY,
    DOMAIN,
    WRITE_BUDGET,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV

MAINTENANCE_EXERCISE = (
    "custom_components.better_thermostat.climate.run_valve_maintenance"
)


def _device_calls(events, device) -> list[str]:
    """Return the services called on ``device``, in order."""
    return [
        event.data["service"]
        for event in events
        if device.entity_id in str(event.data["service_data"].get("entity_id"))
    ]


async def test_a_room_switched_off_during_a_boost_stays_off(hass):
    """The boost ends in the preset before it, and the heating stays off."""
    bt, device, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await call(hass, "set_hvac_mode", hvac_mode=HVACMode.OFF)
    assert await wait_for(hass, lambda: device.hvac_mode == HVACMode.OFF)

    await time_machine.let_pass(minutes=61)

    assert shown(hass)[0] == "eco"
    assert hass.states.get(BT_ENTITY).state == HVACMode.OFF
    assert device.hvac_mode == HVACMode.OFF


@pytest.mark.parametrize(
    ("switched_off_by", "preset_after"), [("thermostat", "eco"), ("head", "none")]
)
async def test_a_trv_without_an_off_mode_stays_at_its_minimum(
    hass, switched_off_by, preset_after
):
    """The end of the boost does not switch such a head on again.

    Switched off through the thermostat, the room keeps the boost, which ends
    in the preset before it. Turned to its minimum, the head sets a manual
    target, which leaves the boost there and then.
    """
    head = replace(
        GENERIC_HEAT_TRV, name="head_without_off", hvac_modes=(HVACMode.HEAT,)
    )
    (device,) = await build_devices(hass, head)
    set_room_sensor(hass, 18.0)
    entry = boost_entry(head, minutes=60)
    entry.data["thermostat"][0]["advanced"]["no_off_system_mode"] = True
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await time_machine.let_pass(minutes=5)

    if switched_off_by == "thermostat":
        await call(hass, "set_hvac_mode", hvac_mode=HVACMode.OFF)
    else:
        device._attr_native_target_temperature = 5.0
        device.async_set_context(Context())
        device.async_write_ha_state()
    assert await wait_for(
        hass,
        lambda: (
            bt.bt_hvac_mode == HVACMode.OFF and device.native_target_temperature == 5.0
        ),
    )

    await time_machine.let_pass(minutes=61)

    assert shown(hass)[0] == preset_after
    assert bt.bt_hvac_mode == HVACMode.OFF
    assert device.native_target_temperature == 5.0


async def test_released_devices_get_no_write_from_the_end_of_a_boost(hass):
    """The devices are the user's; taken back, they get the preset's target."""
    bt, device, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert await writes_confirmed(hass, bt)
    boosted = setpoint_of(device)
    release = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{bt.unique_id}_release_devices"
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": release}, blocking=True
    )
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_CALL_SERVICE)

    await time_machine.let_pass(minutes=61)

    assert shown(hass) == ("eco", ECO_TARGET)
    assert _device_calls(events, device) == []
    assert device.native_target_temperature == boosted

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": release}, blocking=True
        )
        assert await wait_for(hass, lambda: setpoint_of(device) < boosted)


async def test_valve_maintenance_gets_no_write_from_the_end_of_a_boost(hass):
    """The preset changes during the exercise; the TRV follows after it."""
    head = replace(GENERIC_HEAT_TRV, valve_maintenance=True)
    (device,) = await build_devices(hass, head)
    set_room_sensor(hass, 18.0)
    entry = boost_entry(head, minutes=60)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert await writes_confirmed(hass, bt)
    await time_machine.let_pass(minutes=50)
    boosted = setpoint_of(device)

    exercising = asyncio.Event()
    release = asyncio.Event()

    async def held_exercise(*_args, **_kwargs):
        exercising.set()
        await release.wait()

    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    with patch(MAINTENANCE_EXERCISE, held_exercise), patch(WRITE_BUDGET, 0.0):
        # Not a Home Assistant task: waiting for the loop to settle must not
        # wait for the exercise, which is held open on purpose.
        run = asyncio.ensure_future(bt._run_valve_maintenance([device.entity_id]))
        try:
            await exercising.wait()
            assert shown(hass) == ("boost", BOOST_TARGET)
            await time_machine.fire(minutes=11)
            during = (bt.in_maintenance, shown(hass), _device_calls(events, device))
        finally:
            release.set()
            await run
        assert await wait_for(hass, lambda: setpoint_of(device) < boosted)

    assert during == (True, ("eco", ECO_TARGET), [])
