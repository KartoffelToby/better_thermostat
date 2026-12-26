"""The startup availability loops wait on Home Assistant's timer.

``await_optional_sensors`` and ``await_critical_entities`` pause between
availability checks. Without an injected wait, each pause must run on
``wait_for_ha_timer``, so a test moves it with Home Assistant's clock and a
cancelled startup cancels the timer with it.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import State

from custom_components.better_thermostat.utils import watcher
from tests.factories import ThermostatStandIn, trv_record


def _thermostat_with_nothing_available() -> ThermostatStandIn:
    bt = ThermostatStandIn()
    bt.hass = MagicMock()
    bt.hass.states.get.side_effect = lambda entity_id: State(entity_id, "unavailable")
    bt.device_name = "Test Thermostat"
    bt.window_sensor_entity_id = "binary_sensor.window"
    bt.door_sensor_entity_id = None
    bt.humidity_sensor_entity_id = None
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.cooler_entity_id = None
    bt.real_trvs = {"climate.trv_1": trv_record(entity_id="climate.trv_1")}
    bt.is_removed = False
    return bt


async def test_the_optional_sensor_pauses_run_on_the_ha_timer():
    bt = _thermostat_with_nothing_available()
    timer = AsyncMock()

    with patch.object(watcher, "wait_for_ha_timer", timer, create=True):
        pending = await watcher.await_optional_sensors(bt, delays=(2, 4))

    assert pending == ["binary_sensor.window"]
    assert [call.args for call in timer.await_args_list] == [(bt.hass, 2), (bt.hass, 4)]


async def test_a_missing_flow_sensor_does_not_hold_the_startup_up():
    """The window and door listeners are registered after the wait."""
    bt = _thermostat_with_nothing_available()
    bt.window_sensor_entity_id = None
    bt.flow_sensor_entity_id = "sensor.flow"
    timer = AsyncMock()

    with patch.object(watcher, "wait_for_ha_timer", timer, create=True):
        pending = await watcher.await_optional_sensors(bt, delays=(2, 4))

    assert pending == []
    timer.assert_not_awaited()
    assert watcher.get_optional_sensors(bt) == ["sensor.flow"]


async def test_the_critical_entity_pauses_run_on_the_ha_timer():
    bt = _thermostat_with_nothing_available()
    timer = AsyncMock()

    with patch.object(watcher, "wait_for_ha_timer", timer, create=True):
        pending = await watcher.await_critical_entities(bt, delays=(3, 5))

    assert pending == ["climate.trv_1"]
    assert [call.args for call in timer.await_args_list] == [(bt.hass, 3), (bt.hass, 5)]
