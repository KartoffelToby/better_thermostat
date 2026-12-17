"""The two source sensors say how fresh their reading is and what it rests on.

"Insulation" and "Additional heat source" read the room only while the
radiator is at rest and keep their last reading otherwise. The attribute
`reading` tells the two apart. "Insulation" also names the room time constant
behind its grade and where that time constant came from.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from custom_components.better_thermostat.sensor import (
    BetterThermostatAdditionalHeatSourceSensor,
    BetterThermostatInsulationSensor,
)
from custom_components.better_thermostat.utils.const import CalibrationMode
from tests.factories import (
    OBSERVER_STEP_SECONDS,
    make_calibration_balance,
    record_at_rest,
    record_observer_step,
    trv_record,
)
from tests.unit.test_sensor import _make_bt_climate

NOW = 30_000.0
SOURCE_SENSORS = [
    BetterThermostatInsulationSensor,
    BetterThermostatAdditionalHeatSourceSensor,
]


def _room(*, fitted: float | None = None, learned: float | None = None):
    """Return an MPC v2 room with a fitted and a learned time constant."""
    debug = {
        "T_room_hat": 21.0,
        "T_rad_hat": 30.0,
        "D_hat_K_per_min": 0.0,
        "tau_room_min": 480.0,
        "coupling_rad_room": 0.5,
        "group_valve_pct": 0.0,
        "distributed_valve_pct": 0.0,
        "controller_version": "v2",
        "reid_tau_room": fitted,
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
        },
        cooling_time_constant_minutes=learned,
    )
    bt.clock = MagicMock(monotonic=lambda: NOW)
    return bt


@pytest.mark.parametrize("sensor_type", SOURCE_SENSORS)
def test_a_reading_at_rest_is_live(sensor_type) -> None:
    """With the radiator at rest the sensor follows the room."""
    bt = _room(learned=1200.0)
    record_at_rest(bt.anomaly_evidence, 0.0, until_monotonic=NOW)

    assert sensor_type(bt).extra_state_attributes["reading"] == "live"


@pytest.mark.parametrize("sensor_type", SOURCE_SENSORS)
def test_a_reading_while_the_valve_is_open_is_held(sensor_type) -> None:
    """With the radiator heating the sensor keeps its last reading."""
    bt = _room(learned=1200.0)
    record_at_rest(
        bt.anomaly_evidence, 0.0, until_monotonic=NOW - OBSERVER_STEP_SECONDS
    )
    record_observer_step(
        bt.anomaly_evidence,
        now_monotonic=NOW,
        disturbance_kelvin_per_min=0.0,
        commanded_valve_percent=30.0,
    )

    assert sensor_type(bt).extra_state_attributes["reading"] == "held"


@pytest.mark.parametrize(
    ("fitted", "learned", "minutes", "source"),
    [(1500.0, 300.0, 1500, "fit"), (None, 700.0, 700, "cooling")],
)
def test_insulation_names_the_time_constant_behind_its_grade(
    fitted, learned, minutes, source
) -> None:
    """A fit wins over what the room's cooling taught, and the sensor says which."""
    bt = _room(fitted=fitted, learned=learned)
    record_at_rest(bt.anomaly_evidence, 0.0, until_monotonic=NOW)

    attributes = BetterThermostatInsulationSensor(bt).extra_state_attributes

    assert attributes["time_constant_minutes"] == minutes
    assert attributes["time_constant_source"] == source


def test_insulation_without_a_time_constant_names_none() -> None:
    """A room that learned nothing shows no time constant."""
    bt = _room()
    record_at_rest(bt.anomaly_evidence, 0.0, until_monotonic=NOW)

    attributes = BetterThermostatInsulationSensor(bt).extra_state_attributes

    assert attributes == {"reading": "live"}


def test_the_heat_source_sensor_names_no_time_constant() -> None:
    """The time constant grades the insulation, not the heat source."""
    bt = _room(learned=700.0)
    record_at_rest(bt.anomaly_evidence, 0.0, until_monotonic=NOW)

    attributes = BetterThermostatAdditionalHeatSourceSensor(bt).extra_state_attributes

    assert attributes == {"reading": "live"}
