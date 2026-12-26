"""A boost ends one duration after a clock that was set back, not weeks later."""

from datetime import datetime, timedelta

from .boost_room import TimeMachine, boost_room, select_preset, shown
from .conftest import BT_ENTITY


async def test_a_clock_set_back_leaves_at_most_one_duration(hass):
    """The next tick notices, shows the new end, and the boost ends at it."""
    bt, _, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await time_machine.let_pass(minutes=20)

    time_machine.clock.now_value -= timedelta(days=30)
    await time_machine.let_pass(minutes=1)
    ends_at = hass.states.get(BT_ENTITY).attributes["boost_ends_at"]
    assert datetime.fromisoformat(ends_at) == time_machine.clock.utcnow() + timedelta(
        minutes=60
    )
    assert shown(hass)[0] == "boost"

    await time_machine.let_pass(minutes=60)
    assert shown(hass)[0] == "eco"


async def test_a_room_that_cooled_below_the_target_is_published_at_once(hass):
    """What a restart reads back is what the thermostat goes by."""
    bt, _, _ = await boost_room(hass, minutes=600, room_celsius=24.5)
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    key = "boost_was_below_target"
    assert hass.states.get(BT_ENTITY).attributes[key] is False

    bt.room_temperature = 23.0
    bt.end_boost_when_over()

    assert hass.states.get(BT_ENTITY).attributes[key] is True
    assert time_machine.clock is bt.clock
