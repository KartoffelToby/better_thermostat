"""The sensors split into the room's findings and the diagnostics behind them.

The sustained heat loss is one sensor that holds the finding and the reason
its detector is silent, so it is a primary entity like the other findings.
The TRV status is primary too.
"""

from __future__ import annotations

import json
from pathlib import Path

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from custom_components.better_thermostat.sensor import (
    BetterThermostatSustainedHeatLossDetectionSensor,
    BetterThermostatTrvStatusSensor,
)
from tests.unit.test_sensor import _make_bt_climate

STRINGS = (
    Path(__file__).parents[2]
    / "custom_components"
    / "better_thermostat"
    / "strings.json"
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


def test_the_observer_readings_have_no_binary_sensor_left():
    """The two momentary readings and the sustained loss left the binary platform."""
    binary = json.loads(STRINGS.read_text())["entity"]["binary_sensor"]

    assert set(binary) == {
        "suspected_open_window",
        "no_heat_delivery",
        "valve_stuck_open",
        "window_door",
        "valve_at_rest",
    }
