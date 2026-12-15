"""The restarted settle window is measured from the device's return.

A device that leaves the command partway through the settle window and
comes straight back has held it for no full window. The watchdog stays
pending past the deadline of the window it had started, and confirms only
a full window after the return. A fixed sleep that ignored the
contradicting reports would confirm at the first deadline.
"""

import asyncio
from datetime import datetime, timedelta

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
# How far into the first window the device leaves the command and returns.
FLIP_AT_S = WRITE_CONFIRM_SETTLE_SECONDS / 2


def _room(hass, **trv_fields) -> ThermostatStandIn:
    bt = ThermostatStandIn()
    bt.device_name = "test_thermostat"
    bt.hass = hass
    bt.real_trvs = {ENTITY: trv_record(entity_id=ENTITY, **trv_fields)}
    return bt


async def _time_reaches(hass, origin: datetime, seconds: float) -> None:
    """Move Home Assistant's timers to ``seconds`` after ``origin``."""
    async_fire_time_changed(hass, origin + timedelta(seconds=seconds))
    for _ in range(10):
        await asyncio.sleep(0)


async def test_a_mode_that_left_mid_window_is_confirmed_a_full_window_after_its_return(
    hass, freezer
):
    """The mode watchdog outlasts the first deadline and ends on the restarted one."""
    hass.states.async_set(ENTITY, HVACMode.HEAT)
    bt = _room(
        hass,
        last_hvac_mode=HVACMode.HEAT,
        last_hvac_mode_sent=HVACMode.HEAT,
        system_mode_received=False,
    )
    trv = bt.real_trvs[ENTITY]
    origin = dt_util.utcnow()
    watching = hass.async_create_task(check_system_mode(bt, ENTITY))
    await asyncio.sleep(0)

    freezer.move_to(origin + timedelta(seconds=FLIP_AT_S))
    await _time_reaches(hass, origin, FLIP_AT_S)
    hass.states.async_set(ENTITY, HVACMode.OFF)
    hass.states.async_set(ENTITY, HVACMode.HEAT)
    await _time_reaches(hass, origin, WRITE_CONFIRM_SETTLE_SECONDS + 0.5)

    assert not watching.done()
    assert trv.system_mode_received is False

    await _time_reaches(hass, origin, FLIP_AT_S + WRITE_CONFIRM_SETTLE_SECONDS + 0.5)

    assert watching.done()
    assert trv.last_hvac_mode_sent is None
    assert trv.system_mode_received is True


async def test_a_setpoint_that_left_mid_window_is_confirmed_a_full_window_after_its_return(
    hass, freezer
):
    """The setpoint watchdog outlasts the first deadline and ends on the restarted one."""
    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 21.0})
    bt = _room(hass, target_temperature_received=False)
    trv = bt.real_trvs[ENTITY]
    trv.commanded_setpoint = 21.0
    trv.remember_setpoint_written(21.0)
    origin = dt_util.utcnow()
    watching = hass.async_create_task(
        check_target_temperature(bt, ENTITY, trv.last_setpoint_write_id, 21.0)
    )
    await asyncio.sleep(0)

    freezer.move_to(origin + timedelta(seconds=FLIP_AT_S))
    await _time_reaches(hass, origin, FLIP_AT_S)
    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 19.5})
    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 21.0})
    await _time_reaches(hass, origin, WRITE_CONFIRM_SETTLE_SECONDS + 0.5)

    assert not watching.done()
    assert trv.target_temperature_received is False

    await _time_reaches(hass, origin, FLIP_AT_S + WRITE_CONFIRM_SETTLE_SECONDS + 0.5)

    assert watching.done()
    assert trv.target_temperature_received is True
    assert trv.confirmed_write_id == trv.last_setpoint_write_id
