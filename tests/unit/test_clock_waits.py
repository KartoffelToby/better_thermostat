"""Waits on Home Assistant's timer and on state reports, in utils/clock.py."""

import asyncio
from datetime import timedelta

from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.clock import (
    wait_for_change,
    wait_for_ha_timer,
)
from tests.factories import trv_record

ENTITY = "climate.trv"
OTHER = "number.trv_offset"


def _fire_after(hass, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))


async def _settle(hass) -> None:
    await hass.async_block_till_done()


async def test_the_timer_wait_ends_when_home_assistants_clock_passes_it(hass):
    """The wait follows Home Assistant's clock, not the wall clock."""
    waiting = hass.async_create_task(wait_for_ha_timer(hass, 30))
    await asyncio.sleep(0)
    _fire_after(hass, 10)
    await asyncio.sleep(0)
    assert not waiting.done()

    _fire_after(hass, 31)
    await _settle(hass)
    assert waiting.done()


async def test_a_report_ends_the_change_wait_at_once(hass):
    """A state report of a watched entity ends the wait with True."""
    hass.states.async_set(ENTITY, "heat")
    waiting = hass.async_create_task(wait_for_change(hass, (ENTITY, OTHER), 360))
    await asyncio.sleep(0)

    hass.states.async_set(OTHER, "1.5")
    await _settle(hass)

    assert waiting.result() is True


async def test_a_report_the_wait_does_not_accept_leaves_it_running(hass):
    """Only a report that ``accept`` takes ends the wait."""
    hass.states.async_set(ENTITY, "off")
    waiting = hass.async_create_task(
        wait_for_change(
            hass,
            (ENTITY,),
            360,
            accept=lambda state: state is not None and state.state == "heat",
        )
    )
    await asyncio.sleep(0)

    hass.states.async_set(ENTITY, "off", {"temperature": 20})
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiting.done()

    hass.states.async_set(ENTITY, "heat")
    await _settle(hass)
    assert waiting.result() is True


async def test_the_change_wait_returns_false_at_its_deadline(hass):
    """Without a report the wait ends with False once the timer has run."""
    waiting = hass.async_create_task(wait_for_change(hass, (ENTITY,), 4))
    await asyncio.sleep(0)

    _fire_after(hass, 5)
    await _settle(hass)

    assert waiting.result() is False


async def test_a_newer_command_ends_a_watchdogs_wait(hass):
    """A TRV announcing a newer command wakes the wait subscribed to it."""
    trv: Trv = trv_record(entity_id=ENTITY)
    waiting = hass.async_create_task(
        wait_for_change(hass, (ENTITY,), 360, subscribe=trv.subscribe_command_moved)
    )
    await asyncio.sleep(0)

    trv.remember_setpoint_written(21.0)
    await _settle(hass)

    assert waiting.result() is True
    assert trv.command_listeners == set()


async def test_a_cancelled_wait_leaves_no_listener_behind(hass):
    """Cancelling the waiting task removes its subscriptions."""
    trv: Trv = trv_record(entity_id=ENTITY)
    waiting = hass.async_create_task(
        wait_for_change(hass, (ENTITY,), 360, subscribe=trv.subscribe_command_moved)
    )
    await asyncio.sleep(0)
    assert len(trv.command_listeners) == 1

    waiting.cancel()
    await _settle(hass)

    assert trv.command_listeners == set()
