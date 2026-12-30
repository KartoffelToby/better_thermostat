"""A device that goes unreadable restarts the setpoint watchdog's settle window.

The setpoint watchdog counts a match once no contradicting report arrives
within the settle window. An unavailable entity can keep the attributes it
had, the awaited setpoint among them, and says nothing about what the
device holds. Such a report must not pass as the device still holding the
write, or a device that comes back before the window ends is confirmed
without having been readable for a full window.
"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.controlling import (
    WRITE_CONFIRM_SETTLE_SECONDS,
    check_target_temperature,
)
from tests.factories import ThermostatStandIn, trv_record

_CTRL = "custom_components.better_thermostat.utils.controlling"
ENTITY = "climate.trv1"
HELD = {"temperature": 21.0}
# How far into the first window the device goes unreadable and returns.
AWAY_AT_S = WRITE_CONFIRM_SETTLE_SECONDS / 2


async def _time_reaches(hass, origin: datetime, seconds: float) -> None:
    """Move Home Assistant's timers to ``seconds`` after ``origin``."""
    async_fire_time_changed(hass, origin + timedelta(seconds=seconds))
    for _ in range(10):
        await asyncio.sleep(0)


async def _past_the_first_deadline_after_a_report_of(
    hass, freezer, state: str
) -> tuple[Trv, asyncio.Task[bool], datetime]:
    """Run the watchdog past its first deadline over a device that reported ``state``.

    The device reports ``state`` halfway through the window, with the
    setpoint it held, and is back at once.
    """
    hass.states.async_set(ENTITY, HVACMode.HEAT, HELD)
    bt = ThermostatStandIn()
    bt.device_name = "test_thermostat"
    bt.hass = hass
    trv = trv_record(entity_id=ENTITY, target_temperature_received=False)
    bt.real_trvs = {ENTITY: trv}
    trv.commanded_setpoint = 21.0
    trv.remember_setpoint_written(21.0)
    origin = dt_util.utcnow()
    watching = hass.async_create_task(
        check_target_temperature(bt, ENTITY, trv.last_setpoint_write_id, 21.0)
    )
    await asyncio.sleep(0)

    freezer.move_to(origin + timedelta(seconds=AWAY_AT_S))
    await _time_reaches(hass, origin, AWAY_AT_S)
    hass.states.async_set(ENTITY, state, HELD)
    hass.states.async_set(ENTITY, HVACMode.HEAT, HELD)
    await _time_reaches(hass, origin, WRITE_CONFIRM_SETTLE_SECONDS + 0.5)
    return trv, watching, origin


@pytest.mark.parametrize("state", [STATE_UNAVAILABLE, STATE_UNKNOWN])
async def test_an_unreadable_report_carrying_the_setpoint_restarts_the_window(
    hass, freezer, state
):
    """The write is confirmed a full window after the device was readable again."""
    trv, watching, origin = await _past_the_first_deadline_after_a_report_of(
        hass, freezer, state
    )

    assert not watching.done()
    assert trv.confirmed_write_id < trv.last_setpoint_write_id

    await _time_reaches(hass, origin, AWAY_AT_S + WRITE_CONFIRM_SETTLE_SECONDS + 0.5)

    assert watching.done()
    assert trv.confirmed_write_id == trv.last_setpoint_write_id


async def test_unknown_from_a_device_that_operates_in_it_keeps_the_window(
    hass, freezer
):
    """A model that reports ``unknown`` while it operates confirms at the first deadline."""
    with patch(f"{_CTRL}.trv_state_unknown_as_available", return_value=True):
        trv, watching, _ = await _past_the_first_deadline_after_a_report_of(
            hass, freezer, STATE_UNKNOWN
        )

    assert watching.done()
    assert trv.confirmed_write_id == trv.last_setpoint_write_id
