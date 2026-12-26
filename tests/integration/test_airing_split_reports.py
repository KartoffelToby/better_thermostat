"""A tick can fall between the reports of the humidity and the temperature.

Both belong to one measurement, but Home Assistant gets them one after the
other. The values of two measurements show vapour the room never had.
"""

import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.utils.const import CONF_AIRING_TEMPERATURE_DROP

from .conftest import WINDOW_ID
from .test_airing import Room, _room, timedelta

SECONDS_AROUND_THE_TICK = 5
MILD = 15.0
ONLY_COOLS = [(22.0, 55), (22.0, 55), (22.0, 55), (20.0, 62)]


async def _seconds_pass(room: Room, seconds: float, *, tick: bool = False) -> None:
    room.clock.advance(seconds)
    room.elapsed += seconds
    if tick:
        async_fire_time_changed(
            room.hass, room.start + timedelta(seconds=room.elapsed + 1)
        )
    await room.settle()


async def _report(room: Room, entity_id: str, value: float) -> None:
    """Report a value at the time of the thermostat's clock."""
    state = room.hass.states.get(entity_id)
    room.hass.states.async_set(
        entity_id,
        str(value),
        state.attributes,
        timestamp=room.clock.utcnow().timestamp(),
    )
    await room.settle()


async def _aired_room(hass, outdoor: float = MILD) -> Room:
    room = await _room(
        hass, outdoor=outdoor, humidity=55, **{CONF_AIRING_TEMPERATURE_DROP: 10.0}
    )
    await _report(room, room.bt.sensor_entity_id, 22.0)
    await room.contact(WINDOW_ID, "on")
    return room


@pytest.mark.parametrize("humidity_first", [True, False], ids=["humidity", "room"])
async def test_a_tick_between_the_two_reports_sees_no_peak(hass, humidity_first):
    """The same air at 22 °C and 55 % and at 20 °C and 62 % has not dried."""
    room = await _aired_room(hass)
    sensors = [(room.bt.humidity_sensor_entity_id, 1), (room.bt.sensor_entity_id, 0)]
    first, second = sensors if humidity_first else reversed(sensors)

    for minute in range(1, 40):
        before = ONLY_COOLS[min(minute - 1, len(ONLY_COOLS) - 1)]
        now = ONLY_COOLS[min(minute, len(ONLY_COOLS) - 1)]
        await _seconds_pass(room, SECONDS_AROUND_THE_TICK)
        await _report(room, second[0], before[second[1]])
        await _seconds_pass(room, 60 - 2 * SECONDS_AROUND_THE_TICK)
        await _report(room, first[0], now[first[1]])
        await _seconds_pass(room, SECONDS_AROUND_THE_TICK, tick=True)
        if room.phase == "finished":
            break

    assert (minute, room.details["reason"]) == (30, "time")


async def test_a_humidity_that_changes_alone_counts(hass):
    """A room that keeps its temperature reports none, and it dries all the same."""
    room = await _aired_room(hass)

    for minute in range(1, 25):
        await _seconds_pass(room, 20)
        await _report(room, room.bt.humidity_sensor_entity_id, max(35, 55 - 5 * minute))
        await _seconds_pass(room, 40, tick=True)
        if room.phase == "finished":
            break

    assert (minute, room.details["reason"]) == (12, "humidity")
