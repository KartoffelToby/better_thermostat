"""A window contact that drops out for a moment does not end the airing.

The close delay covers the gap, as it does for the heating. Only a contact
that reports the window closed ends the airing at once.
"""

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
import pytest

from custom_components.better_thermostat.utils.const import (
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
)

from . import test_purpose_specific_automations as automations
from .conftest import BT_ENTITY, WINDOW_ID, wait_for
from .test_airing import Room, _room

OUT_OF_REACH = 10_000_000


async def _finished_room(hass, *, open_delay: int = 0, close_delay: int) -> Room:
    delays = {
        CONF_WINDOW_OFF_DELAY: open_delay,
        CONF_WINDOW_OFF_DELAY_AFTER: close_delay,
    }
    room = await _room(hass, outdoor=0.0, **delays)
    await room.contact(WINDOW_ID, "on")
    await room.let_pass(10)
    assert room.phase == "finished"
    return room


async def _drop_out(room: Room, state: str | None) -> None:
    """Take the contact away, None for one that is removed."""
    if state is None:
        room.hass.states.async_remove(WINDOW_ID)
        await room.settle()
    else:
        await room.contact(WINDOW_ID, state)


@pytest.mark.parametrize("state", [STATE_UNAVAILABLE, STATE_UNKNOWN, None])
async def test_a_short_dropout_keeps_the_airing(hass, state):
    """The window was open all along, so the trigger has nothing to add."""
    room = await _finished_room(hass, close_delay=OUT_OF_REACH)
    before = room.details
    calls = await automations._arm(hass, "airing_finished", {"entity_id": BT_ENTITY})

    await _drop_out(room, state)
    assert room.phase == "finished"
    await room.contact(WINDOW_ID, "on")
    await room.let_pass(12)

    assert room.phase == "finished"
    assert room.details == before
    assert calls == []


async def test_a_dropout_that_outlasts_the_close_delay_ends_the_airing(hass):
    """The thermostat then takes the window for closed and heats again."""
    room = await _finished_room(hass, close_delay=300)

    await _drop_out(room, STATE_UNAVAILABLE)

    assert room.phase == "finished"
    room.clock.advance(300)
    assert await wait_for(hass, lambda: room.phase == "closed")
    assert room.bt.window_open is False


async def test_a_dropout_ends_the_airing_at_once_without_a_close_delay(hass):
    """Nothing covers the gap, for the heating as little as for the airing."""
    room = await _finished_room(hass, close_delay=0)

    await _drop_out(room, STATE_UNAVAILABLE)

    assert room.phase == "closed"


async def test_a_dropout_within_the_open_delay_ends_the_airing(hass):
    """The thermostat had not taken the window for open yet."""
    room = await _finished_room(hass, open_delay=OUT_OF_REACH, close_delay=300)

    await _drop_out(room, STATE_UNAVAILABLE)

    assert room.phase == "closed"


async def test_a_closed_contact_ends_the_airing_during_a_dropout(hass):
    """The contact is back and says so."""
    room = await _finished_room(hass, close_delay=OUT_OF_REACH)
    await _drop_out(room, STATE_UNAVAILABLE)

    await room.contact(WINDOW_ID, "off")

    assert room.phase == "closed"


async def test_switching_the_detection_off_ends_a_dropout(hass):
    """Without the detection there is no close delay left to wait for."""
    room = await _finished_room(hass, close_delay=OUT_OF_REACH)
    await _drop_out(room, STATE_UNAVAILABLE)

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.bt_test_window_detection"},
        blocking=True,
    )
    await room.settle()

    assert room.phase == "closed"
