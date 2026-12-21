"""A head without an off mode carries the room's mode on its setpoint.

The user switches such a room off by turning the head to its minimum and on
again by turning it up. Better Thermostat parks the head at the same minimum
itself while the room calls for no heat, and that value coming back from the
head is Better Thermostat's own write, not the user switching the room off.
"""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_COMFORT,
    PRESET_NONE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID, UnitOfTemperature
from homeassistant.core import Context
import pytest

from custom_components.better_thermostat.core.target_change import (
    ChangeActor,
    ChangeCause,
)
from custom_components.better_thermostat.utils.controlling import (
    SUPERSEDED_SETPOINT_ECHO_SECONDS,
)

from .conftest import (
    BT_ENTITY,
    OUTDOOR_ID,
    WINDOW_ID,
    WRITE_BUDGET,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV

HEAD_WITHOUT_OFF = replace(
    GENERIC_HEAT_TRV, name="head_without_off", hvac_modes=(HVACMode.HEAT,)
)


@pytest.fixture(autouse=True)
def _no_write_budget():
    """Let a write follow the previous one without waiting out the budget."""
    with patch(WRITE_BUDGET, 0.0):
        yield


def _set_outdoor(hass, celsius: float) -> None:
    hass.states.async_set(
        OUTDOOR_ID, str(celsius), {"unit_of_measurement": UnitOfTemperature.CELSIUS}
    )


async def _room(
    hass, *, outdoor_celsius: float, room_celsius: float, with_window: bool = False
):
    """Set up a room heated by one head without an off mode, and settle it."""
    (device,) = await build_devices(hass, HEAD_WITHOUT_OFF)
    set_room_sensor(hass, room_celsius)
    _set_outdoor(hass, outdoor_celsius)
    if with_window:
        hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(
        HEAD_WITHOUT_OFF,
        with_outdoor_sensor=True,
        off_temperature=15,
        with_window=with_window,
    )
    entry.data["thermostat"][0]["advanced"]["no_off_system_mode"] = True
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    return bt, device


def _settled(bt) -> bool:
    """Whether Better Thermostat has every write to the head confirmed."""
    return not bt.ignore_states and all(
        trv.system_mode_received and trv.target_temperature_received
        for trv in bt.real_trvs.values()
    )


def _publish(device, **attributes) -> None:
    """Let the head publish its state, with ``attributes`` changed at the head."""
    for name, value in attributes.items():
        setattr(device, f"_attr_native_{name}", value)
    device.async_set_context(Context())
    device.async_write_ha_state()


async def test_a_head_parked_for_warm_weather_does_not_switch_the_room_off(hass):
    """The minimum written for warm weather is no off, and the room heats once it is cold."""
    bt, device = await _room(hass, outdoor_celsius=25.0, room_celsius=19.0)
    assert await wait_for(
        hass,
        lambda: bt.call_for_heat is False and device.native_target_temperature == 5.0,
        timeout_seconds=3.0,
    ), (
        f"warm weather should park the head at its minimum, it holds "
        f"{device.native_target_temperature} with call_for_heat={bt.call_for_heat}"
    )

    # The head reports on its own, carrying the minimum it was parked at.
    _publish(device, current_temperature=19.4)
    await hass.async_block_till_done()
    await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF, timeout_seconds=1.0)
    assert bt.bt_hvac_mode == HVACMode.HEAT, (
        "the head reporting the minimum Better Thermostat parked it at "
        f"switched the room to {bt.bt_hvac_mode}"
    )

    # Three days of frost bring the damped outdoor temperature down to it.
    system_utcnow = bt.clock.utcnow
    with patch.object(bt.clock, "utcnow", lambda: system_utcnow() + timedelta(days=3)):
        _set_outdoor(hass, 0.0)
        set_room_sensor(hass, 17.0)
        assert await wait_for(
            hass,
            lambda: (
                bt.call_for_heat is True
                and (device.native_target_temperature or 0.0) > 5.0
            ),
            timeout_seconds=3.0,
        ), (
            f"the cold room is not heated: room mode {bt.bt_hvac_mode}, "
            f"call_for_heat={bt.call_for_heat}, head at {device.native_target_temperature}"
        )


