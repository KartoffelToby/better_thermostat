"""The heat source sensor shows that its reading is held while the room confirms nothing.

A heat source needs the room's cooling residual. While that is unknown, in
the first hour of reading and under an open contact, the sensor keeps its
last reading although the radiator is at rest. The loss behind "Insulation"
does not need it.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.better_thermostat.sensor import (
    BetterThermostatAdditionalHeatSourceSensor,
    BetterThermostatInsulationSensor,
)
from tests.factories import record_at_rest
from tests.heated_room import HeatedRoom
from tests.unit.test_sensor import _make_bt_climate


def test_an_unconfirmed_heat_source_reads_none_and_held() -> None:
    """At rest without a room reading the heat source is held, the loss live."""
    bt = _make_bt_climate(real_trvs={})
    bt.clock = MagicMock(monotonic=lambda: 30_000.0)
    record_at_rest(bt.anomaly_evidence, 0.03, until_monotonic=30_000.0)

    heat_source = BetterThermostatAdditionalHeatSourceSensor(bt)
    insulation = BetterThermostatInsulationSensor(bt)

    assert heat_source.available
    assert heat_source.native_value == "none"
    assert heat_source.extra_state_attributes == {"reading": "held"}
    assert insulation.extra_state_attributes["reading"] == "live"


def test_a_room_read_for_hours_at_rest_gives_a_live_heat_source() -> None:
    """With a known cooling residual the heat source sensor follows the room."""
    room = HeatedRoom()
    for _ in range(36):
        room.cycle(valve_percent=0.0)
    bt = _make_bt_climate(real_trvs={})
    bt.anomaly_evidence = room.tracker

    sensor = BetterThermostatAdditionalHeatSourceSensor(bt)

    assert sensor.extra_state_attributes == {"reading": "live"}
