"""What a report says about a TRV Better Thermostat just switched on."""

from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.events.trv import _note_wake_up
from tests.factories import DEFAULT_TRV_ID, make_bt

MAXIMUM = 30.0


def _state(mode: HVACMode, setpoint: float) -> State:
    return State(DEFAULT_TRV_ID, mode, {"temperature": setpoint, "max_temp": MAXIMUM})


@pytest.mark.parametrize("cooling", [False, True], ids=["heating", "cooling"])
def test_the_cooling_channel_ends_the_wake_up(cooling: bool) -> None:
    """A shared device that cools holds no maximum it woke up to heat with."""
    bt = make_bt()
    bt.cooler_entity_id = None
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    trv.wake_up_until = bt.clock.monotonic() + 10.0
    woke_with = _state(HVACMode.HEAT, MAXIMUM)
    _note_wake_up(bt, trv, DEFAULT_TRV_ID, woke_with, woke_with)
    assert trv.wake_up_setpoint == MAXIMUM

    with patch(
        "custom_components.better_thermostat.events.trv.cooling_owns_dual_role_report",
        return_value=cooling,
    ):
        _note_wake_up(bt, trv, DEFAULT_TRV_ID, woke_with, woke_with)

    assert trv.wake_up_setpoint == (None if cooling else MAXIMUM)
    assert (trv.wake_up_until is None) is cooling
