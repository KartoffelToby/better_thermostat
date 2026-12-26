"""An automation at the cooler waits for the return, as one at a TRV does."""

from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.core import Context, State
import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from .conftest import (
    BT_ENTITY,
    COOLER_RESEND,
    WRITE_BUDGET,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, SEPARATE_COOLER
from .presence_room import (
    ANNA,
    COMFORT_TARGET,
    Room,
    automation_call,
    presence_entry,
    user_call,
)


async def _room(hass, scenario, *profiles):
    devices = await build_devices(hass, *profiles)
    hass.states.async_set(ANNA, "home")
    entry = presence_entry(scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    room = Room(hass, bt, devices[0], entry)
    await room.settle()
    return room, devices


@pytest.mark.parametrize(
    ("by", "meanwhile", "after"),
    [
        (automation_call, ("away", 16.0, 28.0), ("none", 20.0, 25.0)),
        (user_call, ("none", 16.0, 25.0), ("none", 16.0, 25.0)),
        (Context, ("none", 16.0, 25.0), ("none", 16.0, 25.0)),
    ],
    ids=["automation", "user", "press"],
)
async def test_a_setpoint_set_at_the_cooler(hass, by, meanwhile, after):
    """The cooler runs, because the empty room is hotter than 28 °C."""
    set_room_sensor(hass, 31.0)
    room, (_, cooler) = await _room(
        hass, SEPARATE_COOLER, SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler
    )
    await room.call(
        "set_temperature",
        automation_call(),
        target_temp_low=20.0,
        target_temp_high=24.0,
    )
    await room.leave()
    assert room.shown_range == ("away", 16.0, 28.0)
    assert await wait_for(hass, lambda: cooler.hvac_mode == HVACMode.COOL)
    assert await wait_for(hass, lambda: cooler.native_target_temperature == 28.0)
    await room.let_pass(minutes=5)

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        cooler._attr_native_target_temperature = 25.0
        cooler.async_set_context(by())
        cooler.async_write_ha_state()
        await hass.async_block_till_done()
    await room.settle()

    assert room.shown_range == meanwhile
    await room.come_home()
    assert room.shown_range == after


async def test_a_lowered_room_that_starts_in_another_preset_is_lowered_anew(hass):
    """The saved preset outranks the saved phase, and is what comes back."""
    saved = State(
        BT_ENTITY,
        HVACMode.HEAT,
        {"temperature": 21.0, "preset_mode": "comfort", "current_temperature": 18.0},
    )
    extra = {"absence": {"phase": "away", "return_preset": "eco"}}
    mock_restore_cache_with_extra_data(hass, ((saved, extra),))
    set_room_sensor(hass, 18.0)
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    hass.states.async_set(ANNA, "not_home")
    entry = presence_entry()
    await setup_entry(hass, entry)
    room = Room(hass, await wait_for_startup(hass, entry), device, entry)

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")
    await room.let_pass(minutes=10)
    assert room.shown[0] == "away"
    await room.come_home()

    assert room.shown == ("comfort", COMFORT_TARGET)
