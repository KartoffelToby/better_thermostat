"""A boost during the warm-up lowers the room to what the warm-up had come to.

While the room warms up, the setting it returns to is in force. A schedule
that changes it then changes what the absence returns to, boost or not.
"""

from dataclasses import replace

import pytest

from .presence_room import AWAY_TARGET, ECO_TARGET, automation_call
from .test_presence_warm_up import _at, _expecting_room

PAST_THE_WARM_UP = 120
WITHIN_THE_WARM_UP = 60


async def _after_a_boost(hass, minutes, service, **data):
    """Return a room whose boost is over, after a change made before it."""
    room = await _expecting_room(hass)
    assert await _at(room, minutes_before=30) == "preheating"
    await room.call(service, automation_call(), **data)
    await room.select("boost")
    assert room.shown[0] == "boost"
    room.bt.config = replace(room.bt.config, boost_duration_minutes=minutes)
    await room.let_pass(minutes=minutes)
    return room


@pytest.mark.parametrize(
    ("service", "data", "returned_to"),
    [
        ("set_preset_mode", {"preset_mode": "eco"}, ("eco", ECO_TARGET)),
        ("set_temperature", {"temperature": 18.5}, ("none", 18.5)),
    ],
    ids=["preset", "target"],
)
async def test_the_return_brings_back_what_a_schedule_set_before_it(
    hass, service, data, returned_to
):
    room = await _after_a_boost(hass, PAST_THE_WARM_UP, service, **data)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")

    await room.come_home()

    assert room.shown == returned_to


async def test_the_lowered_room_stays_below_the_scheduled_target(hass):
    """An absence asks for no more heat than the setting the room returns to."""
    room = await _after_a_boost(
        hass, PAST_THE_WARM_UP, "set_temperature", temperature=14.0
    )

    assert room.shown == ("away", 14.0)


async def test_a_boost_that_ends_early_leaves_the_room_warming_up(hass):
    """Somebody is still expected, so the scheduled setting applies again."""
    room = await _after_a_boost(
        hass, WITHIN_THE_WARM_UP, "set_preset_mode", preset_mode="eco"
    )

    assert (room.shown, room.phase) == (("eco", ECO_TARGET), "preheating")
