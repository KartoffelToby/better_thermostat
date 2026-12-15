"""A write watchdog starts no settle window after its deadline.

A match counts once no contradicting report arrives within the settle
window, and every contradicting report starts that window again. A device
that keeps leaving the command and returning would hold the watchdog, and
the gate it releases, for as long as it does so. The watchdog's deadline
bounds that: a match interrupted once the deadline has passed ends the
watch without a confirmation, and the gate is released.
"""

import asyncio
from datetime import datetime, timedelta

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.utils.controlling import (
    WRITE_CONFIRM_SETTLE_SECONDS,
    WRITE_CONFIRM_TIMEOUT_S,
    check_system_mode,
    check_target_temperature,
)
from tests.factories import ThermostatStandIn, trv_record

ENTITY = "climate.trv1"
HELD = {"temperature": 21.0}
# Returns the device makes after the deadline, each inside the window of
# the one before.
RETURNS_AFTER_THE_DEADLINE = 3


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


async def _settle(hass) -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def test_a_setpoint_match_interrupted_at_the_deadline_is_not_confirmed(
    hass, caplog
):
    """A setpoint match interrupted after the deadline ends the watch unconfirmed."""
    hass.states.async_set(ENTITY, HVACMode.HEAT, HELD)
    bt = _room(hass, target_temperature_received=False)
    trv = bt.real_trvs[ENTITY]
    trv.commanded_setpoint = 21.0
    trv.remember_setpoint_written(21.0)
    origin = dt_util.utcnow()
    watching = hass.async_create_task(
        check_target_temperature(bt, ENTITY, trv.last_setpoint_write_id, 21.0)
    )
    await asyncio.sleep(0)

    # The device goes unreadable and returns as the deadline passes.
    hass.states.async_set(ENTITY, STATE_UNAVAILABLE, HELD)
    hass.states.async_set(ENTITY, HVACMode.HEAT, HELD)
    await _time_reaches(hass, origin, WRITE_CONFIRM_TIMEOUT_S + 0.5)
    for _ in range(RETURNS_AFTER_THE_DEADLINE):
        hass.states.async_set(ENTITY, STATE_UNAVAILABLE, HELD)
        hass.states.async_set(ENTITY, HVACMode.HEAT, HELD)
        await _settle(hass)

    assert not watching.done()
    assert trv.target_temperature_received is False

    await _time_reaches(
        hass, origin, WRITE_CONFIRM_TIMEOUT_S + WRITE_CONFIRM_SETTLE_SECONDS + 1
    )

    assert watching.done()
    assert trv.target_temperature_received is True
    assert trv.confirmed_write_id < trv.last_setpoint_write_id
    assert "did not hold the target temperature" in caplog.text


async def test_a_mode_match_interrupted_at_the_deadline_is_not_confirmed(hass, caplog):
    """A mode match interrupted after the deadline ends the watch unconfirmed."""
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

    # The device leaves the mode and returns as the deadline passes.
    hass.states.async_set(ENTITY, HVACMode.OFF)
    hass.states.async_set(ENTITY, HVACMode.HEAT)
    await _time_reaches(hass, origin, WRITE_CONFIRM_TIMEOUT_S + 0.5)
    for _ in range(RETURNS_AFTER_THE_DEADLINE):
        hass.states.async_set(ENTITY, HVACMode.OFF)
        hass.states.async_set(ENTITY, HVACMode.HEAT)
        await _settle(hass)

    assert not watching.done()
    assert trv.system_mode_received is False

    await _time_reaches(
        hass, origin, WRITE_CONFIRM_TIMEOUT_S + WRITE_CONFIRM_SETTLE_SECONDS + 1
    )

    assert watching.done()
    assert trv.system_mode_received is True
    assert trv.last_hvac_mode_sent == HVACMode.HEAT
    assert "did not hold the system mode" in caplog.text


async def test_a_setpoint_match_met_just_before_the_deadline_still_settles(hass):
    """A window started before the deadline runs to its end and confirms."""
    hass.states.async_set(ENTITY, HVACMode.HEAT, {"temperature": 19.5})
    bt = _room(hass, target_temperature_received=False)
    trv = bt.real_trvs[ENTITY]
    trv.commanded_setpoint = 21.0
    trv.remember_setpoint_written(21.0)
    origin = dt_util.utcnow()
    watching = hass.async_create_task(
        check_target_temperature(bt, ENTITY, trv.last_setpoint_write_id, 21.0)
    )
    await asyncio.sleep(0)

    # The device takes the write a second before the deadline, which then
    # passes inside the window.
    await _time_reaches(hass, origin, WRITE_CONFIRM_TIMEOUT_S - 1)
    assert not watching.done()
    hass.states.async_set(ENTITY, HVACMode.HEAT, HELD)
    await _settle(hass)
    await _time_reaches(
        hass, origin, WRITE_CONFIRM_TIMEOUT_S + WRITE_CONFIRM_SETTLE_SECONDS + 1
    )

    assert watching.done()
    assert trv.target_temperature_received is True
    assert trv.confirmed_write_id == trv.last_setpoint_write_id
