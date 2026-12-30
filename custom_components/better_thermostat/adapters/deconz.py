"""Adapter for deCONZ devices.

This module implements the minimal adapter interface required by the
Better Thermostat integration for deCONZ-controlled TRV devices.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

from ..model_fixes.model_quirks import offset_from_device
from ..utils.helpers import state_is_live
from .base import AdapterCapabilities, DeviceChannels
from .generic import set_hvac_mode, set_temperature
from .types import AdapterHost, AdapterProbeHost

__all__ = (
    "CAPABILITIES",
    "get_calibration_offset",
    "get_calibration_offset_step",
    "get_info",
    "get_max_calibration_offset",
    "get_min_calibration_offset",
    "init",
    "offset_on_climate",
    "set_calibration_offset",
    "set_hvac_mode",
    "set_temperature",
    "set_valve",
)

if TYPE_CHECKING:
    from homeassistant.core import State

_LOGGER = logging.getLogger(__name__)

# deCONZ: offset via the deconz.configure service, no valve channel.
CAPABILITIES = AdapterCapabilities(
    offset_write=True, offset_needs_entity=False, valve_write=False
)

# The offset range and granularity the deCONZ configure service accepts.
# They belong to the ecosystem rather than to a discovered entity, so every
# deCONZ TRV reports the same three numbers and the write clamps to them.
OFFSET_MIN: Final = -6.0
OFFSET_MAX: Final = 6.0
OFFSET_STEP: Final = 1.0

# deCONZ expresses a thermostat's ``config/offset`` in hundredths of a degree,
# the same encoding it uses for ``heatsetpoint`` and the measured temperature:
# the value 250 is 2.5 K. Every number crossing this adapter's own interface is
# in Kelvin, so the wire value is scaled on the way out and back on the way in.
OFFSET_UNITS_PER_KELVIN: Final = 100


async def get_info(self: AdapterProbeHost, entity_id: str) -> DeviceChannels:
    """Get info from TRV."""
    state = self.hass.states.get(entity_id)
    if state is None:
        return DeviceChannels(offset_write=False, valve_write=False)
    _calibration_offset = state.attributes.get("offset", None)
    if _calibration_offset is None:
        return DeviceChannels(offset_write=False, valve_write=False)
    return DeviceChannels(offset_write=True, valve_write=False)


async def init(self: AdapterHost, entity_id: str) -> None:
    """Initialize adapter for an entity.

    This adapter does not require any special initialization, so the
    function returns None.
    """
    return


def offset_on_climate(state: State) -> float | None:
    """Return the offset in Kelvin a climate entity shows, None without one.

    Raises
    ------
    ValueError
        When the attribute carries no number.
    """
    if "offset" not in state.attributes:
        return None
    return float(str(state.attributes["offset"])) / OFFSET_UNITS_PER_KELVIN


async def get_calibration_offset(self: AdapterHost, entity_id: str) -> float:
    """Get current offset."""
    state = self.hass.states.get(entity_id)
    if not state_is_live(state):
        return 0.0
    try:
        return offset_on_climate(state) or 0.0
    except ValueError, TypeError:
        _LOGGER.warning(
            "better_thermostat %s: Could not convert calibration offset '%s' to float, using 0",
            self.device_name,
            state.attributes.get("offset"),
        )
        return 0.0


async def get_calibration_offset_step(self: AdapterHost, entity_id: str) -> float:
    """Get offset step."""
    return OFFSET_STEP


async def get_min_calibration_offset(self: AdapterHost, entity_id: str) -> float:
    """Get min offset."""
    return OFFSET_MIN


async def get_max_calibration_offset(self: AdapterHost, entity_id: str) -> float:
    """Get max offset."""
    return OFFSET_MAX


async def set_calibration_offset(
    self: AdapterHost, entity_id: str, calibration_offset: float
) -> bool:
    """Write a calibration offset through the deCONZ configure service.

    deCONZ counts the offset in hundredths of a Kelvin, so the clamped Kelvin
    value is scaled by ``OFFSET_UNITS_PER_KELVIN`` here. The ``configure``
    service forwards that payload to the REST API unaltered.

    Parameters
    ----------
    self : AdapterHost
        Host providing Home Assistant access and the per-TRV records.
    entity_id : str
        Entity ID of the TRV to write to
    calibration_offset : float
        Calibration offset in Kelvin, clamped to the range deCONZ accepts

    Returns
    -------
    bool
        True once the write went out. The offset rides on the TRV's own
        service call, so every deCONZ TRV has the channel.
    """
    calibration_offset = min(
        await get_max_calibration_offset(self, entity_id), calibration_offset
    )
    calibration_offset = max(
        await get_min_calibration_offset(self, entity_id), calibration_offset
    )
    counts = round(calibration_offset * OFFSET_UNITS_PER_KELVIN)
    self.real_trvs[entity_id].write_log.went_out_as(
        "offset", counts / OFFSET_UNITS_PER_KELVIN
    )
    await self.hass.services.async_call(
        "deconz",
        "configure",
        {"entity": entity_id, "field": "/config", "data": {"offset": counts}},
        blocking=True,
        context=self.context,
    )
    self.real_trvs[entity_id].last_calibration = offset_from_device(
        self, entity_id, calibration_offset
    )
    return True


async def set_valve(self: AdapterHost, entity_id: str, valve: float) -> None:
    """Set new target valve."""
    return
