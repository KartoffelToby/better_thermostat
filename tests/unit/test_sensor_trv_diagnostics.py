"""Per-TRV diagnostic sensors: each TRV's action and battery on the BT device.

A room's TRVs report their current HVAC action and battery level on the device's
diagnostic card. With multiple TRVs the sensor names carry the TRV name; a
single-TRV room leaves the TRV name out. A battery sensor stays unavailable while
the thermostat knows no battery entity for its TRV.
"""

from unittest.mock import MagicMock

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import PERCENTAGE, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat import sensor as sensor_module
from custom_components.better_thermostat.sensor import (
    BetterThermostatTrvBatterySensor,
    BetterThermostatTrvOperatingStatusSensor,
    trv_diagnostic_sensors,
)
from tests.factories import ThermostatStandIn, make_entity_registry, make_trv

_UNAVAILABLE_TRVS: set[str] = set()


@pytest.fixture(autouse=True)
def _every_trv_available(monkeypatch):
    _UNAVAILABLE_TRVS.clear()
    monkeypatch.setattr(
        sensor_module,
        "is_trv_available",
        lambda _bt, entity_id: entity_id not in _UNAVAILABLE_TRVS,
    )


def _thermostat(*entity_ids, devices_states=None, states=None):
    bt = ThermostatStandIn(
        real_trvs={entity_id: make_trv(entity_id) for entity_id in entity_ids},
        released_trvs=set(),
        devices_released=False,
        devices_states=devices_states or {},
    )
    bt.unique_id = "bt"
    bt.device_name = "Living room"
    bt.device_info = None
    state_map = states or {}
    bt.hass = MagicMock()
    bt.hass.data = {er.DATA_REGISTRY: make_entity_registry()}
    bt.hass.states.get.side_effect = state_map.get
    return bt


class TestTheActionSensor:
    @pytest.mark.parametrize(
        ("trv_state", "expected"),
        [
            (State("climate.a", "heat", {"hvac_action": "heating"}), "heating"),
            (State("climate.a", "heat", {"hvac_action": "idle"}), "idle"),
            (State("climate.a", "cool", {"hvac_action": "cooling"}), "cooling"),
            (State("climate.a", "heat", {"action": "heating"}), "heating"),
            (State("climate.a", "off"), "off"),
            (State("climate.a", "heat", {"valve_position": 40}), "heating"),
            (State("climate.a", "heat", {"valve_position": 0}), "idle"),
            (State("climate.a", "heat", {"hvac_action": "invalid"}), None),
            (State("climate.a", "heat"), None),
            (State("climate.a", STATE_UNAVAILABLE), None),
        ],
    )
    def test_reads_live_state_action_and_fallbacks(self, trv_state, expected):
        bt = _thermostat("climate.a", states={"climate.a": trv_state})
        sensor = BetterThermostatTrvOperatingStatusSensor(
            bt, "climate.a", show_trv_name=False
        )

        sensor._update_state()

        assert sensor.native_value == expected

    def test_falls_back_to_cached_trv_fields_and_valve_entity(self):
        bt = _thermostat(
            "climate.a", states={"number.valve_a": State("number.valve_a", "35")}
        )
        trv = bt.real_trvs["climate.a"]
        sensor = BetterThermostatTrvOperatingStatusSensor(
            bt, "climate.a", show_trv_name=False
        )

        trv.hvac_action = HVACAction.HEATING
        sensor._update_state()
        assert sensor.native_value == "heating"

        trv.hvac_action = None
        trv.hvac_mode = HVACMode.OFF
        sensor._update_state()
        assert sensor.native_value == "off"

        trv.hvac_mode = HVACMode.HEAT
        trv.valve_position = 25.0
        sensor._update_state()
        assert sensor.native_value == "heating"

        trv.valve_position = 0.0
        sensor._update_state()
        assert sensor.native_value == "idle"

        trv.valve_position = None
        trv.valve_position_entity = "number.valve_a"
        sensor._update_state()
        assert sensor.native_value == "heating"

    def test_reads_idle_and_unavailable_valve_position_entity(self):
        bt = _thermostat(
            "climate.a",
            states={
                "number.valve_idle": State("number.valve_idle", "0"),
                "number.valve_off": State("number.valve_off", STATE_UNAVAILABLE),
                "number.valve_bad": State("number.valve_bad", "open"),
            },
        )
        trv = bt.real_trvs["climate.a"]
        sensor = BetterThermostatTrvOperatingStatusSensor(
            bt, "climate.a", show_trv_name=False
        )

        trv.valve_position_entity = "number.valve_idle"
        sensor._update_state()
        assert sensor.native_value == "idle"

        trv.valve_position_entity = "number.valve_off"
        sensor._update_state()
        assert sensor.native_value is None

        trv.valve_position_entity = "number.valve_bad"
        sensor._update_state()
        assert sensor.native_value is None

    def test_handles_missing_trv_record_and_missing_hass(self):
        bt = _thermostat("climate.a")
        bt.hass = None
        bt.real_trvs.pop("climate.a")
        sensor = BetterThermostatTrvOperatingStatusSensor(
            bt, "climate.a", show_trv_name=False
        )

        sensor._update_state()
        assert sensor.native_value is None

    def test_unavailability_follows_the_trv(self):
        bt = _thermostat("climate.a")
        sensor = BetterThermostatTrvOperatingStatusSensor(
            bt, "climate.a", show_trv_name=False
        )

        assert sensor.available
        _UNAVAILABLE_TRVS.add("climate.a")
        assert not sensor.available

    def test_is_a_diagnostic_enum_named_after_the_trv_in_multi_trv_room(self):
        sensor = BetterThermostatTrvOperatingStatusSensor(
            _thermostat("climate.a", "climate.b"), "climate.a", show_trv_name=True
        )

        assert sensor.entity_category is EntityCategory.DIAGNOSTIC
        assert sensor.device_class is SensorDeviceClass.ENUM
        assert sensor.translation_key == "trv_operating_status"
        assert "trv_name" in sensor.translation_placeholders
        assert sensor.unique_id == "bt_climate.a_operating_status"

    def test_a_single_trv_action_sensor_omits_the_trv_name(self):
        sensor = BetterThermostatTrvOperatingStatusSensor(
            _thermostat("climate.a"), "climate.a", show_trv_name=False
        )

        assert sensor.entity_category is EntityCategory.DIAGNOSTIC
        assert sensor.device_class is SensorDeviceClass.ENUM
        assert sensor.translation_key == "trv_operating_status_no_trv"
        assert sensor.translation_placeholders == {}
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
    def test_several_trvs_get_an_action_and_a_battery_each(self):
        bt = _thermostat("climate.a", "climate.b")

        sensors = trv_diagnostic_sensors(bt)

        assert sorted(sensor.unique_id for sensor in sensors) == [
            "bt_climate.a_battery",
            "bt_climate.a_operating_status",
            "bt_climate.b_battery",
            "bt_climate.b_operating_status",
        ]

    def test_a_single_trv_gets_an_action_and_a_battery(self):
        bt = _thermostat("climate.a")

        sensors = trv_diagnostic_sensors(bt)

        assert sorted(sensor.unique_id for sensor in sensors) == [
            "bt_climate.a_battery",
            "bt_climate.a_operating_status",
        ]
