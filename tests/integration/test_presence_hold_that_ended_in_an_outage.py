"""A setting a user held ends with its absence, also while no TRV answers.

The thermostat is unavailable then and saves the state it showed before. A
later absence is a new one, and nothing of the user holds in it.
"""

import pytest

from .presence_room import ANNA, AWAY_TARGET, ECO_TARGET, automation_call, presence_room
from .test_presence_restart_after_an_outage import _come_home_during_an_outage


async def _back_and_gone_during_an_outage(hass, held, **options):
    """Hold ``held`` in an absence that ends and is followed by one, unseen."""
    room = await presence_room(hass, **options)
    await room.select("comfort")
    await room.leave()
    await room.select(held)
    assert room.shown[0] == held

    await _come_home_during_an_outage(room)
    await room.report(ANNA, "not_home")
    await room.fire(minutes=15)
    await room.restart(before_start=lambda: room.device.set_available(True))
    await room.let_pass(minutes=1)
    return room


async def test_the_next_absence_lowers_the_room_after_the_restart(hass):
    room = await _back_and_gone_during_an_outage(hass, "eco")
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


async def test_a_schedule_decides_again_what_the_room_returns_to(hass):
    room = await _back_and_gone_during_an_outage(hass, "eco")
    await room.select("sleep", automation_call())
    assert room.shown[0] == "away"

    await room.come_home()
    assert room.shown[0] == "sleep"


async def test_an_away_the_user_selected_is_what_the_room_returns_to(hass):
    """The user's choice outlasts the absence, so no return undoes it."""
    room = await _back_and_gone_during_an_outage(hass, "away")
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "present")


async def test_a_boost_of_the_absence_before_is_not_returned_to(hass):
    room = await _back_and_gone_during_an_outage(
        hass, "boost", boost_duration_minutes=0
    )
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert room.shown[0] == "comfort"


@pytest.mark.parametrize("comes_back", [True, False])
async def test_a_hold_whose_absence_goes_on_survives_the_restart(hass, comes_back):
    """Only a return ends what the user set."""
    room = await presence_room(hass)
    await room.leave()
    await room.select("eco")
    room.device.set_available(False)
    await room.fire(minutes=5)
    if comes_back:
        await room.report(ANNA, "home")

    await room.restart(before_start=lambda: room.device.set_available(True))
    await room.let_pass(minutes=1)

    assert room.shown == ("eco", ECO_TARGET)
    assert room.phase == ("present" if comes_back else "away")
