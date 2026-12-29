"""The valve opening for Sleep gets better from night to night."""

from dataclasses import replace
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.events.contact import set_window_detection
from custom_components.better_thermostat.sensor import (
    BetterThermostatSleepCorrectionSensor,
)
from custom_components.better_thermostat.utils.quiet_valve import (
    learned_sleep_correction,
)

from .conftest import BT_ENTITY, DOMAIN, WINDOW_ID, wait_for, wait_for_startup
from .device_profiles import GENERIC_HEAT_TRV, VALVE_GROUP, VALVE_TRV
from .sleep_room import SLEEP_TARGET, SleepRoom, sleep_room

COLD = SLEEP_TARGET - 0.6
MPC_V2 = "mpc_v2_calibration"


async def _a_cold_night(room: SleepRoom, *, radiator_warms: bool = True) -> None:
    """Let the room rest below its target, with a control cycle every five minutes."""
    await room.reads(COLD)
    await room.select("sleep")
    for cycle in range(38):
        if radiator_warms and cycle % 6 == 0:
            await room.reads(COLD, trv=20.0 + cycle / 6)
        await room.pass_time(minutes=5)


async def _reset(room: SleepRoom) -> None:
    await room.hass.services.async_call(
        DOMAIN, "reset_sleep_learnings", {"entity_id": BT_ENTITY}, blocking=True
    )


@pytest.mark.parametrize(
    "trv", [VALVE_TRV, GENERIC_HEAT_TRV], ids=["valve", "setpoint"]
)
async def test_a_cold_night_is_learned_and_still_known_by_day(hass, trv):
    """The Sleep temperature has a controller of its own; the day runs another."""
    room = await sleep_room(hass, trv, calibration_mode=MPC_V2, room_celsius=COLD)

    await _a_cold_night(room)
    learned = learned_sleep_correction(room.bt)
    await room.select("eco")

    assert learned is not None and learned < 0.0
    assert learned_sleep_correction(room.bt) == learned


async def test_the_next_night_opens_the_valve_further(hass):
    """The same evening is answered with more heat than a room without the lesson gets."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD)
    await _a_cold_night(room)
    await room.select("eco")
    await room.pass_time(minutes=300)
    await room.reads(COLD)

    await room.select("sleep")
    taught = room.opening()
    await room.select("eco")
    await room.pass_time(minutes=300)
    await room.reads(COLD)
    await _reset(room)
    await room.select("sleep")

    assert taught > room.opening()


async def test_a_night_without_heat_teaches_nothing(hass):
    """The radiator stays cold behind an open valve: a fault, not a habit of the room."""
    room = await sleep_room(
        hass, GENERIC_HEAT_TRV, calibration_mode=MPC_V2, room_celsius=COLD
    )

    await _a_cold_night(room, radiator_warms=False)

    assert room.bt.learning_held
    assert learned_sleep_correction(room.bt) == 0.0


async def test_airing_the_bedroom_before_bed_keeps_the_lesson(hass):
    """The window is open when Sleep is selected, evening after evening."""
    hass.states.async_set(WINDOW_ID, "off")
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD, with_window=True
    )
    await _a_cold_night(room)
    learned = learned_sleep_correction(room.bt)
    assert learned is not None and learned < 0.0
    await room.select("eco")
    await room.pass_time(minutes=300)

    await room.window(is_open=True)
    await room.select("sleep")
    await room.window(is_open=False)
    await room.pass_time(minutes=30)

    assert learned_sleep_correction(room.bt) == learned


async def test_a_window_the_heating_ignores_teaches_nothing(hass):
    """With window detection off the valve rests on while the cold comes in."""
    hass.states.async_set(WINDOW_ID, "off")
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD, with_window=True
    )
    await _a_cold_night(room)
    learned = learned_sleep_correction(room.bt)
    await set_window_detection(room.bt, False)

    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(hass, lambda: room.bt.airing_holds_learning)
    await room.reads(COLD - 0.3)
    for _ in range(8):
        await room.pass_time(minutes=5)

    assert room.bt.heating_blocked_by is None
    assert learned_sleep_correction(room.bt) == learned


async def test_the_lesson_comes_back_with_a_restart(hass):
    """It is stored with the rest of what the controller learned."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD)
    await _a_cold_night(room)
    learned = learned_sleep_correction(room.bt)
    await room.select("eco")

    assert await hass.config_entries.async_reload(room.entry.entry_id)
    bt = await wait_for_startup(hass, room.entry)

    assert bt is not room.bt
    assert learned_sleep_correction(bt) == learned


async def test_a_reset_forgets_the_nights_and_nothing_else(hass):
    """Also those of a controller that has not run since the restart."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD)
    await _a_cold_night(room)
    await room.select("eco")
    assert await hass.config_entries.async_reload(room.entry.entry_id)
    bt = await wait_for_startup(hass, room.entry)
    stored = {
        key: dict(data.snapshot) for key, data in bt.state_mgr.state.mpc_v2.items()
    }

    await _reset(room)

    assert learned_sleep_correction(bt) in (None, 0.0)
    for key, data in bt.state_mgr.state.mpc_v2.items():
        before = {
            k: v for k, v in stored[key].items() if k != "rest_correction_K_per_min"
        }
        assert dict(data.snapshot) == before


async def test_a_reset_before_the_state_is_loaded_is_refused(hass):
    """It would clear nothing, and the store would bring the lesson back."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MPC_V2)
    room.bt.state_loaded = False

    with pytest.raises(HomeAssistantError):
        await _reset(room)


async def test_a_room_with_two_trvs_learns_as_one(hass):
    """A group shares one controller, and so one lesson."""
    group = replace(
        VALVE_GROUP,
        profiles=tuple(
            replace(profile, calibration_mode=MPC_V2)
            for profile in VALVE_GROUP.profiles
        ),
    )
    room = await sleep_room(hass, group, room_celsius=COLD)

    await _a_cold_night(room)

    learned = learned_sleep_correction(room.bt)
    assert learned is not None and learned < 0.0


async def test_the_target_offset_moves_the_controller_that_is_shown(hass):
    """The night is regulated above the Sleep temperature."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD)
    room.bt.target_offset = 0.3

    await _a_cold_night(room)

    learned = learned_sleep_correction(room.bt)
    assert learned is not None and learned < 0.0


async def test_the_sensor_follows_the_night_and_the_reset(hass):
    """Neither changes a state of the thermostat the sensor could follow."""
    registry = er.async_get(hass)
    with patch.object(
        BetterThermostatSleepCorrectionSensor,
        "_attr_entity_registry_enabled_default",
        True,
    ):
        room = await sleep_room(
            hass, VALVE_TRV, calibration_mode=MPC_V2, room_celsius=COLD
        )
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{room.bt.unique_id}_mpc_v2_sleep_correction"
    )
    assert entity_id is not None

    await _a_cold_night(room)
    learned = learned_sleep_correction(room.bt)
    assert learned is not None and learned < 0.0
    assert float(hass.states.get(entity_id).state) == pytest.approx(learned, abs=1e-4)

    await _reset(room)

    assert float(hass.states.get(entity_id).state) == 0.0


async def test_without_the_sleep_preset_there_is_nothing_to_show(hass):
    """The temperature of a preset nobody can select is no answer."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MPC_V2, presets=("eco",))

    assert learned_sleep_correction(room.bt) is None
