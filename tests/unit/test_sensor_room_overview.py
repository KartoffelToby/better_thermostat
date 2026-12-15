"""The sensors split into the room's findings and the diagnostics behind them.

The sustained heat loss is one sensor that holds the finding and the reason
its detector is silent, so it is a primary entity like the other findings.
The TRV status is primary too. The observer's momentary heat flow is one
diagnostic enumeration: extra heat, balanced or extra loss.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
import pytest

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from custom_components.better_thermostat.sensor import (
    BetterThermostatSustainedHeatLossDetectionSensor,
    BetterThermostatTrvStatusSensor,
    BetterThermostatUnexplainedHeatSensor,
    _setup_algorithm_sensors,
)
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.const import CalibrationMode
from tests.unit.test_sensor import (
    _make_bt_climate,
    _make_entity_registry,
    _make_entry,
    _trvs_in_modes,
)

STRINGS = (
    Path(__file__).parents[2]
    / "custom_components"
    / "better_thermostat"
    / "strings.json"
)


def _record(
    tracker: AnomalyEvidenceTracker, disturbance: float, *, now: float = 1000.0
) -> None:
    """Record one MPC v2 observer reading with the given disturbance."""
    tracker.record_mpc_v2_diagnostics(
        now_monotonic=now,
        room_temperature_hat=20.0,
        radiator_temperature_hat=25.0,
        disturbance_kelvin_per_min=disturbance,
        disturbance_at_bound=False,
        normalised_innovation=0.0,
        room_time_constant_minutes=80.0,
        k_rad_room_per_min=0.005,
        k_loss_per_min=0.001,
        learning_held=True,
        room_temperature=20.0,
        contact_open=False,
    )


def _observed():
    """Return a climate stand-in whose clock stands at the observer's reading."""
    bt = _make_bt_climate()
    bt.clock = MagicMock(monotonic=lambda: 1000.0)
    return bt


class TestUnexplainedHeatSensor:
    """One sensor names the heat flow the radiator does not explain."""

    @pytest.mark.parametrize(
        ("disturbance", "state"), [(0.006, "gain"), (0.0, "balanced"), (-0.006, "loss")]
    )
    def test_the_sensor_names_the_side_of_the_observer_reading(
        self, disturbance, state
    ):
        """Extra heat, a balanced room and extra loss are the three states."""
        bt = _observed()
        _record(bt.anomaly_evidence, disturbance)

        sensor = BetterThermostatUnexplainedHeatSensor(bt)

        assert sensor.available is True
        assert sensor.native_value == state

    def test_a_room_without_an_observer_reading_is_unknown(self):
        """Nothing measures the room, so the sensor is unavailable."""
        sensor = BetterThermostatUnexplainedHeatSensor(_observed())

        assert sensor.available is False

    def test_a_stale_reading_leaves_the_sensor_unavailable(self):
        """A reading that is too old no longer stands for the room."""
        bt = _observed()
        _record(bt.anomaly_evidence, 0.0)
        bt.clock = MagicMock(monotonic=lambda: 1000.0 + 3600.0)

        assert BetterThermostatUnexplainedHeatSensor(bt).available is False

    def test_the_sensor_is_a_diagnostic_enumeration(self):
        """It explains the controller's view and keeps no statistics."""
        sensor = BetterThermostatUnexplainedHeatSensor(_observed())

        assert sensor.device_class is SensorDeviceClass.ENUM
        assert sensor.options == ["gain", "balanced", "loss"]
        assert sensor.state_class is None
        assert sensor.entity_category is EntityCategory.DIAGNOSTIC
        assert sensor.unique_id == "test_bt_123_unexplained_heat"

    @pytest.mark.asyncio
    async def test_a_room_on_mpc_v2_gets_the_sensor(self):
        """Only the MPC v2 observer feeds the reading, so its rooms get the sensor."""
        entry = _make_entry()
        bt = _make_bt_climate(
            real_trvs=_trvs_in_modes(CalibrationMode.MPC_V2_CALIBRATION)
        )
        with patch(
            "custom_components.better_thermostat.sensor.async_get_entity_registry",
            return_value=_make_entity_registry(),
        ):
            sensors = await _setup_algorithm_sensors(MagicMock(), entry, bt)

        assert any(
            isinstance(sensor, BetterThermostatUnexplainedHeatSensor)
            for sensor in sensors
        )


def test_the_sustained_heat_loss_is_a_primary_entity():
    """The finding and the reason its detector is silent stand with the sensors."""
    bt = _make_bt_climate()
    bt.anomaly_evidence._parasitic_loss_watch = ParasiticLossWatch.MONITORING

    sensor = BetterThermostatSustainedHeatLossDetectionSensor(bt)

    assert sensor.entity_category is None


def test_the_trv_status_is_a_primary_entity():
    """Whether the TRVs take what is written is shown with the sensors."""
    assert BetterThermostatTrvStatusSensor(_make_bt_climate()).entity_category is None


def test_the_entity_names_tell_findings_from_learned_rates():
    """The learned rates name themselves as rates; the loss finding owns its name."""
    sensors = json.loads(STRINGS.read_text())["entity"]["sensor"]

    assert sensors["heating_power"]["name"] == "Learned heating rate"
    assert sensors["heat_loss"]["name"] == "Learned cooling rate"
    assert sensors["sustained_heat_loss_detection"]["name"] == "Sustained heat loss"
    assert sensors["unexplained_heat"]["state"] == {
        "gain": "Additional heat",
        "balanced": "Balanced",
        "loss": "Additional loss",
    }


def test_the_observer_readings_have_no_binary_sensor_left():
    """The two momentary readings and the sustained loss left the binary platform."""
    binary = json.loads(STRINGS.read_text())["entity"]["binary_sensor"]

    assert set(binary) == {
        "suspected_open_window",
        "no_heat_delivery",
        "valve_stuck_open",
    }
