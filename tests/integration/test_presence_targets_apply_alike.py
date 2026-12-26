"""An empty room is held at targets the thermostat could apply itself.

The setting to return to limits Away. It counts as what it would apply as: in
the range of the room, and with the cooling target above the heating one.
"""

from unittest.mock import patch

from homeassistant.components.climate import HVACMode
import pytest

from .conftest import COOLER_RESEND, WRITE_BUDGET, wait_for
from .device_profiles import COOLER_ID, SEPARATE_COOLER
from .presence_room import automation_call, presence_room, user_call

MINIMUM_OF_16 = {"target_temp_min": "16.0"}


async def _cooled_room(hass, **options):
    return await presence_room(
        hass,
        SEPARATE_COOLER,
        profiles=(SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler),
        **options,
    )


async def _set_number(hass, room, key, value):
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": room.entity("number", key), "value": value},
        blocking=True,
        context=user_call(),
    )
    await room.settle()


async def test_a_cooling_target_at_the_minimum_leaves_the_heating_target_in_range(hass):
    """An automation turns the running cooler down to where heating begins.

    The heating target yields to the minimum and no further, and the cooling
    target then applies one step above it.
    """
    room = await _cooled_room(hass, room_celsius=31.0, **MINIMUM_OF_16)
    cooler = hass.data["entity_components"]["climate"].get_entity(COOLER_ID)
    await room.call("set_temperature", target_temp_low=20.0, target_temp_high=24.0)
    await room.leave()
    assert await wait_for(hass, lambda: cooler.hvac_mode == HVACMode.COOL)
    await room.let_pass(minutes=5)

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        cooler._attr_native_target_temperature = 16.0
        cooler.async_set_context(automation_call())
        cooler.async_write_ha_state()
        await hass.async_block_till_done()
    await room.settle()

    assert room.bt.preset_mgr.saved_temperature == 16.0
    assert room.bt.targets_of_preset("none") == (16.0, 16.5)
    assert room.shown_range == ("away", 16.0, 28.0)


async def test_only_a_cooling_target_can_be_set_on_the_entity(hass):
    """Home Assistant's service asks for both, a caller of the entity need not."""
    room = await _cooled_room(hass, **MINIMUM_OF_16)
    await room.leave()

    await room.bt.async_set_temperature(target_temp_high=16.0)

    assert room.bt.preset_mgr.saved_temperature == 16.0
    assert room.bt.targets_of_preset("none") == (16.0, 16.5)
    assert room.shown_range[1] == 16.0


async def test_an_own_target_below_a_raised_minimum_is_held_at_the_minimum(hass):
    """The user narrows the range while nobody is there."""
    room = await presence_room(hass, room_celsius=12.0)
    await room.call("set_temperature", temperature=13.0)
    await room.leave()
    assert room.shown == ("away", 13.0)

    options = {**(room.entry.options or room.entry.data), "target_temp_min": "15.0"}
    hass.config_entries.async_update_entry(room.entry, data={}, options=options)
    await hass.async_block_till_done()
    await room.adopt_reloaded_thermostat()

    assert room.shown == ("away", 15.0)
    await room.select("comfort", automation_call())
    await room.select("none", automation_call())
    assert room.shown == ("away", 15.0)
    assert room.bt.heat_target_temperature == 15.0


@pytest.mark.parametrize("away_cool", [20.0, 21.0])
async def test_a_preset_limits_away_with_the_pair_it_applies(hass, away_cool):
    """Comfort is stored as 21 and 20 °C, and applies as 21 and 21.5 °C."""
    room = await _cooled_room(hass)
    await _set_number(hass, room, "preset_comfort_cool", 20.0)
    await _set_number(hass, room, "preset_away_cool", away_cool)
    await room.select("comfort")
    assert room.shown_range == ("comfort", 21.0, 21.5)

    await room.leave()
    assert room.shown_range == ("away", 16.0, 21.5)

    await room.come_home()
    assert room.shown_range == ("comfort", 21.0, 21.5)


async def test_the_pair_a_preset_applies_is_the_preset(hass):
    """A schedule that sends Comfort's own pair leaves Comfort in place."""
    room = await _cooled_room(hass)
    await _set_number(hass, room, "preset_comfort_cool", 20.0)
    await room.select("comfort")
    await room.leave()

    await room.call(
        "set_temperature",
        automation_call(),
        target_temp_low=21.0,
        target_temp_high=21.5,
    )
    await room.come_home()

    assert room.shown_range == ("comfort", 21.0, 21.5)


async def test_a_schedules_target_survives_a_restart_nothing_else_preceded(hass):
    """Only the schedule's own call can have saved it."""
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.leave()

    await room.call("set_temperature", automation_call(), temperature=22.5)
    await room.restart()
    await room.come_home()

    assert room.shown == ("none", 22.5)


async def test_a_schedules_pair_survives_a_restart_nothing_else_preceded(hass):
    room = await _cooled_room(hass)
    await room.call("set_temperature", target_temp_low=20.0, target_temp_high=25.0)
    await room.leave()

    await room.call(
        "set_temperature",
        automation_call(),
        target_temp_low=21.0,
        target_temp_high=26.0,
    )
    await room.restart()
    await room.come_home()

    assert room.shown_range == ("none", 21.0, 26.0)


@pytest.mark.parametrize("preset", ["comfort", "none"])
async def test_a_schedules_preset_survives_a_restart_nothing_else_preceded(
    hass, preset
):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.select("eco")
    await room.leave()

    await room.select(preset, automation_call())
    await room.restart()
    await room.come_home()

    assert room.shown == ((preset, 21.0) if preset == "comfort" else (preset, 20.5))
