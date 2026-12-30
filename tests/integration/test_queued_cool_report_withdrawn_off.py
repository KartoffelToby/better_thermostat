"""A COOL report read late still retires the heating OFF it superseded.

The entity awaits its availability checks before it reads a report, so the
registry can hold a later report by the time the handler starts. A device
carrying both roles that reported COOL while the cooling channel owned it
had taken that channel's command when it reported, whatever it reports
next.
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


@pytest.fixture
def _reports_wait_for_the_availability_check():
    """Make the availability check suspend, as it does when it has to wait."""
    check = climate.check_critical_entities

    async def suspending_check(thermostat):
        await asyncio.sleep(0)
        return await check(thermostat)

    with patch.object(climate, "check_critical_entities", suspending_check):
        yield


@pytest.mark.usefixtures("_reports_wait_for_the_availability_check")
async def test_a_press_of_off_behind_a_queued_cool_report_switches_the_room_off(hass):
    """The COOL report ends the protection of the mode the AC left, read late or not.

    The user switches the AC off before the handler of its COOL report
    starts, so that handler finds OFF in the registry. The withdrawn OFF
    could no longer land late once the AC reported COOL, so the OFF is the
    user's press.
    """
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await spelling._start(
            hass, spelling.HEAT_COOL_OFFERING_DUAL_ROLE
        )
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

        trv = bt.real_trvs[device.entity_id]
        trv.withdrawn_hvac_mode = WithdrawnHvacMode(
            mode=HVACMode.OFF, until=bt.clock.monotonic() + 360.0
        )
        with patch(spelling.RECONCILE_REQUEST), patch(spelling.EVENT_REQUEST):
            device._attr_current_temperature = 26.5
            device.async_set_context(Context())
            device.async_write_ha_state()
            device._attr_hvac_mode = HVACMode.OFF
            device.async_set_context(Context())
            device.async_write_ha_state()
            await spelling._settle(hass)

        assert bt.bt_hvac_mode == HVACMode.OFF
