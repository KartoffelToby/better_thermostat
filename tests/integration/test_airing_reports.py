"""When the reports of the room's sensors count for a running airing."""

from datetime import timedelta

import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.utils.const import CONF_AIRING_TEMPERATURE_DROP

from .conftest import WINDOW_ID, set_room_humidity, set_room_sensor
from .test_airing import Room, _room

# Room temperature and relative humidity, one report of each a minute.
COOLING_AND_DRYING = [
    (22.0, 52),
    (21.5, 53),
    (20.5, 55),
    (19.7, 57),
    (19.0, 59),
    (18.4, 61),
    (17.9, 62),
    (17.4, 63),
    (17.0, 64),
    (16.7, 65),
    (16.4, 66),
    (16.2, 67),
    (15.9, 67),
    (15.7, 67),
    (15.6, 68),
    (15.4, 68),
    (15.3, 68),
    (15.2, 68),
    (15.1, 68),
    (15.0, 68),
    (15.0, 68),
    (14.9, 68),
    (14.9, 68),
    (14.8, 68),
    (14.8, 68),
]


async def _half_a_minute(room: Room, *, tick: bool) -> None:
    """Let half a minute pass, up to the next tick or up to the next reports."""
    room.clock.advance(30)
    room.elapsed += 30
    if tick:
        async_fire_time_changed(
            room.hass, room.start + timedelta(seconds=room.elapsed + 1)
        )
    await room.settle()


async def _finished_after(
    hass, reports: list[tuple[float, int]], *, humidity_first: bool
) -> tuple[int, object]:
    """Air a room whose sensor reports both values between two ticks.

    Return the minute the airing was finished in and the reason.
    """
    temperature, humidity = reports[0]
    room = await _room(
        hass, outdoor=15.0, humidity=humidity, **{CONF_AIRING_TEMPERATURE_DROP: 10.0}
    )
    set_room_sensor(hass, temperature)
    await room.settle()
    await room.contact(WINDOW_ID, "on")
    for minute in range(1, 40):
        await _half_a_minute(room, tick=False)
        temperature, humidity = reports[min(minute, len(reports) - 1)]
        if humidity_first:
            set_room_humidity(hass, humidity)
            await room.settle()
            set_room_sensor(hass, temperature)
        else:
            set_room_sensor(hass, temperature)
            await room.settle()
            set_room_humidity(hass, humidity)
        await room.settle()
        await _half_a_minute(room, tick=True)
        if room.phase == "finished":
            return minute, room.details["reason"]
    raise AssertionError("the airing did not end")


@pytest.mark.parametrize("humidity_first", [True, False], ids=["humidity", "room"])
async def test_a_room_that_only_cools_has_no_peak(hass, humidity_first):
    """The same air at 22 °C and 55 % and at 20 °C and 62 % has not dried."""
    reports = [(22.0, 55), (22.0, 55), (22.0, 55), (20.0, 62)]

    assert await _finished_after(hass, reports, humidity_first=humidity_first) == (
        30,
        "time",
    )


@pytest.mark.parametrize("humidity_first", [True, False], ids=["humidity", "room"])
async def test_both_orders_of_the_reports_end_alike(hass, humidity_first):
    """A pair that is on its way leaves nothing behind that ends the airing.

    A computed course of a room that cools fast while it dries. Judged on the
    temperature report alone, it would end 9 minutes early in one order.
    """
    minute, reason = await _finished_after(
        hass, COOLING_AND_DRYING, humidity_first=humidity_first
    )

    assert (minute, reason) == (24, "humidity")


async def test_a_humidity_report_waits_for_the_next_tick(hass):
    """The room temperature that belongs to it may still be on its way."""
    room = await _room(hass, outdoor=15.0, humidity=80)
    await room.contact(WINDOW_ID, "on")
    set_room_humidity(hass, 40)
    await room.let_pass(1)
    set_room_humidity(hass, 25)
    await room.let_pass(7)

    room.clock.advance(90)
    set_room_humidity(hass, 26)
    await room.settle()
    assert room.phase == "airing"

    await room.let_pass(1)
    assert room.phase == "finished"
    assert room.details["reason"] == "humidity"


@pytest.mark.parametrize(
    ("reports", "reason"), [(False, "time"), (True, "humidity")], ids=["silent", "same"]
)
async def test_a_sensor_counts_from_its_first_report_of_the_airing(
    hass, reports, reason
):
    """A report of the same value counts, silence in a cooling room does not."""
    room = await _room(hass, outdoor=0.0, humidity=60)
    set_room_sensor(hass, 22.0)
    await room.settle()
    await room.contact(WINDOW_ID, "on")

    for minute in range(1, 25):
        set_room_sensor(hass, round(22.0 - 0.3 * min(minute, 10), 1))
        if reports:
            set_room_humidity(hass, 60)
        await room.let_pass(1)

    assert room.phase == "finished"
    assert room.details["reason"] == reason