async def test_turning_the_head_to_its_minimum_and_back_switches_the_room(hass):
    """A turn at the head still switches the room off and on again."""
    bt, device = await _room(hass, outdoor_celsius=0.0, room_celsius=19.0)
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and (device.native_target_temperature or 0.0) > 5.0
            and all(
                trv.system_mode_received and trv.target_temperature_received
                for trv in bt.real_trvs.values()
            )
        ),
    )

    _publish(device, target_temperature=5.0)
    assert await wait_for(
        hass, lambda: bt.bt_hvac_mode == HVACMode.OFF, timeout_seconds=2.0
    ), f"turning the head to its minimum left the room in {bt.bt_hvac_mode}"
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and all(trv.target_temperature_received for trv in bt.real_trvs.values())
        ),
    )

    _publish(device, target_temperature=21.0)
    assert await wait_for(
        hass, lambda: bt.bt_hvac_mode == HVACMode.HEAT, timeout_seconds=2.0
    ), f"turning the head up left the room in {bt.bt_hvac_mode}"


async def _off_room_with_the_window_open(hass):
    """Switch the room off at the head, open the window, and settle it."""
    bt, device = await _room(
        hass, outdoor_celsius=0.0, room_celsius=19.0, with_window=True
    )
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )
    _publish(device, target_temperature=5.0)
    assert await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF)
    assert await wait_for(hass, lambda: _settled(bt))

    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(hass, lambda: bt.window_open is True)
    # The off room writes nothing for the open window; the turn comes once
    # the cycle the window requested has run.
    async with asyncio.timeout(10):
        await bt.window_queue_task.join()
        await bt.control_queue_task.join()
    assert _settled(bt)
    return bt, device


async def _heating_room_with_the_window_open(hass):
    """Open the window of a heating room, and let the head be parked."""
    bt, device = await _room(
        hass, outdoor_celsius=0.0, room_celsius=19.0, with_window=True
    )
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )
    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(
        hass, lambda: device.native_target_temperature == 5.0 and _settled(bt)
    )
    return bt, device


async def test_a_turn_up_with_the_window_open_heats_once_the_window_closes(hass):
    """The head turned up in an off room with the window open switches the room on.

    The turn is the user's target, but the open window still holds the head
    at its minimum: it is turned back at once, not left heating into the
    window until the next routine cycle. Once the window closes, the room
    heats to the turned target.
    """
    bt, device = await _off_room_with_the_window_open(hass)
    writes_before_turn = len(device.set_temperature_calls)

    _publish(device, target_temperature=21.0)
    assert await wait_for(
        hass,
        lambda: device.set_temperature_calls[writes_before_turn:] == [5.0],
        timeout_seconds=2.0,
    ), (
        "the head turned up with the window open was not turned back, "
        f"it holds {device.native_target_temperature} after the writes "
        f"{device.set_temperature_calls[writes_before_turn:]}"
    )
    assert device.native_target_temperature == 5.0
    assert bt.bt_hvac_mode == HVACMode.HEAT, (
        f"the turn with the window open left the room in {bt.bt_hvac_mode}"
    )
    assert bt.heat_target_temperature == 21.0

    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(
        hass,
        lambda: (
            bt.window_open is False and (device.native_target_temperature or 0.0) > 5.0
        ),
        timeout_seconds=3.0,
    ), (
        f"the closed window left the head at {device.native_target_temperature}, "
        f"room mode {bt.bt_hvac_mode}"
    )
    assert bt.bt_hvac_mode == HVACMode.HEAT
    assert bt.heat_target_temperature == 21.0


