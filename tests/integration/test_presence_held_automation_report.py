"""An automation at a TRV during a cycle is corrected when the cycle ends.

The cycle holds the reports back and reads them once it is over. The room
stays lowered and returns to the automation's setpoint, so the TRV has to go
back to the Away target, and no later trigger is needed for that.
"""

import contextlib
from unittest.mock import patch

import pytest

from .conftest import (
    WRITE_BUDGET,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GROUP_OF_THREE
from .presence_room import ANNA, Room, automation_call, presence_entry
from .write_hold import holding_next_write, poll_until

LOWERED_TO = 15.0


@contextlib.asynccontextmanager
async def _cycle_in_a_lowered_room(hass):
    """Hold a cycle open that lowers the room further; yield it and its heads."""
    heads = await build_devices(hass, *GROUP_OF_THREE.profiles)
    set_room_sensor(hass, 18.0)
    hass.states.async_set(ANNA, "home")
    entry = presence_entry(GROUP_OF_THREE)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    room = Room(hass, bt, heads[0], entry)
    await room.select("comfort", automation_call())
    await room.leave()
    await room.let_pass(minutes=5)
    trv = bt.real_trvs[heads[0].entity_id]
    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(heads[-1], "async_set_temperature") as hold:
            await hass.services.async_call(
                "number",
                "set_value",
                {
                    "entity_id": room.entity("number", "preset_away"),
                    "value": LOWERED_TO,
                },
                blocking=True,
            )
            await hold.wait_reached(hass)
            assert await poll_until(hass, lambda: trv.target_temperature_received)
            yield room, heads
            assert await poll_until(hass, lambda: trv.report_unread)
            hold.release()
        await room.settle()


def _report(head, setpoint):
    head._attr_native_target_temperature = setpoint
    head.async_set_context(automation_call())
    head.async_write_ha_state()


@pytest.mark.parametrize("setpoint", [23.0, 21.0])
async def test_the_trv_goes_back_to_away_without_a_later_trigger(hass, setpoint):
    """21 °C is what the room returns to already, and the TRV is off all the same."""
    async with _cycle_in_a_lowered_room(hass) as (room, heads):
        _report(heads[0], setpoint)

    assert room.shown == ("away", LOWERED_TO)
    assert await wait_for(
        hass, lambda: heads[0].native_target_temperature == LOWERED_TO
    )
    await room.come_home()
    assert room.shown == (("comfort" if setpoint == 21.0 else "none"), setpoint)


async def test_a_report_without_a_turn_asks_for_no_cycle(hass):
    async with _cycle_in_a_lowered_room(hass) as (room, heads):
        decisions = len(room.bt.flight_recorder)
        heads[0]._attr_extra_state_attributes = {"battery": 80}
        _report(heads[0], heads[0].native_target_temperature)

    assert room.shown == ("away", LOWERED_TO)
    assert len(room.bt.flight_recorder) == decisions
