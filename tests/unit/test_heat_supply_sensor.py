"""Examples at the sensor entity: "Heat supply" shows the learned night setback.

The state names whether the radiators get heat, miss it in the learned
night setback, or miss it outside of one. The attributes name the hours of
the setback window as local ``HH:MM``, and are absent while none is learned.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorDeviceClass
import pytest

from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackWindow,
)
from custom_components.better_thermostat.sensor import BetterThermostatHeatSupplySensor
from tests.factories import make_state
from tests.unit.test_sensor import _make_bt_climate

BERLIN = ZoneInfo("Europe/Berlin")
ACTIVE = AnomalyState(
    no_heat_delivery=FaultSlot(phase=FaultPhase.ACTIVE, since=100.0, active_since=200.0)
)
WINDOW = SetbackWindow(
    start=time(22, 5),
    end=time(6, 32),
    last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
)
EPISODE_START = datetime(2026, 12, 3, 23, 0, tzinfo=BERLIN)


def _sensor(**state: object) -> BetterThermostatHeatSupplySensor:
    bt = _make_bt_climate()
    bt.kernel_state = make_state(anomaly_detection=True, **state)
    return BetterThermostatHeatSupplySensor(bt)


def test_the_window_is_shown_as_local_hours_and_minutes():
    sensor = _sensor(night_setback=NightSetbackState(window=WINDOW))

    assert sensor.extra_state_attributes == {
        "setback_start": "22:05",
        "setback_end": "06:32",
    }


def test_without_a_window_neither_attribute_is_there():
    assert _sensor().extra_state_attributes == {}


@pytest.mark.parametrize(
    ("anomaly", "region", "expected"),
    [
        (AnomalyState(), NightSetbackState(window=WINDOW), "normal"),
        (
            ACTIVE,
            NightSetbackState(
                window=WINDOW, active_episode_start=EPISODE_START, explained=True
            ),
            "night_setback",
        ),
        (
            ACTIVE,
            NightSetbackState(window=WINDOW, active_episode_start=EPISODE_START),
            "failure",
        ),
        (ACTIVE, NightSetbackState(), "failure"),
    ],
    ids=["no_episode", "explained", "not_explained", "nothing_learned"],
)
def test_the_state_names_the_heat_supply(
    anomaly: AnomalyState, region: NightSetbackState, expected: str
):
    sensor = _sensor(anomaly=anomaly, night_setback=region)

    assert sensor.native_value == expected
    assert expected in (sensor.options or [])


def test_the_sensor_is_an_enumeration_with_the_device_s_sensors():
    sensor = _sensor()

    assert sensor.device_class is SensorDeviceClass.ENUM
    assert sensor.entity_category is None
    assert sensor.entity_registry_enabled_default
    assert sensor.translation_key == "heat_supply"
    assert sensor.unique_id == "test_bt_123_heat_supply"


def test_the_sensor_is_unavailable_while_anomaly_detection_is_off():
    bt = _make_bt_climate()
    bt.kernel_state = make_state(anomaly_detection=False)

    assert not BetterThermostatHeatSupplySensor(bt).available
