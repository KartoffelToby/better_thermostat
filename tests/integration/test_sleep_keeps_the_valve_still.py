"""While Sleep heats the room, a directly driven valve is set once and rests."""

import pytest

from custom_components.better_thermostat.utils.quiet_valve import mean_resting_percent

from .conftest import WINDOW_ID
from .device_profiles import VALVE_TRV
from .sleep_room import sleep_room

VALVE_MODES = [
    "mpc_v2_calibration",
    "mpc_calibration",
    "pid_calibration",
    "tpi_calibration",
    "heating_power_calibration",
]
NIGHT = (17.2, 17.4, 17.1, 17.6, 17.3, 17.8)


@pytest.mark.parametrize("mode", VALVE_MODES)
async def test_the_valve_is_set_once_and_then_rests(hass, mode):
    """A night within a kelvin of the target moves the valve once at most."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=mode)
    await room.select("sleep")
    opening = room.opening()
    assert opening > 0
    written = len(room.openings())

    await room.night(*NIGHT)

    assert room.openings()[written:] == []
    assert room.opening() == opening


@pytest.mark.parametrize("mode", VALVE_MODES)
async def test_a_tolerance_of_zero_controls_sleep_as_before(hass, mode):
    """The same night without the setting moves the valve every now and then."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=mode, tolerance=0)
    await room.select("sleep")
    written = len(room.openings())

    await room.night(*NIGHT)

    assert room.openings()[written:] != []


@pytest.mark.parametrize("mode", VALVE_MODES)
async def test_another_preset_is_controlled_as_before(hass, mode):
    """The quiet belongs to Sleep, not to the hour of the day."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=mode, room_celsius=18.5)
    await room.select("eco")
    written = len(room.openings())

    await room.night(*(celsius + 1.0 for celsius in NIGHT))

    assert room.openings()[written:] != []


@pytest.mark.parametrize("mode", ["mpc_v2_calibration", "tpi_calibration"])
async def test_a_room_that_gets_too_cold_is_corrected_once_an_hour(hass, mode):
    """More than the tolerance below the target opens the valve further."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=mode, room_celsius=17.9)
    await room.select("sleep")
    held = room.opening()
    written = len(room.openings())

    await room.pass_time(minutes=30)
    await room.reads(16.5)
    await room.pass_time(minutes=10)
    assert room.openings()[written:] == []

    await room.pass_time(minutes=20)
    corrected = room.opening()
    assert corrected > held
    assert len(room.openings()) == written + 1

    await room.pass_time(minutes=20)
    await room.reads(16.2)
    assert room.openings()[written + 1 :] == []


async def test_a_room_that_gets_too_warm_closes_the_valve(hass):
    """Within the tolerance it stays open, beyond it closes."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode="tpi_calibration")
    await room.select("sleep")
    held = room.opening()
    assert held > 0

    await room.night(18.6, 18.9)
    assert room.opening() == held

    await room.night(19.4)
    assert room.opening() == 0


async def test_a_new_sleep_temperature_applies_at_once(hass):
    """The user's word waits for no hour."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode="tpi_calibration")
    await room.select("sleep")
    held = room.opening()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bt_test_sleep", "value": 19.0},
        blocking=True,
    )
    await room.pass_time(minutes=6)

    assert room.opening() > held


async def test_an_open_window_closes_the_valve_and_a_closed_one_sets_it_anew(hass):
    """Airing outranks the quiet; heating afterwards starts with a new setting."""
    hass.states.async_set(WINDOW_ID, "off")
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode="mpc_v2_calibration", with_window=True
    )
    await room.select("sleep")
    assert room.opening() > 0

    await room.window(is_open=True)
    assert room.opening() == 0

    await room.window(is_open=False)
    await room.pass_time(minutes=6)
    assert room.opening() > 0
    written = len(room.openings())
    await room.night(*NIGHT)
    assert room.openings()[written:] == []


async def test_the_valve_is_controlled_again_after_sleep(hass):
    """Leaving Sleep takes the next answer at once."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode="tpi_calibration")
    await room.select("sleep")
    held = room.opening()

    await room.select("eco")

    assert room.opening() > held


async def test_the_maximum_opening_still_caps_the_resting_valve(hass):
    """A cap the user lowers in the night is their word as well."""
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode="mpc_v2_calibration", room_celsius=17.1
    )
    await room.select("sleep")
    assert room.opening() > 5

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bt_test_valve_max_opening", "value": 5},
        blocking=True,
    )
    await room.pass_time(minutes=6)

    assert room.opening() == 5
    assert mean_resting_percent(room.bt) == 5
