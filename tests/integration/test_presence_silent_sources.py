"""A source that falls silent cools no room and teaches no return."""

import pytest

from custom_components.better_thermostat.core.expected_return import AbsenceSample

from .presence_room import ANNA, COMFORT_TARGET, MOTION, presence_room
from .test_presence_warm_up import LEFT, _learn, _local


async def test_a_dead_motion_sensor_cools_no_occupied_room(hass):
    room = await presence_room(hass, sensors=(MOTION,))
    await room.select("comfort")
    await room.report(MOTION, "off")
    await room.let_pass(minutes=5)
    await room.report(MOTION, "unavailable")
    await room.let_pass(minutes=40)
    assert room.shown == ("comfort", COMFORT_TARGET)

    await room.leave(minutes=15)
    await room.come_home()
    await room.let_pass(minutes=40)

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")


async def _absent_and_learning(hass):
    room = await presence_room(hass)
    await _learn(hass, room, "on")
    room.set_time(_local(LEFT))
    await room.leave()
    return room


async def test_an_absence_a_silent_tracker_ends_after_a_restart_is_no_sample(hass):
    """Somebody came back in five hours of downtime, and nobody knows when."""
    room = await _absent_and_learning(hass)

    await room.restart(
        minutes_down=300, before_start=lambda: hass.states.async_set(ANNA, "unknown")
    )
    await room.come_home()

    assert (room.phase, room.bt.absence.samples) == ("present", ())


@pytest.mark.parametrize("silence", ["unknown", "unavailable"])
async def test_an_absence_that_ends_out_of_silence_is_no_sample(hass, silence):
    room = await _absent_and_learning(hass)
    await room.let_pass(minutes=60)

    await room.report(ANNA, silence)
    await room.let_pass(minutes=60)
    await room.come_home()

    assert (room.phase, room.bt.absence.samples) == ("present", ())


async def test_a_tracker_that_answered_again_is_heard(hass):
    room = await _absent_and_learning(hass)
    await room.restart(before_start=lambda: hass.states.async_set(ANNA, "unknown"))

    await room.report(ANNA, "not_home")
    await room.let_pass(minutes=80)
    await room.come_home()

    assert room.bt.absence.samples == (AbsenceSample(LEFT, 90),)