async def test_a_turn_to_the_minimum_with_the_window_open_switches_the_room_off(hass):
    """The head turned up and back to its minimum with the window open stays off.

    Both reports arrive before Better Thermostat turns the head back, so the
    minimum is the user's and not the minimum written for the window. The
    room is off once the window closes.
    """
    bt, device = await _heating_room_with_the_window_open(hass)

    _publish(device, target_temperature=21.0)
    _publish(device, target_temperature=5.0)
    assert await wait_for(
        hass, lambda: bt.bt_hvac_mode == HVACMode.OFF, timeout_seconds=2.0
    ), f"the turn to the minimum left the room in {bt.bt_hvac_mode}"

    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(hass, lambda: bt.window_open is False and _settled(bt))
    async with asyncio.timeout(10):
        await bt.window_queue_task.join()
        await bt.control_queue_task.join()
    assert bt.bt_hvac_mode == HVACMode.OFF, (
        f"the closed window put the room in {bt.bt_hvac_mode}"
    )
    assert device.native_target_temperature == 5.0


async def test_the_minimum_written_for_the_open_window_is_no_turn(hass):
    """The head reporting the minimum it was parked at keeps the room's target.

    Once the window closes, the room heats to the target it had before.
    """
    bt, device = await _heating_room_with_the_window_open(hass)
    target = bt.heat_target_temperature
    assert target is not None and target > 5.0

    _publish(device, current_temperature=18.4)
    await hass.async_block_till_done()
    assert bt.bt_hvac_mode == HVACMode.HEAT
    assert bt.heat_target_temperature == target

    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(
        hass,
        lambda: (
            bt.window_open is False and (device.native_target_temperature or 0.0) > 5.0
        ),
        timeout_seconds=3.0,
    ), f"the closed window left the head at {device.native_target_temperature}"
    assert bt.bt_hvac_mode == HVACMode.HEAT
    assert bt.heat_target_temperature == target


async def _room_whose_window_just_closed(hass, *, watchdog_gives_up: bool):
    """Open and close the window of a heating room, losing the restore write.

    The head stays at the minimum Better Thermostat wrote for the open
    window. With ``watchdog_gives_up`` the wait for the lost write runs out
    before the head reports again.
    """
    bt, device = await _room(
        hass, outdoor_celsius=0.0, room_celsius=19.0, with_window=True
    )
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )
    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(
        hass, lambda: device.native_target_temperature == 5.0 and _settled(bt)
    )
    writes_before_close = len(device.set_temperature_calls)

    device.drop_next_setpoint_write = True
    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(
        hass,
        lambda: (
            bt.window_open is False
            and len(device.set_temperature_calls) > writes_before_close
        ),
    )
    restore_write = device.set_temperature_calls[writes_before_close]
    assert isinstance(restore_write, float) and restore_write > 5.0
    assert device.native_target_temperature == 5.0
    if watchdog_gives_up:
        assert await wait_for(hass, lambda: _settled(bt), timeout_seconds=30.0)
    return bt, device


async def test_a_report_while_the_restore_write_is_lost_keeps_the_room_heating(hass):
    """The head still at the open window's minimum reports before the restore lands."""
    bt, device = await _room_whose_window_just_closed(hass, watchdog_gives_up=False)

    _publish(device, current_temperature=18.6)
    await hass.async_block_till_done()
    await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF, timeout_seconds=1.0)
    assert bt.bt_hvac_mode == HVACMode.HEAT, (
        "the head reporting the minimum written for the open window "
        f"switched the room to {bt.bt_hvac_mode}"
    )


