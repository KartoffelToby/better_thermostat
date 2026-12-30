"""The shown action stays with the resting valve, and maintenance waits."""

from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.better_thermostat.core.fsm.maintenance import MaintenanceIdle
from custom_components.better_thermostat.utils.quiet_valve import resting_commands

from .conftest import BT_ENTITY
from .device_profiles import (
    GENERIC_HEAT_TRV,
    GROUP_OF_THREE,
    MQTT_OFFSET_TRV,
    VALVE_TRV,
    GroupScenario,
)
from .sleep_room import sleep_room

EXERCISED_TRV = replace(
    VALVE_TRV, calibration_mode="mpc_v2_calibration", valve_maintenance=True
)

CLOSED_BESIDE_UNCALIBRATED = GroupScenario(
    name="closed_beside_uncalibrated",
    profiles=(
        replace(VALVE_TRV, calibration_mode="mpc_v2_calibration"),
        replace(
            VALVE_TRV,
            entity_id="climate.left_to_itself",
            calibration="target_temp_based",
            calibration_mode="no_calibration",
        ),
    ),
)


def _action(hass) -> str:
    return hass.states.get(BT_ENTITY).attributes["hvac_action"]


async def test_a_closed_valve_does_not_read_heating_all_night(hass):
    """The room cools below its target, and no radiator is asked for heat."""
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode="tpi_calibration", room_celsius=21.0
    )
    await room.select("sleep")
    assert room.opening() == 0
    assert _action(hass) == "idle"

    await room.night(18.4, 17.5, 17.2)
    assert _action(hass) == "idle"

    await room.night(16.8)
    assert _action(hass) == "heating"
    assert room.opening() > 0


async def test_an_open_valve_reads_heating_until_it_closes(hass):
    """The room passes its target while the radiator goes on heating it."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode="tpi_calibration")
    await room.select("sleep")
    assert _action(hass) == "heating"

    await room.night(18.1, 18.6)
    assert _action(hass) == "heating"

    await room.night(19.2)
    assert _action(hass) == "idle"
    assert room.opening() == 0


async def test_a_valve_open_at_its_target_reads_heating(hass):
    """It lets heat in all night, so a boiler that follows the action must run."""
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode="mpc_v2_calibration", room_celsius=18.0
    )
    await room.select("sleep")

    assert room.opening() > 0
    assert _action(hass) == "heating"
    await room.night(17.8, 18.2)
    assert _action(hass) == "heating"


async def test_a_too_warm_room_calls_for_no_heat_until_it_is_too_cold(hass):
    """MPC v2 plans a narrow opening for later in the night; the valve shuts."""
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode="mpc_v2_calibration", room_celsius=19.3
    )
    await room.select("sleep")
    assert room.opening() == 0

    await room.night(18.8, 17.9, 17.2)
    assert room.opening() == 0
    assert _action(hass) == "idle"

    await room.night(16.8)
    assert room.opening() > 0
    assert _action(hass) == "heating"


async def test_a_room_left_to_its_trv_follows_the_room(hass):
    """Without a valve at rest nothing keeps the action, and nothing is shown."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode="no_calibration", room_celsius=18.5
    )
    await room.select("sleep")
    assert _action(hass) == "idle"

    await room.night(17.4)
    assert _action(hass) == "heating"
    await room.night(18.2)
    assert _action(hass) == "idle"
    assert hass.states.get("binary_sensor.bt_test_valve_at_rest").state == "off"


async def test_a_closed_valve_does_not_hide_what_another_trv_heats(hass):
    """A boiler that follows the action has to run for the TRV left to itself."""
    room = await sleep_room(
        hass, CLOSED_BESIDE_UNCALIBRATED, room_celsius=21.0, presets=("eco", "sleep")
    )
    await room.select("sleep")
    learned = room.bt.heating_power
    assert _action(hass) == "idle"

    await room.night(18.4, 17.5)

    assert room.opening() == 0
    assert _action(hass) == "heating"
    await room.night(17.7, 17.9, 18.3, 17.9)
    assert _action(hass) == "idle"
    assert room.bt.heating_power == learned


