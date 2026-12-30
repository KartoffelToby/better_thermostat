"""A TRV without a valve to write to holds no written position."""

from homeassistant.core import State

from custom_components.better_thermostat.model_fixes.types import ValveReading
from custom_components.better_thermostat.utils.valve_readback import (
    ValveReadback,
    compare_valve_readings,
)
from tests.factories import make_trv


def test_a_matching_number_is_no_answer_without_a_valve_channel():
    """The number reports the TRV's own position, which nobody wrote."""
    trv = make_trv()
    assert trv.capabilities().supports_valve_write is False
    reading = ValveReading(State("number.valve", "50"), 50.0)

    assert compare_valve_readings(trv, [reading]) is ValveReadback.UNREADABLE
