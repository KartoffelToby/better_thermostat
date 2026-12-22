"""What a report says about a TRV Better Thermostat just switched on."""

from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.events.trv import _note_wake_up
from custom_components.better_thermostat.trv import (
    WAKE_UP_DEFAULT_SECONDS,
    WAKE_UP_DEFAULT_SETPOINT,
    WithdrawnHvacMode,
)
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
    trv.woken_at = bt.clock.monotonic()
    woke_with = _state(HVACMode.HEAT, MAXIMUM)
    _note_wake_up(bt, trv, DEFAULT_TRV_ID, woke_with, woke_with)
    assert trv.wake_up_setpoint == MAXIMUM

    with patch(
        "custom_components.better_thermostat.events.trv.cooling_owns_dual_role_report",
        return_value=cooling,
    ):
        _note_wake_up(bt, trv, DEFAULT_TRV_ID, woke_with, woke_with)

    assert trv.wake_up_setpoint == (None if cooling else MAXIMUM)
    assert (trv.woken_at is None) is cooling


@pytest.mark.parametrize(
    ("woke_with", "reported"),
    [(WAKE_UP_DEFAULT_SETPOINT, MAXIMUM), (MAXIMUM, WAKE_UP_DEFAULT_SETPOINT)],
    ids=["default_then_maximum", "maximum_then_default"],
)
def test_the_other_wake_up_setpoint_is_a_press_once_the_time_is_over(
    woke_with: float, reported: float
) -> None:
    """A device awake for long that leaves the setpoint it woke with was turned."""
    trv = make_bt().real_trvs[DEFAULT_TRV_ID]
    trv.woken_at = 100.0
    trv.note_wake_up_setpoint(woke_with, MAXIMUM, 101.0)
    late = 101.0 + WAKE_UP_DEFAULT_SECONDS
    trv.note_wake_up_setpoint(woke_with, MAXIMUM, late)
    assert trv.superseded_setpoint_values(late) == [woke_with]

    trv.note_wake_up_setpoint(reported, MAXIMUM, late)
    assert trv.superseded_setpoint_values(late) == []


@pytest.mark.parametrize("lands_in_time", [True, False])
def test_a_switch_that_did_not_answer_wakes_the_device_when_it_lands(
    lands_in_time: bool,
) -> None:
    """A switch-on whose call timed out starts the wake-up time as it lands."""
    bt = make_bt()
    bt.cooler_entity_id = None
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    now = bt.clock.monotonic()
    sent_at = now - 25.0
    trv.woken_at = sent_at
    trv.system_mode_received = True
    trv.withdrawn_hvac_mode = WithdrawnHvacMode(
        mode=HVACMode.HEAT, until=now + (60.0 if lands_in_time else -1.0)
    )

    _note_wake_up(
        bt, trv, DEFAULT_TRV_ID, _state(HVACMode.OFF, 7.0), _state(HVACMode.HEAT, 7.0)
    )

    assert trv.woken_at is not None
    assert (trv.woken_at > sent_at) is lands_in_time
