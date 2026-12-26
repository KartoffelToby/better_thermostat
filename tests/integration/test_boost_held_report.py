"""What a user does at a TRV during a control cycle outranks the end of a boost.

A cycle holds the reports of the TRVs back until it is over. The end of a
boost waits for them: a turn leaves the boost, and a report that changes
nothing lets it end right after the cycle.
"""

import asyncio
import contextlib
from dataclasses import replace
from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.core import Context
import pytest

from .boost_room import (
    BOOST_TARGET,
    ECO_TARGET,
    TimeMachine,
    boost_entry,
    select_preset,
    shown,
)
from .conftest import (
    WRITE_BUDGET,
    SimulatedClimate,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV, GROUP_OF_THREE
from .write_hold import holding_next_write, poll_until

MAINTENANCE_EXERCISE = (
    "custom_components.better_thermostat.climate.run_valve_maintenance"
)


def _report(device: SimulatedClimate, **attributes) -> None:
    """Let the TRV report ``attributes`` changed at the device."""
    for name, value in attributes.items():
        setattr(device, f"_attr_{name}", value)
    device.async_set_context(Context())
    device.async_write_ha_state()


@contextlib.asynccontextmanager
async def _cycle_at_the_end_of_a_boost(hass, *, child_lock=False):
    """Hold a cycle open while the time of a boost over eco runs out.

    The block gets the thermostat and the TRV whose reports the cycle holds
    back. Leaving it checks for the end once and lets the cycle go on.
    """
    heads = await build_devices(hass, *GROUP_OF_THREE.profiles)
    set_room_sensor(hass, 18.0)
    entry = boost_entry(GROUP_OF_THREE, minutes=60)
    for trv_config in entry.data["thermostat"]:
        trv_config["advanced"]["child_lock"] = child_lock
    with patch(WRITE_BUDGET, 0.0):
        await setup_entry(hass, entry)
        bt = await wait_for_startup(hass, entry)
        await select_preset(hass, "eco")
        time_machine = TimeMachine(hass, bt)
        await select_preset(hass, "boost")
        await time_machine.let_pass(minutes=59.5)
        trv = bt.real_trvs[heads[0].entity_id]
        async with holding_next_write(heads[-1], "async_set_temperature") as hold:
            await hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": "number.bt_test_boost", "value": 25.0},
                blocking=True,
            )
            await hold.wait_reached(hass)
            assert await poll_until(hass, lambda: trv.target_temperature_received)
            yield bt, heads
            assert await poll_until(hass, lambda: trv.report_unread)
            time_machine.clock.advance(60)
            bt.end_boost_when_over()
            hold.release()
        assert await writes_confirmed(hass, bt)


async def test_a_turn_held_by_the_cycle_wins(hass):
    """The target the user turned to stays, as it does outside a cycle."""
    async with _cycle_at_the_end_of_a_boost(hass) as (_, heads):
        _report(heads[0], native_target_temperature=21.5)

    assert await wait_for(hass, lambda: shown(hass) == ("none", 21.5))


async def test_a_room_switched_off_during_the_cycle_stays_off(hass):
    """All TRVs switched off by hand switch the room off, boost over or not."""
    async with _cycle_at_the_end_of_a_boost(hass) as (bt, heads):
        for head in heads:
            _report(head, hvac_mode=HVACMode.OFF)

    assert await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF)


async def test_a_turn_taken_back_lets_the_boost_end(hass):
    """The TRV shows its commanded setpoint again when the cycle is over."""
    async with _cycle_at_the_end_of_a_boost(hass) as (_, heads):
        commanded = heads[0].native_target_temperature
        _report(heads[0], native_target_temperature=21.5)
        _report(heads[0], native_target_temperature=commanded)

    assert await wait_for(hass, lambda: shown(hass) == ("eco", ECO_TARGET))


async def test_a_turn_the_child_lock_refuses_lets_the_boost_end(hass):
    """A turn at a locked TRV is no word from the user, held or not."""
    async with _cycle_at_the_end_of_a_boost(hass, child_lock=True) as (_, heads):
        _report(heads[0], native_target_temperature=21.5)

    assert await wait_for(hass, lambda: shown(hass) == ("eco", ECO_TARGET))


@pytest.mark.parametrize("moved_to", [30.0, 5.0])
async def test_the_setpoints_of_valve_maintenance_are_no_turn(hass, moved_to):
    """The exercise moves the setpoint itself, and the boost ends meanwhile."""
    head = replace(GENERIC_HEAT_TRV, valve_maintenance=True)
    (device,) = await build_devices(hass, head)
    set_room_sensor(hass, 18.0)
    entry = boost_entry(head, minutes=60)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await time_machine.let_pass(minutes=50)
    exercising = asyncio.Event()
    release = asyncio.Event()

    async def held_exercise(*_args, **_kwargs):
        exercising.set()
        await release.wait()

    with patch(MAINTENANCE_EXERCISE, held_exercise), patch(WRITE_BUDGET, 0.0):
        # Not a Home Assistant task: waiting for the loop to settle must not
        # wait for the exercise, which is held open on purpose.
        run = asyncio.ensure_future(bt._run_valve_maintenance([device.entity_id]))
        try:
            await exercising.wait()
            assert shown(hass) == ("boost", BOOST_TARGET)
            _report(device, native_target_temperature=moved_to)
            await time_machine.fire(minutes=11)
            during = shown(hass)
        finally:
            release.set()
            await run
        assert await writes_confirmed(hass, bt)

    assert during == ("eco", ECO_TARGET)