async def test_a_report_after_the_restore_write_timed_out_keeps_the_room_heating(hass):
    """Once the wait for the lost restore gives up, the minimum is still no press.

    The head reports the minimum again, the room keeps heating, and Better
    Thermostat writes a heating setpoint to the head once more.
    """
    bt, device = await _room_whose_window_just_closed(hass, watchdog_gives_up=True)
    assert device.native_target_temperature == 5.0
    writes_before_report = len(device.set_temperature_calls)

    _publish(device, current_temperature=18.6)
    assert await wait_for(
        hass, lambda: (device.native_target_temperature or 0.0) > 5.0
    ), (
        f"the head was left at {device.native_target_temperature} after the writes "
        f"{device.set_temperature_calls[writes_before_report:]}, "
        f"room mode {bt.bt_hvac_mode}"
    )
    assert bt.bt_hvac_mode == HVACMode.HEAT, (
        "the head reporting the minimum written for the open window "
        f"switched the room to {bt.bt_hvac_mode}"
    )


async def test_a_turn_to_the_minimum_is_recorded_as_the_heads_mode_change(hass):
    """The room switched off at the head names the head as the cause."""
    bt, device = await _room(hass, outdoor_celsius=0.0, room_celsius=19.0)
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )

    _publish(device, target_temperature=5.0)
    assert await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF)

    change = bt.target_changes.latest_mode
    assert change is not None
    assert change.cause is ChangeCause.TRV
    assert change.actor is ChangeActor.DEVICE
    assert change.entity_id == device.entity_id
    assert (change.hvac_mode_before, change.hvac_mode_after) == ("heat", "off")


async def _select_preset(hass, preset_mode: str) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: BT_ENTITY, "preset_mode": preset_mode},
        blocking=True,
    )
    await hass.async_block_till_done()


async def _comfort_room_restored_after_the_window(hass):
    """Heat the room on the comfort preset, open and close the window, and settle it.

    The head is parked at its minimum while the window is open, and the
    write that restores the heating setpoint is confirmed once it closes.
    """
    bt, device = await _room(
        hass, outdoor_celsius=0.0, room_celsius=19.0, with_window=True
    )
    bt.preset_mgr.update_temperature(PRESET_COMFORT, 20.0)
    await _select_preset(hass, PRESET_COMFORT)
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )
    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(
        hass, lambda: device.native_target_temperature == 5.0 and _settled(bt)
    )
    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(
        hass,
        lambda: (
            bt.window_open is False
            and (device.native_target_temperature or 0.0) > 5.0
            and _settled(bt)
        ),
        timeout_seconds=3.0,
    )
    trv = next(iter(bt.real_trvs.values()))
    assert trv.confirmed_setpoint == device.native_target_temperature
    assert bt.heat_target_temperature == 20.0
    assert bt.preset_mode == PRESET_COMFORT
    return bt, device


async def test_the_minimum_reported_again_after_the_restore_is_confirmed_is_no_turn(
    hass,
):
    """A head reporting the minimum it held before the confirmed restore keeps the room.

    Some heads show a written setpoint at once, so the write counts as
    confirmed, and report the setpoint they held before it once more some
    seconds later. That report is the head repeating Better Thermostat's
    earlier write: the room keeps heating to its preset, and the head gets
    the restored setpoint back.
    """
    bt, device = await _comfort_room_restored_after_the_window(hass)
    restored = device.native_target_temperature

    _publish(device, target_temperature=5.0)
    await hass.async_block_till_done()
    await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF, timeout_seconds=1.0)

    assert bt.bt_hvac_mode == HVACMode.HEAT, (
        "the head repeating the minimum it held before the restore switched "
        f"the room to {bt.bt_hvac_mode}"
    )
    assert bt.heat_target_temperature == 20.0
    assert bt.preset_mode == PRESET_COMFORT
    assert await wait_for(
        hass, lambda: device.native_target_temperature == restored, timeout_seconds=5.0
    ), f"the head stays at {device.native_target_temperature}, not {restored}"


