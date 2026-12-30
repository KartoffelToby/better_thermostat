"""The first setting answers the night, not the evening before it."""

from dataclasses import replace
from unittest.mock import patch

import pytest

from custom_components.better_thermostat import calibration
from custom_components.better_thermostat.utils.quiet_valve import resting_commands

from .boost_room import select_preset
from .conftest import WINDOW_ID, wait_for
from .device_profiles import GENERIC_HEAT_TRV, MQTT_OFFSET_TRV, VALVE_TRV
from .sleep_room import sleep_room

PLANNING_MODES = ["mpc_v2_calibration", "mpc_calibration", "pid_calibration"]


@pytest.mark.parametrize("mode", PLANNING_MODES)
async def test_a_valve_wide_open_in_the_evening_closes_in_one_go(hass, mode):
    """The room is warm enough for the night already."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=mode, room_celsius=17.0)
    await room.pass_time(minutes=20)
    assert room.opening() > 80
    await room.reads(19.5)

    await room.select("sleep")

    assert room.opening() == 0


@pytest.mark.parametrize("mode", PLANNING_MODES)
async def test_a_cold_room_is_heated_right_after_an_airing(hass, mode):
    """The answer is not held at what the valve did before the window opened.

    MPC v2 answers with the opening that suits the next hours, so it opens
    less far than a controller that answers for the next minutes.
    """
    hass.states.async_set(WINDOW_ID, "off")
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode=mode, room_celsius=17.9, with_window=True
    )
    await room.select("sleep")
    before = room.opening()

    await room.window(is_open=True)
    for celsius in (16.5, 15.0, 14.0):
        await room.pass_time(minutes=2)
        await room.reads(celsius)
    await room.window(is_open=False)
    await room.pass_time(minutes=6)

    assert room.opening() >= before + 15


async def test_a_trv_steered_by_its_setpoint_rests_under_direct_valve_too(hass):
    """Aggressive sends setpoints, whatever the calibration type is called."""
    room = await sleep_room(
        hass, replace(VALVE_TRV, calibration_mode="fix_calibration"), room_celsius=17.4
    )
    await room.reads(17.4, trv=18.0)
    await room.select("sleep")
    written = len(room.device.set_temperature_calls)

    await room.night(17.2, 17.6, 17.3, trv=18.5)

    assert room.device.set_temperature_calls[written:] == []


@pytest.mark.parametrize(
    ("mode", "aired", "opening"),
    [("pid_calibration", 17.55, 25), ("mpc_calibration", 15.0, 60)],
)
async def test_an_airing_right_after_going_to_bed_is_answered_too(
    hass, mode, aired, opening
):
    """The controllers hold a new opening for five minutes; a setting does not wait."""
    hass.states.async_set(WINDOW_ID, "off")
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode=mode, room_celsius=17.8, with_window=True
    )
    await select_preset(hass, "sleep")
    assert await wait_for(hass, lambda: bool(resting_commands(room.bt)))
    await room.window(is_open=True)
    await room.pass_time(minutes=1)
    await room.reads(aired)
    await room.window(is_open=False)
    await room.pass_time(minutes=6)

    assert room.opening() >= opening


@pytest.mark.parametrize("preset", ["eco", "sleep"])
async def test_an_offset_within_the_tolerance_feeds_no_oscillation_watch(hass, preset):
    """Only openings that reach the TRV count when its calm is judged."""
    room = await sleep_room(
        hass,
        MQTT_OFFSET_TRV,
        calibration_mode="mpc_v2_calibration",
        room_celsius=18.9 if preset == "eco" else 17.9,
    )
    await room.select(preset)
    history = room.bt.real_trvs[room.device.entity_id].balance_percent_history
    seen = list(history)

    await room.pass_time(minutes=40)

    assert list(history) == seen


async def test_mpc_v2_plans_the_setting_and_observes_the_valve_afterwards(hass):
    """It is told the opening the valve rests on, not left to the one it planned."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode="mpc_v2_calibration", room_celsius=17.4
    )
    with patch.object(
        calibration, "compute_mpc_v2", wraps=calibration.compute_mpc_v2
    ) as compute:
        await room.select("sleep")
        await room.night(17.2, 17.5)
        inputs = [call.args[0] for call in compute.call_args_list]

    (command,) = resting_commands(room.bt)
    assert [inp.plans_to_rest for inp in inputs].count(True) == 1
    resting = inputs[[inp.plans_to_rest for inp in inputs].index(True) + 1 :]
    assert resting
    assert {inp.resting_valve_percent for inp in resting} == {command.valve_percent}
