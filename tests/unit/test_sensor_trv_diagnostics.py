"""Per-TRV diagnostic sensors: each TRV's status and battery on the BT device.

A device with several TRVs has no via link to any of them, so its diagnostic
card names each TRV's status and battery level. A single TRV's status is the
room's ``trv_status`` already, so only its battery gets a sensor. A battery
sensor is unavailable while the thermostat knows no battery entity for its TRV.
"""

from unittest.mock import MagicMock

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import PERCENTAGE, EntityCategory
import pytest

from custom_components.better_thermostat.sensor import (
    BetterThermostatTrvBatterySensor,
    BetterThermostatTrvOperatingStatusSensor,
    trv_diagnostic_sensors,
)
from custom_components.better_thermostat.utils import trv_status as trv_status_module
from tests.factories import ThermostatStandIn, make_trv


@pytest.fixture(autouse=True)
def _every_trv_available(monkeypatch):
    monkeypatch.setattr(
        trv_status_module, "is_trv_available", lambda _bt, _entity_id: True
    )


def _thermostat(*entity_ids, devices_states=None):
    bt = ThermostatStandIn(
        real_trvs={entity_id: make_trv(entity_id) for entity_id in entity_ids},
        released_trvs=set(),
        devices_released=False,
        devices_states=devices_states or {},
    )
    bt.unique_id = "bt"
    bt.device_name = "Living room"
    bt.device_info = None
    bt.hass = MagicMock()
    return bt


class TestTheStatusSensor:
    def test_publishes_the_status_of_its_own_trv(self):
        bt = _thermostat("climate.a", "climate.b")
        bt.released_trvs = {"climate.b"}
        sensor = BetterThermostatTrvOperatingStatusSensor(bt, "climate.b")

        sensor._update_state()

        assert sensor.native_value == "released"

    def test_is_a_diagnostic_enum_named_after_the_trv(self):
        sensor = BetterThermostatTrvOperatingStatusSensor(
            _thermostat("climate.a", "climate.b"), "climate.a"
        )

        assert sensor.entity_category is EntityCategory.DIAGNOSTIC
        assert sensor.device_class is SensorDeviceClass.ENUM
        assert sensor.translation_key == "trv_operating_status"
        assert "trv_name" in sensor.translation_placeholders
        assert sensor.unique_id == "bt_climate.a_operating_status"


class TestTheBatterySensor:
    def test_publishes_the_level_the_thermostat_read(self):
        bt = _thermostat(
            "climate.a",
            devices_states={"climate.a": {"battery": "87", "battery_id": "sensor.a"}},
        )
        sensor = BetterThermostatTrvBatterySensor(bt, "climate.a", show_trv_name=False)

        sensor._update_state()

        assert sensor.native_value == 87.0

    def test_a_level_not_read_yet_is_unknown(self):
        sensor = BetterThermostatTrvBatterySensor(
            _thermostat(
                "climate.a",
                devices_states={
                    "climate.a": {"battery": None, "battery_id": "sensor.a"}
                },
            ),
            "climate.a",
            show_trv_name=False,
        )

        sensor._update_state()

        assert sensor.available
        assert sensor.native_value is None

    def test_a_trv_without_a_known_battery_entity_is_unavailable(self):
        sensor = BetterThermostatTrvBatterySensor(
            _thermostat("climate.a"), "climate.a", show_trv_name=False
        )

        sensor._update_state()

        assert not sensor.available
        assert sensor.native_value is None

    def test_a_level_that_is_no_number_is_unknown(self):
        bt = _thermostat(
            "climate.a",
            devices_states={"climate.a": {"battery": "low", "battery_id": "sensor.a"}},
        )
        sensor = BetterThermostatTrvBatterySensor(bt, "climate.a", show_trv_name=False)

        sensor._update_state()

        assert sensor.native_value is None

    def test_is_a_diagnostic_battery_percentage(self):
        sensor = BetterThermostatTrvBatterySensor(
            _thermostat("climate.a", "climate.b"), "climate.a", show_trv_name=True
        )

        assert sensor.entity_category is EntityCategory.DIAGNOSTIC
        assert sensor.device_class is SensorDeviceClass.BATTERY
        assert sensor.native_unit_of_measurement == PERCENTAGE
        assert sensor.translation_key == "trv_battery"
        assert sensor.unique_id == "bt_climate.a_battery"

    def test_a_single_trv_is_not_named(self):
        sensor = BetterThermostatTrvBatterySensor(
            _thermostat("climate.a"), "climate.a", show_trv_name=False
        )

        assert sensor.translation_key == "trv_battery_no_trv"


class TestTheSetOfSensors:
    def test_several_trvs_get_a_status_and_a_battery_each(self):
        bt = _thermostat("climate.a", "climate.b")

        sensors = trv_diagnostic_sensors(bt)

        assert sorted(sensor.unique_id for sensor in sensors) == [
            "bt_climate.a_battery",
            "bt_climate.a_operating_status",
            "bt_climate.b_battery",
            "bt_climate.b_operating_status",
        ]

    def test_a_single_trv_gets_only_its_battery(self):
        bt = _thermostat("climate.a")

        sensors = trv_diagnostic_sensors(bt)

        assert [sensor.unique_id for sensor in sensors] == ["bt_climate.a_battery"]
