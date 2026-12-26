"""What an entity without a call asks of the thermostat has no earlier call as its cause.

A switch or number of Better Thermostat acts through the thermostat and
hands the call it answers on to it. The thermostat keeps the context of its
own last call for a few seconds, so an entity that answers no call must not
leave that context standing as the cause of what it asks for.
"""

import time
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import Context, State
from homeassistant.helpers.entity import Entity
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.switch import BetterThermostatReleaseTrvSwitch
from custom_components.better_thermostat.utils.command_context import (
    call_context,
    pass_call_context,
)
from tests.factories import ThermostatStandIn, trv_record

_CLIMATE = "custom_components.better_thermostat.climate"
RELEASED = "climate.by_hand"
CONTROLLED = "climate.radiator"


def test_a_source_without_a_call_leaves_the_target_answering_none():
    """The target's own earlier call is not the cause of what the source asks."""
    thermostat = Entity()
    thermostat.async_set_context(Context(user_id="a-user"))

    pass_call_context(Entity(), thermostat)

    assert call_context(thermostat) is None


def _room_answering(earlier_call: Context) -> ThermostatStandIn:
    """Build a running room with one TRV released that just answered a call."""
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.unique_id = "bt_1"
    bt.startup_running = False
    bt.devices_released = False
    bt.released_trvs = {RELEASED}
    bt.real_trvs = {
        entity_id: trv_record(entity_id=entity_id)
        for entity_id in (RELEASED, CONTROLLED)
    }
    bt._initialize_arrived_trvs = AsyncMock()
    bt._external_temperature_keepalive = AsyncMock()
    bt.control_queue_task = MagicMock()
    bt.hass = MagicMock()
    bt.hass.states.get.return_value = State(RELEASED, "heat")
    bt._context = earlier_call
    bt._context_set = time.time()

    async def set_trv_released(entity_id: str, released: bool) -> None:
        await BetterThermostat.async_set_trv_released(bt, entity_id, released)

    bt.async_set_trv_released = set_trv_released
    return bt


@pytest.mark.asyncio
async def test_a_take_back_without_a_call_starts_a_cycle_without_a_cause():
    """A take-back nobody called for is not attributed to the room's last call."""
    earlier_call = Context(user_id="a-user")
    bt = _room_answering(earlier_call)
    switch = BetterThermostatReleaseTrvSwitch(bt, RELEASED)
    switch.async_write_ha_state = MagicMock()

    with (
        patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
        patch(f"{_CLIMATE}.publish_kernel_verdict"),
    ):
        await switch.async_turn_off()

    bt.control_queue_task.put_nowait.assert_called_once()
    assert bt.command_contexts.open().parent_id is None
