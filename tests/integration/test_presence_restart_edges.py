"""What a restart must not write, and stored times no clock can show."""

import logging

import pytest

from .presence_room import ANNA, AWAY_TARGET, COMFORT_TARGET, presence_room
from .test_presence_restart import _ABSENCE, _RUNNING, _started_from

EDGES = [
    "0001-01-01T00:00:00+00:00",
    "0001-01-01T00:00:00+14:00",
    "9999-12-31T23:59:59-10:00",
    "9999-12-31T23:59:59+00:00",
]


@pytest.mark.parametrize("edge", EDGES)
@pytest.mark.parametrize("zone", ["US/Pacific", "Europe/Berlin"])
@pytest.mark.parametrize("person", ["home", "not_home"])
async def test_a_time_at_the_edge_of_the_calendar_is_ignored(
    hass, hass_storage, caplog, edge, zone, person
):
    """The room comes up, and the absence goes on or ends as the person says."""
    await hass.config.async_set_time_zone(zone)
    moments = dict.fromkeys(
        ("started_at", "persons_gone_since", "room_empty_since", "person_returned_at"),
        edge,
    )
    samples = [{"began_at": edge[:19], "minutes": 540}] * 5

    room = await _started_from(
        hass,
        hass_storage,
        extra={"absence": _ABSENCE | {"learning": True}},
        stored=_RUNNING | moments | {"samples": samples},
        person=person,
    )

    assert room.shown == (
        ("comfort", COMFORT_TARGET) if person == "home" else ("away", AWAY_TARGET)
    )
    assert room.bt.absence.samples == ()
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("preset", ["none", "sleep"])
async def test_a_restart_never_tells_the_trv_more_than_the_return_setting(hass, preset):
    """Away stands at 16 °C, and the room was lowered to 14 °C."""
    room = await presence_room(hass, room_celsius=12.0)
    if preset == "none":
        await room.call("set_temperature", temperature=14.0)
    else:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": room.entity("number", "preset_sleep"), "value": 14.0},
            blocking=True,
        )
        await room.select("sleep")
    await room.leave()
    assert room.shown == ("away", 14.0)
    room.device.set_temperature_calls.clear()

    await room.restart(minutes_down=5)

    assert room.shown == ("away", 14.0)
    assert [c for c in room.device.set_temperature_calls if c != 14.0] == []
    await room.report(ANNA, "home")
    assert room.shown == (preset, 14.0)
