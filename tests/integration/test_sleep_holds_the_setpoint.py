"""A TRV that runs its own regulator holds the command it got when Sleep began."""

import pytest

from .device_profiles import (
    DUAL_ROLE,
    GENERIC_HEAT_TRV,
    GROUP_OF_THREE,
    INTEGER_GRID_TRV,
    MQTT_OFFSET_TRV,
)
from .sleep_room import SLEEP_TARGET, sleep_room

SETPOINT_MODES = ["mpc_v2_calibration", "pid_calibration", "fix_calibration", "default"]
NIGHT = (17.2, 17.4, 17.1, 17.6)


@pytest.mark.parametrize("mode", SETPOINT_MODES)
async def test_an_open_valve_keeps_its_setpoint(hass, mode):
    """The TRV's own reading climbs with its radiator and moves nothing."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode=mode, room_celsius=17.4
    )
    await room.reads(17.4, trv=18.0)
    await room.select("sleep")
    held = room.setpoint()
    written = len(room.device.set_temperature_calls)

    await room.night(*NIGHT, trv=18.5)

    assert room.device.set_temperature_calls[written:] == []
    assert room.setpoint() == held


@pytest.mark.parametrize("mode", SETPOINT_MODES)
async def test_a_tolerance_of_zero_follows_the_reading_as_before(hass, mode):
    """The same night without the setting writes a setpoint every hour or so."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode=mode, room_celsius=17.4, tolerance=0
    )
    await room.reads(17.4, trv=18.0)
    await room.select("sleep")
    written = len(room.device.set_temperature_calls)

    await room.night(*NIGHT, trv=18.5)

    assert room.device.set_temperature_calls[written:] != []


@pytest.mark.parametrize("mode", SETPOINT_MODES)
async def test_a_closed_valve_stays_closed_while_the_room_cools(hass, mode):
    """The setpoint lies where the room is to be heated again, not above it."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode=mode, room_celsius=21.0
    )
    await room.reads(21.0, trv=22.0)
    await room.select("sleep")
    assert room.setpoint() <= SLEEP_TARGET - 1.0
    written = len(room.device.set_temperature_calls)

    await room.night(20.0, 19.2, 18.6, 18.1, 17.6, trv=17.5)

    assert room.device.set_temperature_calls[written:] == []


async def test_a_wider_tolerance_lowers_the_setpoint_of_a_closed_valve(hass):
    """The TRV does not wake up before Better Thermostat would set it again."""
    room = await sleep_room(
        hass,
        GENERIC_HEAT_TRV,
        calibration_mode="mpc_v2_calibration",
        room_celsius=21.0,
        tolerance=2.5,
    )
    await room.reads(21.0, trv=22.0)

    await room.select("sleep")

    assert room.setpoint() <= SLEEP_TARGET - 2.5


async def test_a_room_that_gets_too_cold_raises_the_setpoint(hass):
    """The correction opens a valve that was closed all evening."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode="mpc_v2_calibration", room_celsius=19.0
    )
    await room.reads(19.0, trv=19.0)
    await room.select("sleep")
    closed = room.setpoint()

    await room.night(16.8, trv=16.8)

    assert room.setpoint() > closed


async def test_a_setpoint_the_trv_lost_is_written_again(hass):
    """The TRV gets the resting command back, not a new answer."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode="mpc_v2_calibration", room_celsius=17.4
    )
    await room.reads(17.4, trv=18.0)
    room.device.drop_next_setpoint_write = True
    await room.select("sleep")
    asked = room.device.set_temperature_calls[-1]

    await room.night(17.2, 17.5, trv=18.5)

    assert room.setpoint() == asked


@pytest.mark.parametrize("mode", ["mpc_v2_calibration", "fix_calibration"])
async def test_an_offset_trv_keeps_its_offset(hass, mode):
    """Neither the offset nor the setpoint follows the TRV's reading."""
    room = await sleep_room(
        hass, MQTT_OFFSET_TRV, calibration_mode=mode, room_celsius=17.4
    )
    await room.reads(17.4, trv=18.0)
    await room.select("sleep")
    offsets, setpoints = len(room.offsets()), len(room.device.set_temperature_calls)

    await room.night(*NIGHT, trv=18.5)

    assert room.offsets()[offsets:] == []
    assert room.device.set_temperature_calls[setpoints:] == []


async def test_a_closed_offset_trv_waits_at_the_lower_setpoint(hass):
    """Its regulator opens at the target less the tolerance as well."""
    room = await sleep_room(
        hass, MQTT_OFFSET_TRV, calibration_mode="mpc_v2_calibration", room_celsius=21.0
    )

    await room.select("sleep")

    assert room.setpoint() == SLEEP_TARGET - 1.0


async def test_without_calibration_sleep_only_sends_the_target(hass):
    """No Calibration leaves the TRV to its own regulator, asleep or not."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode="no_calibration", room_celsius=21.0
    )

    await room.select("sleep")

    assert room.setpoint() == SLEEP_TARGET


async def test_every_trv_of_a_group_rests(hass):
    """A group is as quiet as a single TRV."""
    room = await sleep_room(hass, GROUP_OF_THREE, room_celsius=17.4)
    await room.reads(17.4, trv=18.0)
    await room.select("sleep")
    written = [len(device.set_temperature_calls) for device in room.devices]

    await room.night(*NIGHT, trv=18.5)

    assert [len(device.set_temperature_calls) for device in room.devices] == written


@pytest.mark.parametrize("tolerance", [0.2, 0.4, 1.0, 1.4])
async def test_a_coarse_step_rounds_a_closed_valve_down(hass, tolerance):
    """Rounded to the nearest degree, 17.8 °C would hold the full target."""
    room = await sleep_room(
        hass,
        INTEGER_GRID_TRV,
        calibration_mode="default",
        room_celsius=20.0,
        tolerance=tolerance,
    )
    await room.reads(20.0, trv=21.0)

    await room.select("sleep")

    assert room.setpoint() <= SLEEP_TARGET - tolerance


async def test_a_wider_tolerance_reaches_a_closed_valve_at_once(hass):
    """The TRV would otherwise open where the old tolerance ended."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode="default", room_celsius=20.0
    )
    await room.reads(20.0, trv=21.0)
    await room.select("sleep")
    assert room.setpoint() == SLEEP_TARGET - 1.0

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bt_test_sleep_valve_tolerance", "value": 3.0},
        blocking=True,
    )
    await room.pass_time(minutes=6)

    assert room.setpoint() == SLEEP_TARGET - 3.0


async def test_an_air_conditioner_that_also_heats_is_left_alone(hass):
    """It has no valve to keep still."""
    room = await sleep_room(hass, DUAL_ROLE, room_celsius=17.4)

    await room.select("sleep")

    assert room.bt.kernel_state.quiet_valve is not None
    assert room.bt.real_trvs[room.device.entity_id].resting_command is None
