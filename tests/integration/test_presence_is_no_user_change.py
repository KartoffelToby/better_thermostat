"""An absence is paced and judged like any change of the thermostat's own.

A user who changes the target expects the TRV to follow soon, so that write
skips the long interval of a HomematicIP TRV and a back-off. Nobody waits for
an absence, and it spends neither exemption. A turn at a TRV that a control
cycle holds back outranks it, and a TRV that reports late makes no turn.
"""

import contextlib
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.utils.absence import step_presence
from custom_components.better_thermostat.utils.controlling import (
    HOMEMATICIP_MIN_WRITE_INTERVAL_S,
    SUPERSEDED_SETPOINT_ECHO_SECONDS,
)

from .conftest import (
    WRITE_BUDGET,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GROUP_OF_THREE
from .presence_room import (
    ANNA,
    AWAY_TARGET,
    COMFORT_TARGET,
    Room,
    automation_call,
    presence_entry,
    presence_room,
)
from .write_hold import holding_next_write, poll_until


@contextlib.asynccontextmanager
async def _writes_unspaced():
    """Lift the spacing between two writes, which a standing clock never ends."""
    with patch(WRITE_BUDGET, 0.0):
        yield


async def test_only_the_users_selection_counts_as_the_users(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    selected_at = room.clock.monotonic()
    assert room.bt.last_user_change_monotonic == selected_at

    await room.leave()
    await room.select("eco", automation_call())
    await room.come_home()

    assert room.shown[0] == "eco"
    assert room.bt.last_user_change_monotonic == selected_at


async def test_a_homematicip_trv_waits_out_its_interval(hass):
    """The TRV gets the Away target once its interval of ten minutes is over."""
    room = await presence_room(
        hass, advanced={"homematicip": True}, person_delay_seconds=60
    )
    await room.let_pass(minutes=20)
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)

    await room.leave(minutes=2)
    assert (room.shown, room.setpoint) == (("away", AWAY_TARGET), COMFORT_TARGET)

    await room.let_pass(minutes=HOMEMATICIP_MIN_WRITE_INTERVAL_S / 60)
    assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)


@pytest.mark.parametrize("change", ["leave", "return"])
@pytest.mark.parametrize(
    ("late_by_seconds", "is_a_turn"),
    [(2, False), (SUPERSEDED_SETPOINT_ECHO_SECONDS - 2, False)]
    + [(SUPERSEDED_SETPOINT_ECHO_SECONDS + 2, True)],
)
async def test_a_late_report_is_no_turn(hass, change, late_by_seconds, is_a_turn):
    """The TRV repeats the setpoint it held before the change."""
    room = await presence_room(hass)
    await room.select("comfort")
    assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
    await room.leave()
    assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)
    before, now = COMFORT_TARGET, ("away", AWAY_TARGET)
    if change == "return":
        await room.let_pass(minutes=30)
        await room.come_home()
        assert await wait_for(hass, lambda: room.setpoint == COMFORT_TARGET)
        before, now = AWAY_TARGET, ("comfort", COMFORT_TARGET)

    room.clock.advance(late_by_seconds)
    await room.turn(before)

    assert room.shown == (("none", before) if is_a_turn else now)


@pytest.mark.parametrize("turned_back", [False, True])
@pytest.mark.parametrize("leaves", [True, False])
async def test_a_turn_held_back_by_a_cycle_outranks_the_change(
    hass, leaves, turned_back
):
    """A cycle holds the reports of the TRVs back until it is over.

    A turn before the absence is the setting to return to, and one during it
    holds. A turn taken back is none, and the change goes on.
    """
    heads = await build_devices(hass, *GROUP_OF_THREE.profiles)
    set_room_sensor(hass, 18.0)
    hass.states.async_set(ANNA, "home")
    entry = presence_entry(GROUP_OF_THREE)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    room = Room(hass, bt, heads[0], entry)
    await room.select("comfort", automation_call())
    if leaves:
        await room.report(ANNA, "not_home")
        await room.let_pass(minutes=9)
    else:
        await room.leave()
    trv = bt.real_trvs[heads[0].entity_id]
    preset = room.shown[0]
    async with (
        _writes_unspaced(),
        holding_next_write(heads[-1], "async_set_temperature") as hold,
    ):
        await hass.services.async_call(
            "number",
            "set_value",
            {
                "entity_id": room.entity("number", f"preset_{preset}"),
                "value": bt.heat_target_temperature + 1,
            },
            blocking=True,
        )
        await hold.wait_reached(hass)
        assert await poll_until(hass, lambda: trv.target_temperature_received)
        commanded = heads[0].native_target_temperature
        for setpoint in (23.5, commanded) if turned_back else (23.5,):
            heads[0]._attr_native_target_temperature = setpoint
            heads[0].async_write_ha_state()
        assert await poll_until(hass, lambda: trv.report_unread)
        if leaves:
            room.clock.advance(60)
            step_presence(bt)
        else:
            hass.states.async_set(ANNA, "home")
            assert await poll_until(
                hass, lambda: bt.absence.region.persons_gone_since is None
            )
        assert room.shown[0] == preset
        hold.release()
    await room.settle()

    if leaves:
        assert await wait_for(hass, lambda: room.shown[0] == "away")
        await room.come_home()
    expected = ("comfort", 22.0 if leaves else 21.0) if turned_back else ("none", 23.5)
    assert await wait_for(hass, lambda: room.shown == expected)
    assert room.phase == "present"
