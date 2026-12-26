"""An automation changes what an empty room returns to, a user what it does.

While nobody is there, a schedule's preset or target waits for the return.
What a user sets applies at once and stays, whoever comes or goes back.
"""

from homeassistant.components.climate import HVACMode
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import wait_for
from .device_profiles import SEPARATE_COOLER
from .presence_room import (
    AWAY_TARGET,
    COMFORT_TARGET,
    ECO_TARGET,
    automation_call,
    presence_room,
    user_call,
)

SCHEDULES = {"automation": automation_call, "bare_service_call": Context}


@pytest.fixture(name="by_schedule", params=list(SCHEDULES))
def _by_schedule(request):
    """Return what builds the context of a call no user makes."""
    return SCHEDULES[request.param]


async def test_a_schedules_preset_waits_for_the_return(hass, by_schedule):
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave()
    room.device.set_temperature_calls.clear()

    await room.select("comfort", by_schedule())
    assert room.shown == ("away", AWAY_TARGET)
    assert room.device.set_temperature_calls == []

    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_the_last_slot_of_a_schedule_applies_on_return(hass):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.leave()

    for preset in ("comfort", "eco", "none"):
        await room.select(preset, automation_call())

    await room.come_home()
    assert room.shown == ("none", 20.5)


async def test_a_schedules_target_waits_for_the_return(hass, by_schedule):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()
    room.device.set_temperature_calls.clear()

    await room.call("set_temperature", by_schedule(), temperature=22.5)
    assert room.shown == ("away", AWAY_TARGET)
    assert room.device.set_temperature_calls == []

    await room.come_home()
    assert room.shown == ("none", 22.5)


async def test_a_schedules_target_that_is_the_presets_own_keeps_the_preset(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()

    await room.call("set_temperature", automation_call(), temperature=COMFORT_TARGET)
    await room.come_home()

    assert room.shown == ("comfort", COMFORT_TARGET)


@pytest.mark.parametrize(
    ("targets", "after"),
    [
        ({"target_temp_low": 22.0, "target_temp_high": 25.0}, (22.0, 25.0)),
        ({"target_temp_low": 18.0, "target_temp_high": 19.0}, (18.0, 19.0)),
    ],
)
async def test_a_schedules_pair_of_targets_waits_for_the_return(hass, targets, after):
    room = await presence_room(
        hass, SEPARATE_COOLER, profiles=(SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler)
    )
    await room.select("comfort")
    await room.leave()

    await room.call("set_temperature", automation_call(), **targets)
    assert room.shown_range == ("away", AWAY_TARGET, 28.0)
    await room.come_home()

    assert room.shown_range == ("none", *after)


async def test_a_schedule_that_asks_for_less_lowers_the_room_further(hass):
    """The setting to return to is the most an empty room heats to."""
    room = await presence_room(hass, room_celsius=12.0)
    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)

    await room.call("set_temperature", automation_call(), temperature=14.0)
    assert room.shown == ("away", 14.0)
    assert await wait_for(hass, lambda: room.setpoint == 14.0)

    await room.call("set_temperature", automation_call(), temperature=21.0)
    assert room.shown == ("away", AWAY_TARGET)


async def test_a_schedules_mode_applies_and_its_target_waits(hass):
    room = await presence_room(hass)
    await room.call("set_hvac_mode", hvac_mode=HVACMode.OFF)
    await room.leave()

    await room.call(
        "set_temperature", automation_call(), temperature=22.0, hvac_mode=HVACMode.HEAT
    )
    assert room.bt.bt_hvac_mode == HVACMode.HEAT
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert room.shown == ("none", 22.0)


@pytest.mark.parametrize("preset", ["away", "boost"])
async def test_an_automation_that_selects_away_or_boost_changes_nothing(hass, preset):
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave()

    await room.select(preset, automation_call())
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


async def test_an_away_an_automation_selects_before_the_delay_is_no_setting(hass):
    """An automation of the same presence can be faster than the delay."""
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave(minutes=5)
    await room.select("away", automation_call())
    await room.let_pass(minutes=5)
    assert room.phase == "away"

    await room.come_home()

    assert room.shown == ("eco", ECO_TARGET)


