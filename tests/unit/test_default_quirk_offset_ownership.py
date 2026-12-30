"""The offset reset of a fresh TRV is sent only when a device can take it.

Home Assistant drops a service call aimed at an entity that carries no state
or is unavailable. Where the offset counts, a reset that was dropped has to
be sent again, so the thermostat holds the TRV back instead of reading the
dropped call as a reset. Once the offset is no longer the thermostat's to
write, because the device was released or regulates on a bound sensor, the
reset has nothing left to wait for.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.model_fixes import default as default_quirk
from custom_components.better_thermostat.model_fixes.types import (
    OffsetResetNotSentError,
)
from custom_components.better_thermostat.utils.const import CalibrationOutput
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    release_device,
    trv_record,
)

ENTITY_ID = "climate.trv"
DEVICE_ID = "device-1"
CALIBRATION_ENTITY = "number.trv_local_temperature_calibration"
CHILD_LOCK_SWITCH = "switch.trv_child_lock"
AWAY_SWITCH = "switch.trv_away_mode"
RESET = ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0})
LOCK = ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH})
AWAY_OFF = ("switch", "turn_off", {"entity_id": AWAY_SWITCH})


def _thermostat(states: dict[str, str], *, child_lock: bool | None = None):
    """Build a thermostat calibrated through the offset of its one TRV."""
    thermostat = ThermostatStandIn()
    thermostat.device_name = "Test BT"
    thermostat.context = None
    thermostat.window_sensor_entity_id = None
    thermostat.door_sensor_entity_id = None
    thermostat.hass = MagicMock()
    thermostat.hass.services.async_call = AsyncMock()
    thermostat.hass.states.get = lambda requested: (
        State(requested, states[requested]) if requested in states else None
    )
    trv = trv_record(
        entity_id=ENTITY_ID,
        advanced={} if child_lock is None else {"child_lock": child_lock},
    )
    trv.calibration = CalibrationOutput.LOCAL_BASED
    thermostat.real_trvs = {ENTITY_ID: trv}
    return thermostat


def _find(_registry, _device_id, _domains, keywords, owner=None):
    if "local_temperature_calibration" in keywords:
        return CALIBRATION_ENTITY
    return AWAY_SWITCH if "away_mode" in keywords else None


async def _run_tweak(thermostat) -> None:
    registry = make_entity_registry(make_registry_entry(ENTITY_ID, device_id=DEVICE_ID))
    with (
        patch.object(default_quirk.er, "async_get", return_value=registry),
        patch.object(default_quirk, "find_device_entity", side_effect=_find),
        patch.object(
            default_quirk, "find_child_lock_entity", return_value=CHILD_LOCK_SWITCH
        ),
    ):
        await default_quirk.initial_tweak(thermostat, ENTITY_ID)


def _calls(thermostat):
    return [
        (call.args[0], call.args[1], call.args[2])
        for call in thermostat.hass.services.async_call.await_args_list
    ]


@pytest.mark.asyncio
async def test_an_offset_without_a_state_is_left_for_the_next_initialisation():
    """An offset entity that has not loaded takes no write, so its reset is raised."""
    thermostat = _thermostat({CHILD_LOCK_SWITCH: STATE_OFF}, child_lock=True)

    with pytest.raises(OffsetResetNotSentError, match=CALIBRATION_ENTITY):
        await _run_tweak(thermostat)

    assert _calls(thermostat) == [LOCK]


@pytest.mark.asyncio
async def test_an_offset_that_loads_during_the_tweaks_is_reset():
    """The reset goes out once the offset entity carries a state."""
    states = {CHILD_LOCK_SWITCH: STATE_OFF}
    thermostat = _thermostat(states, child_lock=True)

    async def offset_loads(*_args, **_kwargs):
        states[CALIBRATION_ENTITY] = "1.5"

    thermostat.hass.services.async_call.side_effect = offset_loads

    await _run_tweak(thermostat)

    assert _calls(thermostat) == [LOCK, RESET]


@pytest.mark.asyncio
async def test_an_unavailable_offset_of_a_trv_bound_during_the_tweaks_is_left():
    """A remote sensor bound while the tweaks ran owns the offset, available or not."""
    thermostat = _thermostat(
        {CALIBRATION_ENTITY: STATE_UNAVAILABLE, CHILD_LOCK_SWITCH: STATE_OFF},
        child_lock=True,
    )

    with patch.object(
        default_quirk,
        "defers_to_bound_sensor",
        autospec=True,
        side_effect=[False, True],
    ):
        await _run_tweak(thermostat)

    assert _calls(thermostat) == [LOCK]


@pytest.mark.parametrize("scope", RELEASE_SCOPES)
@pytest.mark.asyncio
async def test_an_unavailable_offset_of_a_device_released_during_the_tweaks_is_left(
    scope,
):
    """A device released during the last tweak has no reset held against it."""
    thermostat = _thermostat(
        {CALIBRATION_ENTITY: STATE_UNAVAILABLE, AWAY_SWITCH: STATE_ON}
    )

    async def device_released(*_args, **_kwargs):
        release_device(thermostat, ENTITY_ID, scope)

    thermostat.hass.services.async_call.side_effect = device_released

    await _run_tweak(thermostat)

    assert _calls(thermostat) == [AWAY_OFF]
