"""A COOL report read late does not retire an OFF withdrawn after it arrived.

The entity awaits its availability checks before it reads a report. A
device carrying both roles can leave COOL in that time, and the cooling
channel can send COOL again and remember the OFF the device is leaving as
withdrawn. The waiting COOL report is older than that record: the device
had not taken the new command when it sent it, so the OFF it reports next
is still the withdrawn command landing late, not a press.
"""

import asyncio
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.core import Context
import pytest

from custom_components.better_thermostat import climate
from custom_components.better_thermostat.trv import WithdrawnHvacMode

from . import test_room_mode_spelling as spelling
from .conftest import BT_ENTITY, COOLER_RESEND, WRITE_BUDGET


@pytest.fixture(autouse=True)
def _no_write_budget():
    """Let a write follow the previous one without waiting out the budget."""
    with patch(WRITE_BUDGET, 0.0):
        yield


@pytest.fixture(autouse=True)
def _reports_wait_for_the_availability_check():
    """Make the availability check suspend, as it does when it has to wait."""
    check = climate.check_critical_entities

    async def suspending_check(thermostat):
        await asyncio.sleep(0)
        return await check(thermostat)

    with patch.object(climate, "check_critical_entities", suspending_check):
        yield


async def _cooling_room(hass):
    """Start a room whose AC carries both roles and holds COOL for the cooling channel."""
    _, bt, device = await spelling._start(hass, spelling.HEAT_COOL_OFFERING_DUAL_ROLE)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
        blocking=True,
    )
    await spelling._settle(hass)
    await spelling._room_at(hass, bt, 27.0)
    await spelling._room_at(hass, bt, 22.0)
    await spelling._room_at(hass, bt, 27.0)
    assert device.hvac_mode == HVACMode.COOL
    return bt, device


async def test_an_off_withdrawn_behind_a_waiting_cool_report_stays_withdrawn(hass):
    """The record written while the COOL report waited outlives that report.

    The device leaves COOL for OFF while its COOL report waits, and the
    cooling channel's next command withdraws that OFF. The OFF report is
    the withdrawn command, so the room keeps its mode.
    """
    with patch(COOLER_RESEND, 0.0):
        bt, device = await _cooling_room(hass)
        trv = bt.real_trvs[device.entity_id]
        trv.withdrawn_hvac_mode = None
        room_mode = bt.bt_hvac_mode

        with patch(spelling.RECONCILE_REQUEST), patch(spelling.EVENT_REQUEST):
            device._attr_current_temperature = 26.5
            device.async_set_context(Context())
            device.async_write_ha_state()
            device._attr_hvac_mode = HVACMode.OFF
            device.async_set_context(Context())
            device.async_write_ha_state()
            trv.withdrawn_hvac_mode = WithdrawnHvacMode(
                mode=HVACMode.OFF, until=bt.clock.monotonic() + 360.0
            )
            await spelling._settle(hass)

        assert bt.bt_hvac_mode == room_mode
        assert bt.bt_hvac_mode != HVACMode.OFF


async def test_a_cool_report_that_follows_the_record_still_retires_it(hass):
    """A COOL report arriving once the OFF is on record ends the record."""
    with patch(COOLER_RESEND, 0.0):
        bt, device = await _cooling_room(hass)
        trv = bt.real_trvs[device.entity_id]
        trv.withdrawn_hvac_mode = WithdrawnHvacMode(
            mode=HVACMode.OFF, until=bt.clock.monotonic() + 360.0
        )

        with patch(spelling.RECONCILE_REQUEST), patch(spelling.EVENT_REQUEST):
            device._attr_current_temperature = 26.5
            device.async_set_context(Context())
            device.async_write_ha_state()
            await spelling._settle(hass)

        assert trv.withdrawn_hvac_mode is None
