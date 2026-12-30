"""A room exactly at its target is at its target, whatever the tenth.

The kernel compares room and target on a grid of 0.01, where 20.4 can be
20.400000000000002. The end of a boost has to compare the same numbers.
"""

from unittest.mock import patch

from homeassistant.const import ATTR_ENTITY_ID
from pytest_homeassistant.common import MockConfigEntry

from .boost_room import boost_entry
from .conftest import (
    DOMAIN,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV

# The range of the simulated TRV, in tenths of a degree, above the eco target
# so the boost and its end differ.
TENTHS = range(50, 301)
OFFSET = 0.3
CONTROL_CYCLE = "custom_components.better_thermostat.climate.request_control_cycle"


async def _room_on_tenths(hass):
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 18.0)
    data = dict(boost_entry(minutes=600).data)
    data["target_temp_step"] = "0.1"
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return bt


def _was_below(bt) -> bool:
    boost = bt.kernel_state.boost
    assert boost is not None
    return boost.was_below_target


async def test_every_tenth_of_a_degree_is_reached_at_itself(hass):
    """At the target the room was not below it; from below it ends the boost."""
    bt = await _room_on_tenths(hass)
    below_at_selection: list[float] = []
    below_when_observed: list[float] = []
    not_below: list[float] = []
    not_ended: list[float] = []

    with patch(CONTROL_CYCLE):
        for tenths in TENTHS:
            target = tenths / 10
            bt.preset_mgr.update_temperature("boost", target)
            bt.room_temperature = target
            await bt.async_set_preset_mode("eco")
            await bt.async_set_preset_mode("boost")
            assert bt.heat_target_temperature == target
            if _was_below(bt):
                below_at_selection.append(target)
            bt.end_boost_when_over()
            if _was_below(bt):
                below_when_observed.append(target)

            bt.room_temperature = round(target - 0.01, 2)
            await bt.async_set_preset_mode("boost")
            if not _was_below(bt):
                not_below.append(target)
            bt.room_temperature = target
            bt.end_boost_when_over()
            if bt.preset_mode != "eco":
                not_ended.append(target)

    assert below_at_selection == []
    assert below_when_observed == []
    assert not_below == []
    assert not_ended == []


async def test_a_target_offset_stays_on_the_same_grid(hass):
    """Target plus offset is a sum of floats, and the room still reaches it."""
    bt = await _room_on_tenths(hass)
    not_ended: list[float] = []

    with patch(CONTROL_CYCLE):
        await hass.services.async_call(
            "number",
            "set_value",
            {ATTR_ENTITY_ID: "number.bt_test_target_offset", "value": OFFSET},
            blocking=True,
        )
        # Above 29.7 the TRV's maximum caps the target with its offset.
        for tenths in TENTHS[:-3]:
            target = tenths / 10
            bt.preset_mgr.update_temperature("boost", target)
            await bt.async_set_preset_mode("eco")
            bt.room_temperature = target
            await bt.async_set_preset_mode("boost")
            bt.room_temperature = round(target + OFFSET, 2)
            bt.end_boost_when_over()
            if bt.preset_mode != "eco":
                not_ended.append(target)

    assert not_ended == []
