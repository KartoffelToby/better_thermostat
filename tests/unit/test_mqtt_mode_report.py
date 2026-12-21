"""A mode written to a Zigbee2MQTT head waits for the head to report it."""

import asyncio
from unittest.mock import AsyncMock, patch

from homeassistant.components.climate.const import HVACMode

from custom_components.better_thermostat.adapters import mqtt
from tests.factories import ThermostatStandIn, trv_record

ENTITY = "climate.z2m_trv"


def _host(hass) -> ThermostatStandIn:
    host = ThermostatStandIn()
    host.hass = hass
    host.real_trvs = {ENTITY: trv_record(entity_id=ENTITY)}
    return host


async def test_the_mode_write_ends_when_the_head_reports_the_mode(hass):
    """The next command goes out on the head's report, not after a fixed pause."""
    hass.states.async_set(ENTITY, HVACMode.OFF)
    with patch.object(mqtt, "generic_set_hvac_mode", AsyncMock()) as write:
        writing = hass.async_create_task(
            mqtt.set_hvac_mode(_host(hass), ENTITY, HVACMode.HEAT)
        )
        await asyncio.sleep(0)
        assert not writing.done()

        hass.states.async_set(ENTITY, HVACMode.HEAT)
        await hass.async_block_till_done()

    assert writing.done()
    write.assert_awaited_once()


async def test_a_head_already_in_the_mode_is_not_waited_for(hass):
    """A head that already reports the mode ends the write at once."""
    hass.states.async_set(ENTITY, HVACMode.HEAT)
    with (
        patch.object(mqtt, "generic_set_hvac_mode", AsyncMock()),
        patch.object(mqtt, "wait_for_change", AsyncMock()) as wait,
    ):
        await mqtt.set_hvac_mode(_host(hass), ENTITY, HVACMode.HEAT)

    wait.assert_not_awaited()


async def test_a_silent_head_is_waited_for_at_most_the_report_timeout(hass):
    """Without a report the write still ends after the timeout."""
    hass.states.async_set(ENTITY, HVACMode.OFF)
    with (
        patch.object(mqtt, "generic_set_hvac_mode", AsyncMock()),
        patch.object(mqtt, "wait_for_change", AsyncMock(return_value=False)) as wait,
    ):
        await mqtt.set_hvac_mode(_host(hass), ENTITY, HVACMode.HEAT)

    assert wait.await_args is not None
    assert wait.await_args.args[2] == mqtt.MODE_REPORT_TIMEOUT_SECONDS
