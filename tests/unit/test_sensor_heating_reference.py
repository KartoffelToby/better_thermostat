"""The sensor "Sustained heat loss" shows whether it judges a loss the heating makes up for.

Until the tracker has learned the heating shortfall from 6 hours of heating
steps, the detector reads a held room by its cooling only and does not
judge a loss the heating makes up for. The attribute `heating_reference`
shows which of the two holds, so a silent detector is told from a blind one.
"""

from __future__ import annotations

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from custom_components.better_thermostat.sensor import (
    BetterThermostatSustainedHeatLossDetectionSensor,
)
from custom_components.better_thermostat.utils.anomaly_evidence import HeatingShortfall
from tests.unit.test_sensor import _make_bt_climate


def _sensor(shortfall: HeatingShortfall):
    """Return the sensor of a watched room whose tracker holds ``shortfall``."""
    bt = _make_bt_climate()
    bt.anomaly_evidence._parasitic_loss_watch = ParasiticLossWatch.MONITORING
    bt.anomaly_evidence.restore_heating_shortfall(shortfall)
    return BetterThermostatSustainedHeatLossDetectionSensor(bt)


def test_a_shortfall_short_of_six_hours_of_heating_is_learning() -> None:
    """A room that heated for 5 hours shows the reference as learning."""
    sensor = _sensor(HeatingShortfall(kelvin_per_min=-0.03, heating_seconds=18_000.0))

    assert sensor.extra_state_attributes == {"heating_reference": "learning"}


def test_a_shortfall_after_six_hours_of_heating_is_learned() -> None:
    """After 6 hours of heating steps the reference is learned."""
    sensor = _sensor(HeatingShortfall(kelvin_per_min=-0.03, heating_seconds=21_600.0))

    assert sensor.extra_state_attributes == {"heating_reference": "learned"}
