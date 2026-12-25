"""A change of the presence while no TRV answers survives a restart.

The thermostat is unavailable then and saves the state it showed before. What
it saves of the absence has to belong to that same state.
"""

import pytest

from .conftest import BT_ENTITY, wait_for
from .presence_room import (
    AWAY_TARGET,
    COMFORT_TARGET,
    ECO_TARGET,
    Room,
    automation_call,
    presence_room,
)


async def _set_trv_available(room: Room, available: bool) -> None:
    room.device.set_available(available)
    expected = {"unavailable"} if not available else {"heat"}
    assert await wait_for(
        room.hass, lambda: room.hass.states.get(BT_ENTITY).state in expected
    )


async def _come_home_during_an_outage(room: Room) -> None:
    await _set_trv_available(room, False)
    await room.come_home()


async def test_a_return_during_an_outage_ends_the_absence_after_the_restart(hass):
    """The room does not stay in Away with somebody in it."""
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()
    assert room.shown == ("away", AWAY_TARGET)

    await _come_home_during_an_outage(room)
    await room.restart(before_start=lambda: room.device.set_available(True))

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")


async def test_what_a_schedule_selected_before_the_outage_is_brought_back(hass):
    """The slot of the moment counts, not the one from before the absence."""
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()
    await room.select("eco", automation_call())

    await _come_home_during_an_outage(room)
    await room.restart(before_start=lambda: room.device.set_available(True))

    assert (room.shown, room.phase) == (("eco", ECO_TARGET), "present")


async def test_a_users_away_stays_after_an_outage_and_a_restart(hass):
    """The user selected Away at home, so no return undoes it."""
    room = await presence_room(hass)
    await room.select("away")
    await room.leave()

    await _come_home_during_an_outage(room)
    await room.restart(before_start=lambda: room.device.set_available(True))

    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "present")


async def test_leaving_during_an_outage_lowers_the_room_after_the_restart(hass):
    """The room showed Comfort last, and that is what the return brings back."""
    room = await presence_room(hass)
    await room.select("comfort")
    await _set_trv_available(room, False)
    await room.report("person.anna", "not_home")
    await room.fire(minutes=15)

    await room.restart(before_start=lambda: room.device.set_available(True))
    await room.let_pass(minutes=1)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")

    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


@pytest.mark.parametrize("learns", [True, False])
async def test_the_learning_switch_keeps_a_change_made_during_an_outage(hass, learns):
    """The switch is a setting of its own and not part of the absence."""
    room = await presence_room(hass)
    switch = room.entity("switch", "learn_return_times")
    before, after = ("turn_off", "turn_on") if learns else ("turn_on", "turn_off")
    await hass.services.async_call("switch", before, {"entity_id": switch}, True)
    await _set_trv_available(room, False)
    await hass.services.async_call("switch", after, {"entity_id": switch}, True)

    await room.restart(before_start=lambda: room.device.set_available(True))

    assert room.bt.absence.learning is learns
