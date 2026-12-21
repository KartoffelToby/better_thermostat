"""A setpoint a head repeats after the window closed is no turn at its knob.

Closing the window makes Better Thermostat write the heating setpoint back.
Some heads show that setpoint, then report the one they held before it once
more, and two heads in a room take the write seconds apart. Neither report is
the user's word on the room's target.
"""

from dataclasses import replace
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context
import pytest

from custom_components.better_thermostat.utils.controlling import (
    WRITE_CONFIRM_SETTLE_SECONDS,
)

from .conftest import (
    BT_ENTITY,
    WINDOW_ID,
    WRITE_BUDGET,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV, GroupScenario

ROOM_TARGET = 19.0
WINDOW_SETPOINT = 4.0
CONFIRM_SETTLE = (
    "custom_components.better_thermostat.utils.controlling.WRITE_CONFIRM_SETTLE_SECONDS"
)

EAST_AND_WEST = GroupScenario(
    name="two_heads_without_off",
    profiles=tuple(
        replace(
            GENERIC_HEAT_TRV,
            name=f"{side}_head",
            entity_id=f"climate.{side}_head",
            entity_name=f"{side} head",
            hvac_modes=(HVACMode.HEAT,),
            calibration_mode="no_calibration",
            min_temp=WINDOW_SETPOINT,
            target_temperature=ROOM_TARGET,
        )
        for side in ("east", "west")
    ),
)
"""Two heads parked at their minimum of 4 °C while the window is open."""


@pytest.fixture(autouse=True)
def _no_write_budget():
    """Let a write follow the previous one without waiting out the budget."""
    with patch(WRITE_BUDGET, 0.0):
        yield


def _report(
    head, setpoint: float | None = None, *, current_temperature: float | None = None
) -> None:
    """Publish the head's state under a context of its own, as a device does."""
    if current_temperature is not None:
        head._attr_native_current_temperature = current_temperature
    if setpoint is not None:
        head._attr_native_target_temperature = setpoint
    head.async_set_context(Context())
    head.async_write_ha_state()


async def _set_target(hass, temperature: float) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: BT_ENTITY, "temperature": temperature},
        blocking=True,
    )


async def _two_heads_with_the_window_open(hass):
    """Set the room up on its target and park both heads for the open window."""
    heads = await build_devices(hass, *EAST_AND_WEST.profiles)
    set_room_sensor(hass, 18.5)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(EAST_AND_WEST, with_window=True)
    for trv in entry.data["thermostat"]:
        trv["advanced"]["no_off_system_mode"] = True
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _set_target(hass, ROOM_TARGET)
    assert await writes_confirmed(hass, bt)
    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(
        hass,
        lambda: all(
            head.native_target_temperature == WINDOW_SETPOINT for head in heads
        ),
    )
    assert await writes_confirmed(hass, bt)
    return bt, heads


async def _keeps_its_target(hass, bt, heads) -> None:
    """Assert that the room stays on its target and brings ``heads`` back to it.

    A head that left the command before confirming it is written again by the
    periodic reconciliation, once the wait for its confirmation is over.
    """
    await hass.async_block_till_done()
    assert not await wait_for(
        hass,
        lambda: (
            bt.heat_target_temperature != ROOM_TARGET
            or bt.bt_hvac_mode != HVACMode.HEAT
        ),
        timeout_seconds=0.5,
    ), f"the room moved to {bt.bt_hvac_mode} at {bt.heat_target_temperature}"
    assert await writes_confirmed(hass, bt)
    await bt._reconcile_tick()
    assert await wait_for(
        hass,
        lambda: all(head.native_target_temperature == ROOM_TARGET for head in heads),
        timeout_seconds=5.0,
    ), f"the heads hold {[head.native_target_temperature for head in heads]}"


async def test_a_head_still_at_the_window_setpoint_keeps_the_room_target(hass):
    """One head confirms the restored target while the other still reports 4 °C."""
    bt, heads = await _two_heads_with_the_window_open(hass)
    east, west = heads
    take_setpoint = west.async_set_temperature

    async def _sleeps_through_the_write(**_kwargs) -> None:
        """Accept the call and keep the old setpoint, as a sleeping head does."""

    west.async_set_temperature = _sleeps_through_the_write
    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(hass, lambda: east.native_target_temperature == ROOM_TARGET)
    # Only a report that changes something reaches the room, so each carries a
    # new reading beside the setpoint the head holds.
    _report(west, current_temperature=18.6)
    _report(east, current_temperature=18.7)
    _report(west, current_temperature=18.8)
    await hass.async_block_till_done()
    west.async_set_temperature = take_setpoint
    await _keeps_its_target(hass, bt, heads)


@pytest.mark.parametrize("confirmed", [False, True], ids=["unconfirmed", "confirmed"])
@pytest.mark.parametrize(
    "repeating", [(0,), (1,), (0, 1)], ids=["east", "west", "both"]
)
async def test_a_head_repeating_the_window_setpoint_keeps_the_room_target(
    hass, confirmed, repeating
):
    """Heads that took the restored target report 4 °C once more.

    The settle window is stretched for the unconfirmed case, so the write is
    still waiting for its confirmation when the report arrives.
    """
    bt, heads = await _two_heads_with_the_window_open(hass)
    settle_seconds = WRITE_CONFIRM_SETTLE_SECONDS if confirmed else 1000.0
    with patch(CONFIRM_SETTLE, settle_seconds):
        hass.states.async_set(WINDOW_ID, "off")
        assert await wait_for(
            hass,
            lambda: all(
                head.native_target_temperature == ROOM_TARGET for head in heads
            ),
        )
        if confirmed:
            assert await writes_confirmed(hass, bt)
        for index in repeating:
            trv = bt.real_trvs[heads[index].entity_id]
            assert trv.target_temperature_received is confirmed
            _report(heads[index], WINDOW_SETPOINT)
        await _keeps_its_target(hass, bt, heads)


async def test_a_head_switched_off_for_the_window_repeating_its_setpoint(hass):
    """A head reports the setpoint from before the window after the restore.

    The head is switched off for the window and keeps its setpoint. The room
    has cooled by the time the window closes, so another setpoint is written;
    the head takes it and then reports the one it held before.
    """
    (head,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 23.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(head.profile, with_window=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _set_target(hass, 23.0)
    assert await writes_confirmed(hass, bt)
    held_before = head.native_target_temperature

    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(hass, lambda: head.hvac_mode == HVACMode.OFF)
    assert await writes_confirmed(hass, bt)
    set_room_sensor(hass, 18.0)
    await hass.async_block_till_done()

    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(
        hass,
        lambda: (
            head.hvac_mode == HVACMode.HEAT
            and head.native_target_temperature != held_before
        ),
    )
    assert await writes_confirmed(hass, bt)
    restored = head.native_target_temperature

    _report(head, held_before)
    await hass.async_block_till_done()
    assert not await wait_for(
        hass, lambda: bt.heat_target_temperature != 23.0, timeout_seconds=0.5
    ), f"the room took {bt.heat_target_temperature} from the head"
    assert await wait_for(
        hass, lambda: head.native_target_temperature == restored, timeout_seconds=5.0
    ), f"the head stays at {head.native_target_temperature}, not {restored}"
