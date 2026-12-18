"""A report contradicting a write restarts the watchdog's settle window.

The mode and setpoint watchdogs count a match once no contradicting report
arrives within the settle window. A device that flips away and back before
the watchdog resumes has not held the command for that window, so the
window starts again from the return.
"""

import asyncio
from datetime import timedelta

from homeassistant.components.climate.const import HVACMode
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.utils.controlling import (
    WRITE_CONFIRM_SETTLE_SECONDS,
    check_system_mode,
    check_target_temperature,
)
from tests.factories import ThermostatStandIn, trv_record

ENTITY = "climate.trv1"


def _room(hass, **trv_fields) -> ThermostatStandIn:
    bt = ThermostatStandIn()
    bt.device_name = "test_thermostat"
    bt.hass = hass
    bt.real_trvs = {ENTITY: trv_record(entity_id=ENTITY, **trv_fields)}
    return bt


async def _yield_to_the_loop() -> None:
    """Let the reports reach the watchdog without waiting on its tracked task."""
    for _ in range(10):
        await asyncio.sleep(0)


async def _settle_window_passes(hass, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_a_mode_flipping_away_and_back_settles_again(hass):
    """The mode is confirmed one full window after the device came back."""
    hass.states.async_set(ENTITY, HVACMode.HEAT)
    bt = _room(
        hass,
        last_hvac_mode=HVACMode.HEAT,
        last_hvac_mode_sent=HVACMode.HEAT,
        system_mode_received=False,
    )
    trv = bt.real_trvs[ENTITY]
    watching = hass.async_create_task(check_system_mode(bt, ENTITY))
    await asyncio.sleep(0)

    hass.states.async_set(ENTITY, HVACMode.OFF)
    hass.states.async_set(ENTITY, HVACMode.HEAT)
    await _yield_to_the_loop()

    assert not watching.done()
    assert trv.last_hvac_mode_sent == HVACMode.HEAT

    await _settle_window_passes(hass, WRITE_CONFIRM_SETTLE_SECONDS + 1)

    assert watching.done()
    assert bt.real_trvs[ENTITY].last_hvac_mode_sent is None
    assert trv.system_mode_received is True


async def test_a_setpoint_flipping_away_and_back_settles_again(hass):
    """The setpoint is confirmed one full window after the device came back."""
    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 21.0})
    bt = _room(hass, target_temperature_received=False)
    trv = bt.real_trvs[ENTITY]
    trv.commanded_setpoint = 21.0
    trv.remember_setpoint_written(21.0)
    watching = hass.async_create_task(
        check_target_temperature(bt, ENTITY, trv.last_setpoint_write_id, 21.0)
    )
    await asyncio.sleep(0)

    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 19.5})
    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 21.0})
    await _yield_to_the_loop()

    assert not watching.done()
    assert trv.target_temperature_received is False

    await _settle_window_passes(hass, WRITE_CONFIRM_SETTLE_SECONDS + 1)

    assert watching.done()
    assert trv.target_temperature_received
