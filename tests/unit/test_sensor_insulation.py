"""The observer's two readings are two sensors of the room.

Insulation says how well the room holds its heat: a grade from the room
time constant an accepted fit has learned, and an additional loss while the
room loses more than it usually does. The additional heat source says
whether something other than the radiator heats the room, and how strongly.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from homeassistant.components.sensor import SensorDeviceClass
import pytest

from custom_components.better_thermostat.sensor import (
    BetterThermostatAdditionalHeatSourceSensor,
    BetterThermostatInsulationSensor,
    _setup_algorithm_sensors,
)
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.const import CalibrationMode
from tests.factories import make_calibration_balance, trv_record
from tests.unit.test_sensor import (
    _make_bt_climate,
    _make_entity_registry,
    _make_entry,
    _trvs_in_modes,
)

COMPONENT = Path(__file__).parents[2] / "custom_components" / "better_thermostat"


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


def _room(fitted_room_time_constant: float | None = None):
    """Return a climate stand-in on MPC v2 whose clock stands at the reading.

    ``fitted_room_time_constant`` is the room time constant in minutes an
    accepted fit has learned, or ``None`` for a room without one.
    """
    debug = {
        "T_room_hat": 21.0,
        "T_rad_hat": 30.0,
        "D_hat_K_per_min": 0.0,
        "tau_room_min": 480.0,
        "coupling_rad_room": 0.5,
        "group_valve_pct": 40.0,
        "distributed_valve_pct": 40.0,
        "controller_version": "v2",
        "reid_tau_room": fitted_room_time_constant,
        "reid_gain": None,
    }
    bt = _make_bt_climate(
        real_trvs={
            "trv_1": trv_record(
                entity_id="trv_1",
                calibration_balance=make_calibration_balance(
                    CalibrationMode.MPC_V2_CALIBRATION, debug
                ),
            )
        }
    )
    bt.clock = MagicMock(monotonic=lambda: 1000.0)
    return bt


class TestInsulationSensor:
    """One sensor says how well the room holds its heat."""

    @pytest.mark.parametrize(
        ("fitted_room_time_constant", "state"),
        [
            (None, "not_learned"),
            (240.0, "poor"),
            (479.0, "poor"),
            (480.0, "average"),
            (959.0, "average"),
            (960.0, "good"),
            (1500.0, "good"),
        ],
    )
    def test_the_fitted_room_time_constant_grades_the_room(
        self, fitted_room_time_constant, state
    ):
        """A room that holds its heat for sixteen hours is well insulated."""
        bt = _room(fitted_room_time_constant)
        _record(bt.anomaly_evidence, 0.0)

        sensor = BetterThermostatInsulationSensor(bt)

        assert sensor.available is True
        assert sensor.native_value == state

    @pytest.mark.parametrize("fitted_room_time_constant", [None, 240.0, 1500.0])
    def test_a_loss_above_the_usual_one_overrides_the_grade(
        self, fitted_room_time_constant
    ):
        """While the room loses more than usual the grade does not describe it."""
        bt = _room(fitted_room_time_constant)
        _record(bt.anomaly_evidence, -0.006)

        assert BetterThermostatInsulationSensor(bt).native_value == "additional_loss"

    def test_a_heat_gain_leaves_the_grade(self):
        """Heat that enters the room says nothing about its insulation."""
        bt = _room(1500.0)
        _record(bt.anomaly_evidence, 0.016)

        assert BetterThermostatInsulationSensor(bt).native_value == "good"

    def test_a_room_without_an_observer_reading_is_unknown(self):
        """Nothing measures the room, so the sensor is unavailable."""
        assert BetterThermostatInsulationSensor(_room(1500.0)).available is False

    def test_a_stale_reading_leaves_the_sensor_unavailable(self):
        """A reading that is too old no longer stands for the room."""
        bt = _room(1500.0)
        _record(bt.anomaly_evidence, 0.0)
        bt.clock = MagicMock(monotonic=lambda: 1000.0 + 3600.0)

        assert BetterThermostatInsulationSensor(bt).available is False

    def test_the_sensor_is_a_primary_enumeration(self):
        """It describes the room and stands with the device's sensors."""
        sensor = BetterThermostatInsulationSensor(_room())

        assert sensor.device_class is SensorDeviceClass.ENUM
        assert sensor.options == [
            "additional_loss",
            "not_learned",
            "poor",
            "average",
            "good",
        ]
        assert sensor.state_class is None
        assert sensor.entity_category is None
        assert sensor.unique_id == "test_bt_123_insulation"


