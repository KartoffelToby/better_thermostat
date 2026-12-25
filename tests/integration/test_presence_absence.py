"""A room is lowered while nobody is there, and gets its setting back."""

from homeassistant.components.climate import HVACMode
import pytest

from .conftest import BT_ENTITY, set_room_sensor, wait_for
from .device_profiles import SEPARATE_COOLER
from .presence_room import (
    ANNA,
    AWAY_TARGET,
    BEN,
    COMFORT_TARGET,
    MOTION,
    PRESETS,
    presence_room,
)


async def test_the_room_is_away_after_ten_minutes_without_anybody(hass):
    room = await presence_room(hass, persons=(ANNA, BEN))
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)

    await room.leave(ANNA, minutes=30)
    assert room.shown == ("comfort", COMFORT_TARGET)
    await room.leave(BEN, minutes=9)
    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")

    await room.let_pass(minutes=1)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")
    assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)

    await room.come_home(ANNA)
    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)


async def test_the_users_own_target_comes_back(hass):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)

    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert room.shown == ("none", 20.5)


async def test_both_targets_of_a_room_with_a_cooler_come_back(hass):
    room = await presence_room(
        hass, SEPARATE_COOLER, profiles=(SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler)
    )
    await room.call("set_temperature", target_temp_low=20.5, target_temp_high=25.5)

    await room.leave()
    assert room.shown_range == ("away", AWAY_TARGET, 28.0)

    await room.come_home()
    assert room.shown_range == ("none", 20.5, 25.5)


async def test_a_short_absence_writes_nothing(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    room.device.set_temperature_calls.clear()

    await room.leave(minutes=9)
    await room.come_home()
    await room.let_pass(minutes=5)

    assert room.shown == ("comfort", COMFORT_TARGET)
    assert room.device.set_temperature_calls == []


async def test_an_empty_room_is_away_after_half_an_hour(hass):
    room = await presence_room(hass, sensors=(MOTION,))
    await room.select("comfort")

    await room.report(MOTION, "off")
    await room.let_pass(minutes=29)
    assert room.phase == "present"
    await room.let_pass(minutes=1)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")

    await room.report(MOTION, "on")
    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")


@pytest.mark.parametrize("state", ["unknown", "unavailable"])
async def test_a_failing_tracker_cools_no_room(hass, state):
    room = await presence_room(hass)
    await room.select("comfort")

    await room.report(ANNA, state)
    await room.let_pass(minutes=60)

    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_another_zone_is_an_absence_and_a_guest_switch_is_not(hass):
    guest = "input_boolean.guest"
    room = await presence_room(hass, persons=(ANNA, guest))
    await room.select("comfort")
    await room.report(guest, "on")

    await room.report(ANNA, "Work")
    await room.let_pass(minutes=60)
    assert room.phase == "present"

    await room.report(guest, "off")
    await room.let_pass(minutes=10)
    assert room.phase == "away"


@pytest.mark.parametrize("preset", ["none", "sleep"])
async def test_an_absence_never_raises_the_target(hass, preset):
    """Away stands at 16 °C, and the room was on less than that."""
    room = await presence_room(hass, room_celsius=12.0)
    if preset == "none":
        await room.call("set_temperature", temperature=14.0)
    else:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": room.entity("number", "preset_sleep"), "value": 14.0},
            blocking=True,
        )
        await room.select("sleep")
    assert await wait_for(hass, lambda: room.setpoint == 14.0)
    room.device.set_temperature_calls.clear()

    await room.leave()
    assert room.shown == ("away", 14.0)
    assert room.device.set_temperature_calls == []

    await room.come_home()
    assert room.shown == (preset, 14.0)


async def test_an_absence_never_lowers_the_cooling_target(hass):
    room = await presence_room(
        hass, SEPARATE_COOLER, profiles=(SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler)
    )
    await room.call("set_temperature", target_temp_low=14.0, target_temp_high=29.0)

    await room.leave()

    assert room.shown_range == ("away", 14.0, 29.0)


async def test_a_thermostat_without_a_source_has_no_presence(hass):
    room = await presence_room(hass, persons=())
    await room.select("comfort")
    set_room_sensor(hass, 18.4)

    await room.let_pass(minutes=60)

    assert room.shown == ("comfort", COMFORT_TARGET)
    assert room.entity("sensor", "presence") is None
    assert not [
        name
        for name in hass.states.get(BT_ENTITY).attributes
        if "presence" in name or "absence" in name
    ]


async def test_a_mode_change_during_an_absence_applies(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()

    await room.call("set_hvac_mode", hvac_mode=HVACMode.OFF)
    assert room.bt.bt_hvac_mode == HVACMode.OFF
    await room.come_home()

    assert room.shown[0] == "comfort"
    assert room.bt.bt_hvac_mode == HVACMode.OFF


async def test_every_enabled_preset_comes_back(hass):
    room = await presence_room(hass)
    for preset in PRESETS:
        if preset in ("boost", "away"):
            continue
        await room.select(preset)
        await room.leave()
        assert room.shown[0] == "away"
        await room.come_home()
        assert room.shown[0] == preset
