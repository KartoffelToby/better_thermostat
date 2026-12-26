"""An airing that starts without a room temperature takes its first one later.

A report of the room sensor can wait behind a slow write to a TRV. By the time
it is handled, a tick may have taken a newer reading as the first one.
"""

from unittest.mock import patch

from custom_components.better_thermostat import climate

from . import test_airing_temperature_drop as cooling
from .conftest import set_room_sensor
from .test_airing import AIRING, observations_taken
from .test_airing_observations import _SlowTrvWrite


async def _airing_without_a_temperature(hass):
    _entry, bt = await cooling._room(hass, 21.0)
    hass.states.async_set("sensor.room_temperature", "unavailable")
    await observations_taken(hass, bt)
    await cooling._open_window(hass, bt)
    assert hass.states.get(AIRING).state == "airing"
    return bt


async def test_a_report_older_than_the_first_temperature_is_no_drop(hass):
    """The room warmed from 17 to 22 degrees, whatever order it is handled in."""
    bt = await _airing_without_a_temperature(hass)
    write = _SlowTrvWrite()

    with patch.object(climate, "trigger_temperature_change", new=write):
        set_room_sensor(hass, 17.0)
        await hass.async_block_till_done()
        set_room_sensor(hass, 22.0)
        await hass.async_block_till_done()
        bt.observe_airing()
        write.release.set()
        await observations_taken(hass, bt)

    assert hass.states.get(AIRING).state == "airing"


async def test_a_report_newer_than_the_first_temperature_is_a_drop(hass):
    """The room was that cold after its first temperature, so the airing ends."""
    bt = await _airing_without_a_temperature(hass)
    write = _SlowTrvWrite()

    with patch.object(climate, "trigger_temperature_change", new=write):
        set_room_sensor(hass, 22.0)
        await hass.async_block_till_done()
        set_room_sensor(hass, 17.0)
        await hass.async_block_till_done()
        set_room_sensor(hass, 21.0)
        await hass.async_block_till_done()
        write.release.set()
        await observations_taken(hass, bt)

    airing = hass.states.get(AIRING)
    assert airing.state == "finished"
    assert airing.attributes["reason"] == "temperature_drop"