@pytest.mark.parametrize(
    ("service", "data", "shown"),
    [
        ("set_preset_mode", {"preset_mode": "comfort"}, ("comfort", COMFORT_TARGET)),
        ("set_preset_mode", {"preset_mode": "away"}, ("away", AWAY_TARGET)),
        ("set_preset_mode", {"preset_mode": "none"}, ("none", 20.5)),
        ("set_temperature", {"temperature": 22.0}, ("none", 22.0)),
    ],
)
async def test_what_a_user_sets_applies_at_once_and_stays(hass, service, data, shown):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.leave()

    await room.call(service, user_call(), **data)
    assert room.shown == shown
    assert await wait_for(hass, lambda: room.setpoint == shown[1])
    assert room.phase == "away"

    await room.let_pass(minutes=30)
    await room.select("eco", automation_call())
    await room.call("set_temperature", automation_call(), temperature=18.0)
    assert room.shown == shown

    await room.come_home()
    assert (room.shown, room.phase) == (shown, "present")
    await room.select("eco", automation_call())
    assert room.shown == ("eco", ECO_TARGET)


async def test_the_next_absence_lowers_the_room_again(hass):
    room = await presence_room(hass)
    await room.leave()
    await room.select("comfort")
    await room.come_home()

    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)
    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_a_turn_at_the_trv_applies_at_once_and_stays(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()

    await room.turn(22.5)
    assert room.shown == ("none", 22.5)
    await room.come_home()

    assert room.shown == ("none", 22.5)


async def test_a_schedule_of_the_trvs_own_entity_waits_for_the_return(hass):
    """An automation that sets the TRV itself is no turn at the device."""
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()

    await room.turn(22.5, automation_call())
    assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)
    assert room.shown == ("away", AWAY_TARGET)
    await room.come_home()

    assert room.shown == ("none", 22.5)


async def test_an_away_a_user_selected_at_home_stays(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.select("away")

    await room.leave()
    await room.come_home()

    assert room.shown == ("away", AWAY_TARGET)


@pytest.mark.parametrize("before", ["eco", "none"])
async def test_a_boost_does_not_come_back(hass, before):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.select(before)
    await room.select("boost")

    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)
    await room.come_home()

    assert room.shown == (("eco", ECO_TARGET) if before == "eco" else ("none", 20.5))


async def test_a_boost_a_user_selects_while_away_does_not_bring_away_back(hass):
    """The absence after it returns to the setting before the first one."""
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave()
    await room.select("boost")
    await room.come_home()
    assert room.shown[0] == "boost"

    await room.leave()
    await room.come_home()

    assert room.shown == ("eco", ECO_TARGET)


async def test_a_preset_no_longer_enabled_becomes_none(hass):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.select("comfort")
    await room.leave()

    room.bt.preset_mgr.enabled_presets.remove("comfort")
    await room.come_home()

    assert room.shown == ("none", 20.5)


async def _set_number(hass, room, key, value, context):
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": room.entity("number", key), "value": value},
        blocking=True,
        context=context,
    )
    await room.settle()


@pytest.mark.parametrize("by", [user_call, automation_call])
async def test_a_preset_temperature_is_no_choice_of_a_preset(hass, by):
    """The numbers say what a preset stands for, whoever moves them."""
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave()

    await _set_number(hass, room, "preset_away", 15.0, by())
    assert room.shown == ("away", 15.0)
    assert await wait_for(hass, lambda: room.setpoint == 15.0)
    await _set_number(hass, room, "preset_eco", 14.0, by())
    assert room.shown == ("away", 14.0)
    await _set_number(hass, room, "preset_eco", 18.5, by())
    assert room.shown == ("away", 15.0)

    await room.come_home()
    assert room.shown == ("eco", 18.5)


async def test_a_preset_number_moves_what_a_user_selected_while_away(hass):
    room = await presence_room(hass)
    await room.leave()
    await room.select("comfort")

    await _set_number(hass, room, "preset_comfort", 22.0, automation_call())
    assert room.shown == ("comfort", 22.0)
    await room.come_home()

    assert room.shown == ("comfort", 22.0)


async def test_the_cooling_number_of_away_keeps_to_the_return_setting(hass):
    room = await presence_room(
        hass, SEPARATE_COOLER, profiles=(SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler)
    )
    await room.call("set_temperature", target_temp_low=20.5, target_temp_high=26.0)
    await room.leave()

    await _set_number(hass, room, "preset_away_cool", 24.0, user_call())
    assert room.shown_range == ("away", AWAY_TARGET, 26.0)
    await _set_number(hass, room, "preset_away_cool", 27.0, user_call())
    assert room.shown_range == ("away", AWAY_TARGET, 27.0)

    await room.come_home()
    assert room.shown_range == ("none", 20.5, 26.0)


async def test_the_users_change_is_recorded_as_theirs(hass):
    room = await presence_room(hass)
    await room.leave()

    await room.select("comfort")

    change = hass.states.get(
        er.async_get(hass).async_get_entity_id(
            "sensor", "better_thermostat", f"{room.entry.entry_id}_mode_change"
        )
    )
    assert (change.state, change.attributes["actor"]) == ("preset", "user")
