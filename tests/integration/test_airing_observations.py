"""Which of its readings the thermostat judges an airing on, and when."""

import asyncio
from unittest.mock import patch

from homeassistant.components.number import SERVICE_SET_VALUE
import pytest

from custom_components.better_thermostat import climate
from custom_components.better_thermostat.utils.const import CONF_AIRING_TEMPERATURE_DROP

from . import test_airing_temperature_drop as cooling
from .conftest import WINDOW_ID, set_room_humidity, set_room_sensor, wait_for
from .test_airing import AIRING, Room, _room, observations_taken

THRESHOLD = "number.bt_test_outdoor_temperature_threshold"
DROP = "number.bt_test_airing_temperature_drop"


async def _set_number(hass, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        "number",
        SERVICE_SET_VALUE,
        {"entity_id": entity_id, "value": value},
        blocking=True,
    )


# --- A changed setting ------------------------------------------------------


async def test_a_threshold_that_ends_the_heating_finishes_no_airing(hass):
    """The outdoor check behind the threshold decides whether the room heats."""
    room = await _room(hass, outdoor=15.0)
    await room.contact(WINDOW_ID, "on")
    await room.let_pass(29)
    room.clock.advance(60)

    await _set_number(hass, THRESHOLD, 10)
    assert await wait_for(hass, lambda: room.bt.call_for_heat is False)
    await room.let_pass(2)

    assert room.phase == "airing"


async def test_only_the_drop_is_judged_when_a_setting_changes(hass):
    """A changed threshold leaves the airing to the next tick."""
    room = await _room(hass, outdoor=15.0)
    with patch.object(
        climate, "step_airing", side_effect=climate.step_airing
    ) as observed:
        await _set_number(hass, THRESHOLD, 21)
        await room.settle()
        assert observed.call_count == 0

        await _set_number(hass, DROP, 3.0)
        await room.settle()
        assert observed.call_count == 1


# --- The reading a report carries -------------------------------------------


class _SlowTrvWrite:
    """Holds the thermostat inside the handling of each room reading."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self._handle = climate.trigger_temperature_change

    async def __call__(self, thermostat, event) -> None:
        await self.release.wait()
        await self._handle(thermostat, event)


async def test_a_report_that_crosses_the_limit_is_not_lost_behind_a_newer_one(hass):
    """The room was that cold, although a warmer reading has arrived meanwhile."""
    _entry, bt = await cooling._room(hass, 21.9)
    await cooling._open_window(hass, bt)
    write = _SlowTrvWrite()

    with patch.object(climate, "trigger_temperature_change", new=write):
        set_room_sensor(hass, 17.9)
        await hass.async_block_till_done()
        set_room_sensor(hass, 18.4)
        await hass.async_block_till_done()
        write.release.set()
        await observations_taken(hass, bt)

    airing = hass.states.get(AIRING)
    assert airing.state == "finished"
    assert airing.attributes["reason"] == "temperature_drop"


async def test_a_report_from_before_the_opening_says_nothing_about_the_airing(hass):
    """A cold reading that waited its turn is no drop since the opening."""
    _entry, bt = await cooling._room(hass, 21.0)
    write = _SlowTrvWrite()

    with patch.object(climate, "trigger_temperature_change", new=write):
        set_room_sensor(hass, 16.0)
        await hass.async_block_till_done()
        set_room_sensor(hass, 21.0)
        await hass.async_block_till_done()
        hass.states.async_set(WINDOW_ID, "on")
        assert await wait_for(hass, lambda: hass.states.get(AIRING).state == "airing")
        write.release.set()
        await observations_taken(hass, bt)

    assert hass.states.get(AIRING).state == "airing"


@pytest.mark.parametrize("reading", ["unavailable", "cold", None])
async def test_a_report_without_a_temperature_ends_nothing(hass, reading):
    """The airing goes on and is judged on the readings that follow."""
    _entry, bt = await cooling._room(hass, 21.9)
    await cooling._open_window(hass, bt)

    if reading is None:
        hass.states.async_remove("sensor.room_temperature")
    else:
        hass.states.async_set("sensor.room_temperature", reading)
    await observations_taken(hass, bt)
    assert hass.states.get(AIRING).state == "airing"

    await cooling._report(hass, bt, 17.9)
    assert hass.states.get(AIRING).state == "finished"


# --- The humidity between two ticks -----------------------------------------


async def _finished_after_a_cooling(room: Room, between) -> tuple[int, object]:
    """Cool the air of an open room without drying it, humidity report first.

    ``between`` runs while only the humidity has reported.
    """
    await room.let_pass(3)
    set_room_humidity(room.hass, 62)
    await room.settle()
    await between()
    set_room_sensor(room.hass, 20.0)
    await room.settle()
    for minute in range(4, 40):
        await room.let_pass(1)
        if room.phase == "finished":
            return minute, room.details["reason"]
    raise AssertionError("the airing did not end")


async def _open_room(hass) -> Room:
    room = await _room(hass, outdoor=15.0, humidity=55)
    set_room_sensor(hass, 22.0)
    await room.settle()
    await room.contact(WINDOW_ID, "on")
    return room


async def test_an_update_of_the_open_contact_takes_no_humidity(hass):
    """A battery level of the contact says nothing about the air."""
    room = await _open_room(hass)

    async def update() -> None:
        hass.states.async_set(WINDOW_ID, "on", {"battery": 80})
        await room.settle()

    assert await _finished_after_a_cooling(room, update) == (30, "time")


async def test_a_changed_drop_takes_no_humidity(hass):
    """Setting the limit between two reports leaves the humidity alone."""
    room = await _open_room(hass)

    async def change() -> None:
        await _set_number(hass, DROP, 3.0)
        await room.settle()

    assert await _finished_after_a_cooling(room, change) == (30, "time")


async def test_the_fall_counts_from_the_air_at_the_opening(hass):
    """The humidity may have fallen before the first tick."""
    room = await _room(
        hass, outdoor=15.0, humidity=80, **{CONF_AIRING_TEMPERATURE_DROP: 10.0}
    )
    await room.contact(WINDOW_ID, "on")
    set_room_humidity(hass, 40)
    await room.settle()

    await room.let_pass(9)

    assert room.phase == "finished"
    assert room.details["reason"] == "humidity"