async def test_the_minimum_reported_once_the_echo_window_has_passed_is_a_turn(hass):
    """Long enough after the restore, a report of the minimum switches the room off."""
    bt, device = await _comfort_room_restored_after_the_window(hass)

    system_monotonic = bt.clock.monotonic
    with patch.object(
        bt.clock,
        "monotonic",
        lambda: system_monotonic() + SUPERSEDED_SETPOINT_ECHO_SECONDS + 1.0,
    ):
        _publish(device, target_temperature=5.0)
        assert await wait_for(
            hass, lambda: bt.bt_hvac_mode == HVACMode.OFF, timeout_seconds=2.0
        ), f"turning the head to its minimum left the room in {bt.bt_hvac_mode}"
    assert bt.preset_mode == PRESET_NONE


@pytest.mark.parametrize(
    ("switched_off_by", "mode_after_preset"),
    [
        pytest.param("head", HVACMode.HEAT, id="turn_to_the_minimum"),
        pytest.param("thermostat", HVACMode.OFF, id="off_through_the_thermostat"),
    ],
)
async def test_a_preset_after_the_room_was_switched_off(
    hass, switched_off_by, mode_after_preset
):
    """A preset heats a room the head switched off, not one the user switched off.

    Turned to its minimum, the head switches the room off and a preset above
    that minimum switches it on again: the setpoint is how such a head
    carries the room's mode. A room switched off through the thermostat
    itself stays off and only takes the preset's target.
    """
    bt, device = await _room(hass, outdoor_celsius=0.0, room_celsius=19.0)
    bt.preset_mgr.update_temperature(PRESET_COMFORT, 20.0)
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )

    if switched_off_by == "head":
        _publish(device, target_temperature=5.0)
    else:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "hvac_mode": HVACMode.OFF},
            blocking=True,
        )
    assert await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF)
    assert await wait_for(hass, lambda: _settled(bt))

    await _select_preset(hass, PRESET_COMFORT)

    assert bt.heat_target_temperature == 20.0
    assert bt.bt_hvac_mode == mode_after_preset, (
        f"the comfort preset left the room switched off by the {switched_off_by} "
        f"in {bt.bt_hvac_mode}"
    )
    if mode_after_preset == HVACMode.HEAT:
        assert await wait_for(
            hass,
            lambda: (device.native_target_temperature or 0.0) > 5.0,
            timeout_seconds=3.0,
        ), f"the head was left at {device.native_target_temperature}"


async def test_a_preset_after_a_restart_heats_a_room_the_head_switched_off(hass):
    """A room the head switched off comes back knowing so after a restart.

    The thermostat publishes the minimum that switched the room off and reads
    it back at startup, so a preset above that minimum heats the room again.
    """
    bt, device = await _room(hass, outdoor_celsius=0.0, room_celsius=19.0)
    bt.preset_mgr.update_temperature(PRESET_COMFORT, 20.0)
    assert await wait_for(
        hass, lambda: _settled(bt) and (device.native_target_temperature or 0.0) > 5.0
    )
    _publish(device, target_temperature=5.0)
    assert await wait_for(hass, lambda: bt.bt_hvac_mode == HVACMode.OFF)
    assert await wait_for(hass, lambda: _settled(bt))
    assert hass.states.get(BT_ENTITY).attributes.get("off_from_reported_minimum") == 5.0

    (entry,) = hass.config_entries.async_entries("better_thermostat")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    bt = await wait_for_startup(hass, entry)
    assert await wait_for(hass, lambda: _settled(bt))
    assert bt.bt_hvac_mode == HVACMode.OFF
    assert bt.off_from_reported_minimum == 5.0

    bt.preset_mgr.update_temperature(PRESET_COMFORT, 20.0)
    await _select_preset(hass, PRESET_COMFORT)

    assert bt.bt_hvac_mode == HVACMode.HEAT
    assert await wait_for(
        hass,
        lambda: (device.native_target_temperature or 0.0) > 5.0,
        timeout_seconds=3.0,
    ), f"the head was left at {device.native_target_temperature}"