class TestAdditionalHeatSourceSensor:
    """One sensor says whether something other than the radiator heats the room."""

    @pytest.mark.parametrize(
        ("disturbance", "state"),
        [(0.0, "none"), (-0.016, "none"), (0.006, "weak"), (0.016, "strong")],
    )
    def test_the_sensor_grades_the_gain_of_the_observer_reading(
        self, disturbance, state
    ):
        """No source, a weak one and a strong one are the three states."""
        bt = _room()
        _record(bt.anomaly_evidence, disturbance)

        sensor = BetterThermostatAdditionalHeatSourceSensor(bt)

        assert sensor.available is True
        assert sensor.native_value == state

    def test_a_room_without_an_observer_reading_is_unknown(self):
        """Nothing measures the room, so the sensor is unavailable."""
        assert BetterThermostatAdditionalHeatSourceSensor(_room()).available is False

    def test_a_stale_reading_leaves_the_sensor_unavailable(self):
        """A reading that is too old no longer stands for the room."""
        bt = _room()
        _record(bt.anomaly_evidence, 0.016)
        bt.clock = MagicMock(monotonic=lambda: 1000.0 + 3600.0)

        assert BetterThermostatAdditionalHeatSourceSensor(bt).available is False

    def test_the_sensor_is_a_primary_enumeration(self):
        """It describes the room and stands with the device's sensors."""
        sensor = BetterThermostatAdditionalHeatSourceSensor(_room())

        assert sensor.device_class is SensorDeviceClass.ENUM
        assert sensor.options == ["none", "weak", "strong"]
        assert sensor.state_class is None
        assert sensor.entity_category is None
        assert sensor.unique_id == "test_bt_123_additional_heat_source"


@pytest.mark.asyncio
async def test_a_room_on_mpc_v2_gets_both_sensors():
    """Only the MPC v2 observer feeds the readings, so its rooms get the sensors."""
    entry = _make_entry()
    bt = _make_bt_climate(real_trvs=_trvs_in_modes(CalibrationMode.MPC_V2_CALIBRATION))
    with patch(
        "custom_components.better_thermostat.sensor.async_get_entity_registry",
        return_value=_make_entity_registry(),
    ):
        sensors = await _setup_algorithm_sensors(MagicMock(), entry, bt)

    kinds = {type(sensor) for sensor in sensors}
    assert BetterThermostatInsulationSensor in kinds
    assert BetterThermostatAdditionalHeatSourceSensor in kinds


def test_the_two_sensors_name_their_states():
    """Each state has a name a room's owner reads without the model."""
    sensors = json.loads((COMPONENT / "strings.json").read_text())["entity"]["sensor"]

    assert "unexplained_heat" not in sensors
    assert sensors["insulation"] == {
        "name": "Insulation",
        "state": {
            "additional_loss": "Additional loss",
            "not_learned": "Not learned",
            "poor": "Poor",
            "average": "Average",
            "good": "Good",
        },
    }
    assert sensors["additional_heat_source"] == {
        "name": "Additional heat source",
        "state": {"none": "None", "weak": "Weak", "strong": "Strong"},
    }


def test_the_german_names_are_the_ones_the_card_shows():
    """The German card reads Isolation and Zusätzliche Wärmequelle."""
    sensors = json.loads((COMPONENT / "translations" / "de.json").read_text())[
        "entity"
    ]["sensor"]

    assert sensors["insulation"]["name"] == "Isolation"
    assert sensors["additional_heat_source"]["name"] == "Zusätzliche Wärmequelle"


def test_every_state_of_the_two_sensors_has_an_icon():
    """A state without an icon falls back to the sensor's default silently."""
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]["sensor"]

    assert "unexplained_heat" not in icons
    assert icons["insulation"]["default"] == "mdi:home-thermometer-outline"
    assert set(icons["insulation"]["state"]) == {"additional_loss"}
    assert icons["additional_heat_source"]["default"] == "mdi:heat-wave"
    assert set(icons["additional_heat_source"]["state"]) == {"weak", "strong"}
