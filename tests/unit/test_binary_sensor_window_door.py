"""The window/door sensor: whether a window or door of the room is open.

It shows the thermostat's confirmed contact state, after the configured
delays, whether or not window detection is on. A room without a window or
door sensor has nothing to show, so it gets no such sensor.
"""

from unittest.mock import MagicMock, patch

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.helpers.device_registry import DeviceInfo
import pytest

from custom_components.better_thermostat import (
    BetterThermostatData,
    binary_sensor as binary_sensor_platform,
)
from custom_components.better_thermostat.binary_sensor import (
    BetterThermostatWindowDoorBinarySensor,
    async_setup_entry,
)
from tests.factories import ThermostatStandIn


def _climate(*, has_contact_sensor: bool = True, contact_sensed_open: bool = False):
    bt = ThermostatStandIn()
    bt.unique_id = "bt_1"
    bt.real_trvs = dict[str, object]()
    bt.device_info = DeviceInfo()
    bt._available = True
    bt.has_contact_sensor = has_contact_sensor
    bt.contact_sensed_open = contact_sensed_open
    return bt


async def _added_unique_ids(bt) -> list[str | None]:
    entry = MagicMock()
    entry.runtime_data = BetterThermostatData(climate=bt)
    add_entities = MagicMock()
    with (
        patch(f"{binary_sensor_platform.__name__}.er.async_get"),
        patch(f"{binary_sensor_platform.__name__}.remove_unclaimed_registry_entries"),
        patch(f"{binary_sensor_platform.__name__}.async_normalize_bt_entity_ids"),
    ):
        await async_setup_entry(MagicMock(), entry, add_entities)
    (sensors,) = add_entities.call_args.args[:1]
    return [sensor.unique_id for sensor in sensors]


@pytest.mark.parametrize("contact_sensed_open", [True, False])
def test_the_sensor_shows_the_confirmed_contact_state(contact_sensed_open):
    sensor = BetterThermostatWindowDoorBinarySensor(
        _climate(contact_sensed_open=contact_sensed_open)
    )

    assert sensor.is_on is contact_sensed_open


def test_the_sensor_is_an_opening_on_the_sensors_card():
    sensor = BetterThermostatWindowDoorBinarySensor(_climate())

    assert sensor.device_class is BinarySensorDeviceClass.OPENING
    assert sensor.entity_category is None
    assert sensor.translation_key == "window_door"
    assert sensor.unique_id == "bt_1_window_door"


def test_an_unavailable_thermostat_leaves_the_sensor_unavailable():
    bt = _climate()
    bt._available = False

    assert not BetterThermostatWindowDoorBinarySensor(bt).available


@pytest.mark.asyncio
async def test_a_room_with_a_contact_sensor_gets_the_sensor():
    assert "bt_1_window_door" in await _added_unique_ids(_climate())


@pytest.mark.asyncio
async def test_a_room_without_a_contact_sensor_gets_none():
    unique_ids = await _added_unique_ids(_climate(has_contact_sensor=False))

    assert "bt_1_window_door" not in unique_ids