async def test_a_night_teaches_no_heating_power(hass):
    """An opening that holds the room says nothing about how fast it warms up."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode="mpc_v2_calibration")
    await room.select("sleep")
    learned = room.bt.heating_power

    await room.night(17.7, 17.9, 18.1, 18.4)
    await room.select("eco")
    await room.night(19.0, 19.3)

    assert room.bt.heating_power == learned


@pytest.mark.parametrize(
    ("preset", "tolerance", "runs"),
    [("sleep", None, False), ("sleep", 0, True), ("eco", None, True)],
)
async def test_maintenance_waits_for_a_quiet_sleep(hass, preset, tolerance, runs):
    """A run that falls due in the night is the loudest thing a valve does."""
    room = await sleep_room(hass, EXERCISED_TRV, tolerance=tolerance)
    await room.select(preset)
    bt = room.bt
    bt.kernel_state = replace(
        bt.kernel_state, maintenance=MaintenanceIdle(next_due=bt.clock.now())
    )

    with patch.object(bt, "_run_valve_maintenance", AsyncMock()) as run:
        await bt._maintenance_tick()
        await hass.async_block_till_done()

    assert bool(run.await_count) is runs


async def test_maintenance_waits_with_the_heating_off(hass):
    """Somebody sleeps in the room whether or not it is heated."""
    room = await sleep_room(hass, EXERCISED_TRV)
    await room.select("sleep")
    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": BT_ENTITY}, blocking=True
    )
    bt = room.bt
    bt.kernel_state = replace(
        bt.kernel_state, maintenance=MaintenanceIdle(next_due=bt.clock.now())
    )

    with patch.object(bt, "_run_valve_maintenance", AsyncMock()) as run:
        await bt._maintenance_tick()

    assert run.await_count == 0


@pytest.mark.parametrize("profile", [GENERIC_HEAT_TRV, MQTT_OFFSET_TRV])
async def test_a_cold_room_calls_for_heat_through_a_trv_that_reads_colder(
    hass, profile
):
    """Its regulator has opened by itself, so there is nothing to write."""
    room = await sleep_room(
        hass, profile, calibration_mode="default", room_celsius=20.0
    )
    await room.reads(20.0, trv=20.0)
    await room.select("sleep")
    assert _action(hass) == "idle"

    await room.reads(15.0, trv=13.0)
    await room.pass_time(minutes=70)

    assert _action(hass) == "heating"


async def test_a_released_trv_has_no_say_in_the_action(hass):
    """Its valve is the user's, whatever it was told before."""
    room = await sleep_room(
        hass, GROUP_OF_THREE, room_celsius=17.4, presets=("eco", "sleep")
    )
    await room.reads(17.4, trv=18.0)
    await room.select("sleep")
    assert len(resting_commands(room.bt)) == 3

    room.bt.released_trvs = {room.device.entity_id}

    assert len(resting_commands(room.bt)) == 2


async def test_the_valve_returns_to_its_setting_after_an_exercise(hass):
    """The exercise the user asks for in the night costs no new setting."""
    room = await sleep_room(hass, EXERCISED_TRV)
    await room.select("sleep")
    held = room.opening()
    set_at = room.bt.kernel_state.quiet_valve

    await room.bt._run_valve_maintenance([room.device.entity_id])
    await room.pass_time(minutes=6)

    assert max(room.openings()) == 100
    assert room.opening() == held
    assert room.bt.kernel_state.quiet_valve == set_at


def _controller_memory(bt) -> list[object]:
    """Return what the controllers that rest with the valve remember."""
    state = bt.state_mgr.state
    return [
        *(loop.pid_integral for loop in state.pid.values()),
        *((s.last_learn_time, s.last_update_ts) for s in state.mpc.values()),
        *(s.last_update_ts for s in state.tpi.values()),
    ]


@pytest.mark.parametrize(
    "mode", ["pid_calibration", "mpc_calibration", "tpi_calibration"]
)
async def test_a_controller_rests_with_its_valve(hass, mode):
    """An integral formed over the night would answer a room it did not steer."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=mode)
    await room.select("sleep")
    before = _controller_memory(room.bt)
    assert before

    await room.night(17.2, 17.4, 17.1)

    assert _controller_memory(room.bt) == before
