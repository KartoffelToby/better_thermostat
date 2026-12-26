"""A boost that ends by itself never leaves an occupied room in Away.

A user can select Boost while nobody is there. It ends by its duration, and
the presence decides what comes next: the lowered room while everybody is
still gone, the setting from before the absence once somebody is back.
"""

import pytest

from .presence_room import (
    AWAY_TARGET,
    COMFORT_TARGET,
    ECO_TARGET,
    presence_room,
    user_call,
)

MINUTES = 60


async def _room_boosted_while_away(hass, *, before="eco"):
    """Return a room left at ``before`` in which a user then selected Boost."""
    room = await presence_room(hass, boost_duration_minutes=MINUTES)
    await room.call("set_temperature", temperature=20.5)
    await room.select(before)
    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)
    await room.select("boost")
    assert room.shown[0] == "boost"
    return room


@pytest.mark.parametrize(
    ("before", "after"), [("eco", ("eco", ECO_TARGET)), ("none", ("none", 20.5))]
)
async def test_after_a_return_it_ends_in_the_setting_before_the_absence(
    hass, before, after
):
    room = await _room_boosted_while_away(hass, before=before)
    await room.come_home()
    assert room.shown[0] == "boost"

    await room.let_pass(minutes=MINUTES)

    assert (room.shown, room.phase) == (after, "present")


async def test_in_an_empty_home_it_ends_in_the_lowered_room(hass):
    room = await _room_boosted_while_away(hass)

    await room.let_pass(minutes=MINUTES)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")
    assert room.state_of("sensor", "mode_change") == "boost_ended"

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


async def test_the_lowered_room_after_it_stays_below_the_setting_before(hass):
    """An absence saves energy, also in a room set colder than Away."""
    room = await presence_room(hass, boost_duration_minutes=MINUTES)
    await room.call("set_temperature", temperature=14.0)
    await room.leave()
    await room.select("boost")

    await room.let_pass(minutes=MINUTES)

    assert room.shown == ("away", 14.0)


async def test_selecting_boost_twice_ends_in_the_lowered_room_as_well(hass):
    room = await _room_boosted_while_away(hass)
    await room.select("boost")

    await room.let_pass(minutes=MINUTES)
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


async def test_it_ends_in_what_a_user_had_selected_while_away(hass):
    """A setting of the user outranks the absence until somebody is back."""
    room = await presence_room(hass, boost_duration_minutes=MINUTES)
    await room.select("eco")
    await room.leave()
    await room.select("comfort")
    await room.select("boost")

    await room.let_pass(minutes=MINUTES)
    assert room.shown == ("comfort", COMFORT_TARGET)

    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_the_boosts_own_target_set_again_does_not_change_its_end(hass):
    """Only a different target ends a boost early."""
    room = await _room_boosted_while_away(hass)
    await room.call("set_temperature", temperature=room.shown[1])
    assert room.shown[0] == "boost"

    await room.let_pass(minutes=MINUTES)

    assert room.shown == ("away", AWAY_TARGET)


async def test_what_a_user_sets_during_the_boost_stays(hass):
    room = await _room_boosted_while_away(hass)
    await room.select("comfort")

    await room.let_pass(minutes=MINUTES)
    assert room.shown == ("comfort", COMFORT_TARGET)

    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_the_next_absence_during_it_returns_to_the_setting_before(hass):
    room = await _room_boosted_while_away(hass)
    await room.come_home()
    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)

    await room.let_pass(minutes=MINUTES)
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


@pytest.mark.parametrize("somebody_returned", [False, True])
async def test_a_restart_during_it_changes_nothing(hass, somebody_returned):
    room = await _room_boosted_while_away(hass)
    if somebody_returned:
        await room.come_home()
    await room.restart()
    assert room.shown[0] == "boost"

    await room.let_pass(minutes=MINUTES)
    assert room.shown == (
        ("eco", ECO_TARGET) if somebody_returned else ("away", AWAY_TARGET)
    )

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


@pytest.mark.parametrize("somebody_returned", [False, True])
async def test_a_restart_after_its_time_ends_it_like_the_tick(hass, somebody_returned):
    room = await _room_boosted_while_away(hass)

    def report_the_return():
        if somebody_returned:
            hass.states.async_set("person.anna", "home")

    await room.restart(minutes_down=2 * MINUTES, before_start=report_the_return)

    assert room.shown == (
        ("eco", ECO_TARGET) if somebody_returned else ("away", AWAY_TARGET)
    )


async def test_a_new_boost_temperature_does_not_start_its_time_anew(hass):
    room = await _room_boosted_while_away(hass)
    await room.let_pass(minutes=MINUTES / 2)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": room.entity("number", "preset_boost"), "value": 25.0},
        blocking=True,
        context=user_call(),
    )
    await room.settle()
    assert room.shown == ("boost", 25.0)

    await room.let_pass(minutes=MINUTES / 2)
    assert room.shown == ("away", AWAY_TARGET)
