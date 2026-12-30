"""The heating rest of a reversible AC reads the temperature the heating law reads.

A room whose sensor has failed is heated on the TRV readings
(``SENSOR_FALLBACK``) or holds its last target without a reading (``HOLD``).
The value the failed sensor last sent stays on the entity in both.
"""

from dataclasses import replace

from homeassistant.components.climate.const import HVACMode
import pytest

from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.utils.controlling import (
    _heating_rests_dual_role_device,
)

from . import test_control_trv as control_trv_tests

_DUAL_ROLE = control_trv_tests.TestControlTrvOnADualRoleEntity
_SHARED_ID = _DUAL_ROLE.SHARED_ID
_LAST_SENSOR_VALUE = 17.6


def _room_whose_sensor_failed(mode: ControlMode, device_reading: float):
    """Build the 16-18 °C room with a failed sensor and a heating device."""
    room = _DUAL_ROLE._make_resting_room(HVACMode.HEAT, room=_LAST_SENSOR_VALUE)
    room.kernel_state = replace(
        room.kernel_state, control_mode=ControlModeState(mode=mode)
    )
    room.real_trvs[_SHARED_ID].current_temperature = device_reading
    room.hass.states.get.return_value.attributes = {
        "temperature": 18.0,
        "current_temperature": device_reading,
    }
    return room


@pytest.mark.parametrize(("device_reading", "rests"), [(15.0, False), (17.6, True)])
def test_a_fallback_room_rests_the_device_on_the_trv_reading(device_reading, rests):
    """Under SENSOR_FALLBACK the device rests when the TRV reading needs no heat."""
    room = _room_whose_sensor_failed(ControlMode.SENSOR_FALLBACK, device_reading)

    assert _heating_rests_dual_role_device(room, _SHARED_ID) is rests


def test_a_room_on_hold_keeps_the_heating_mode():
    """Under HOLD no temperature is usable, so the device keeps its heating mode."""
    room = _room_whose_sensor_failed(ControlMode.HOLD, device_reading=17.6)

    assert _heating_rests_dual_role_device(room, _SHARED_ID) is False
