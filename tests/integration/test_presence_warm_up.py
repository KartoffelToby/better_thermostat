"""The room is warm when somebody is expected back."""

from datetime import datetime, timedelta

from homeassistant.components.climate import HVACMode
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.core.expected_return import AbsenceSample

from .conftest import set_room_sensor, wait_for
from .presence_room import (
    ANNA,
    AWAY_TARGET,
    COMFORT_TARGET,
    ECO_TARGET,
    automation_call,
    presence_room,
)

LEFT = datetime(2026, 3, 23, 8, 0)
RETURN = LEFT.replace(hour=17)


async def _expecting_room(hass, *, preset="comfort", rate=0.0125, room_celsius=19.0):
    """Return a room left at eight, in which 17:00 is the usual return.

    At 19 °C it is 2 K colder than Comfort.
    """
    room = await presence_room(hass, room_celsius=room_celsius)
    room.bt.absence.samples = tuple(
        AbsenceSample(LEFT - timedelta(weeks=week), 540) for week in (3, 2, 1)
    )
    room.set_time(_local(LEFT))
    await _learn(hass, room, "on")
    room.bt.heating_power = rate
    await room.select(preset)
    await room.leave()
    assert room.phase == "away"
    return room


def _local(moment: datetime) -> datetime:
    return moment.replace(tzinfo=dt_util.get_default_time_zone())


async def _learn(hass, room, position):
    await hass.services.async_call(
        "switch",
        f"turn_{position}",
        {"entity_id": room.entity("switch", "learn_return_times")},
        blocking=True,
    )
    await room.settle()


async def _at(room, *, minutes_before: float) -> str:
    """Move on to a moment before the expected return; return the phase."""
    room.set_time(_local(RETURN) - timedelta(minutes=minutes_before + 1))
    await room.let_pass(minutes=1)
    return room.phase


async def test_the_setting_comes_back_as_long_before_as_the_room_needs(hass):
    """2 K at 0.0125 K/min take 160 minutes."""
    room = await _expecting_room(hass)

    assert await _at(room, minutes_before=161) == "away"
    assert room.shown == ("away", AWAY_TARGET)
    await room.let_pass(minutes=1)

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "preheating")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    for sensor in ("target_change", "mode_change"):
        assert room.state_of("sensor", sensor) == "preheating"


async def test_the_return_changes_only_the_phase(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    room.device.set_temperature_calls.clear()

    await room.come_home()

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")
    assert room.device.set_temperature_calls == []
    assert room.state_of("sensor", "mode_change") == "preheating"


async def test_nobody_back_an_hour_later_lowers_the_room_for_good(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"
    assert await _at(room, minutes_before=-59) == "preheating"

    await room.let_pass(minutes=1)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")

    room.set_time(_local(RETURN) - timedelta(minutes=30))
    await room.let_pass(minutes=5)
    assert room.phase == "away"
    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_no_warm_up_without_a_room_temperature(hass):
    room = await _expecting_room(hass)
    set_room_sensor(hass, "unavailable")
    await room.let_pass(minutes=5)

    assert await _at(room, minutes_before=30) == "away"
    assert room.shown == ("away", AWAY_TARGET)


async def test_no_warm_up_while_the_room_is_off(hass):
    room = await _expecting_room(hass)
    await room.call("set_hvac_mode", hvac_mode=HVACMode.OFF)
    assert await _at(room, minutes_before=30) == "away"

    await room.call("set_hvac_mode", hvac_mode=HVACMode.HEAT)
    await room.let_pass(minutes=1)
    assert room.phase == "preheating"
    await room.call("set_hvac_mode", hvac_mode=HVACMode.OFF)
    await room.let_pass(minutes=1)
    assert room.shown == ("away", AWAY_TARGET)


async def test_no_warm_up_while_a_setting_of_the_user_holds(hass):
    room = await _expecting_room(hass)
    await room.call("set_temperature", temperature=17.0)

    assert await _at(room, minutes_before=30) == "away"
    assert room.shown == ("none", 17.0)


async def test_what_a_user_sets_during_the_warm_up_stays(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"

    await room.call("set_temperature", temperature=18.0)
    assert room.phase == "away"
    assert await _at(room, minutes_before=-90) == "away"
    assert room.shown == ("none", 18.0)
    await room.come_home()

    assert room.shown == ("none", 18.0)


async def test_a_schedule_applies_at_once_during_the_warm_up(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"

    for preset in ("away", "boost"):
        await room.select(preset, automation_call())
        assert room.shown == ("comfort", COMFORT_TARGET)
    await room.select("eco", automation_call())
    assert (room.shown, room.phase) == (("eco", ECO_TARGET), "preheating")
    await room.call("set_temperature", automation_call(), temperature=20.0)
    assert (room.shown, room.phase) == (("none", 20.0), "preheating")

    assert await _at(room, minutes_before=-60) == "away"
    assert room.shown == ("away", AWAY_TARGET)
    await room.come_home()
    assert room.shown == ("none", 20.0)


async def test_learning_switched_off_brings_away_back(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"

    await _learn(hass, room, "off")
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")
    await room.come_home()

    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_a_restart_continues_the_warm_up(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"

    await room.restart(minutes_down=5)

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "preheating")
    assert await _at(room, minutes_before=-60) == "away"
    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_a_restart_forgets_no_sample_the_warm_up_rests_on(hass):
    """The oldest of three samples turns eight weeks old during the absence."""
    room = await _expecting_room(hass)
    await room.come_home()
    room.bt.absence.samples = tuple(
        AbsenceSample(LEFT + timedelta(hours=1) - timedelta(weeks=week), 480)
        for week in (8, 2, 1)
    )
    room.set_time(_local(LEFT) + timedelta(hours=1))
    await room.leave()
    assert await _at(room, minutes_before=30) == "preheating"

    await room.restart()

    assert room.phase == "preheating"


async def test_a_restart_after_giving_up_starts_no_second_warm_up(hass):
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"
    assert await _at(room, minutes_before=-60) == "away"

    await room.restart()
    room.set_time(_local(RETURN) - timedelta(minutes=20))
    await room.let_pass(minutes=5)

    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")


async def test_an_absence_that_starts_within_the_warm_up_writes_nothing(hass):
    """The room would be lowered for a minute only."""
    room = await presence_room(hass, room_celsius=19.0)
    room.bt.absence.samples = tuple(
        AbsenceSample(LEFT - timedelta(weeks=week), 60) for week in (3, 2, 1)
    )
    room.set_time(_local(LEFT))
    await _learn(hass, room, "on")
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    room.device.set_temperature_calls.clear()

    await room.leave()
    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "preheating")
    assert room.device.set_temperature_calls == []

    await room.let_pass(minutes=111)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")


@pytest.mark.parametrize("boosted_by", ["user", "automation"])
async def test_a_boost_is_not_what_the_room_warms_up_to(hass, boosted_by):
    room = await presence_room(hass, room_celsius=17.0)
    room.bt.absence.samples = tuple(
        AbsenceSample(LEFT - timedelta(weeks=week), 60) for week in (3, 2, 1)
    )
    room.set_time(_local(LEFT))
    await _learn(hass, room, "on")
    await room.select("eco")
    await room.select("boost", None if boosted_by == "user" else automation_call())

    await room.leave(ANNA)

    assert (room.shown, room.phase) == (("eco", ECO_TARGET), "preheating")
