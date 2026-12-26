"""Shelly adapter for TRV devices.

A strict superset of the generic adapter: it adds a valve channel for the
Shelly BLU TRV and the Shelly TRV (Gen1, SHTRV-01), and Better Thermostat
writes its valve percentage to their valve position number.

The Shelly integration publishes a BLU TRV's valve number only once the
TRV's own thermostat is switched off. A Gen1 TRV publishes its valve number
all the time; a position written there switches the TRV's automatic
temperature control off until a target temperature is set again, which
Better Thermostat does not do while it drives the valve.
"""

from __future__ import annotations

from dataclasses import replace
import logging

from homeassistant.helpers import entity_registry as er

from ..utils.helpers import find_valve_entity
from .base import AdapterCapabilities, DeviceChannels
from .generic import (
    discover_calibration_entity,
    get_calibration_offset,
    get_calibration_offset_step,
    get_info as generic_get_info,
    get_max_calibration_offset,
    get_min_calibration_offset,
    set_calibration_offset as generic_set_calibration_offset,
    set_hvac_mode as generic_set_hvac_mode,
    set_temperature as generic_set_temperature,
)
from .types import AdapterHost, AdapterProbeHost
from .valve_entity import discover_valve_entity, write_valve_percent

__all__ = (
    "CAPABILITIES",
    "get_calibration_offset",
    "get_calibration_offset_step",
    "get_info",
    "get_max_calibration_offset",
    "get_min_calibration_offset",
    "init",
    "set_calibration_offset",
    "set_hvac_mode",
    "set_temperature",
    "set_valve",
)

_LOGGER = logging.getLogger(__name__)

# Shelly: the offset rides on a discovered calibration entity as on any
# climate entity, the valve on the TRV's valve number entity.
CAPABILITIES = AdapterCapabilities(
    offset_write=True,
    valve_write=True,
    valve_only=True,
    restores_mode_after_offset=True,
)

# The Shelly integration keys a BLU TRV's entities on its ``blutrv:<id>``
# component, so the unique ID of its valve number carries that key.
_BLU_TRV_KEY = "-blutrv:"

# The Shelly integration keys a Gen1 TRV's valve number on the ``valvePos``
# attribute of the device block: ``<mac>-device_<channel>-valvePos``. No other
# Gen1 device publishes that attribute.
_GEN1_VALVE_BLOCK = "device"
_GEN1_VALVE_ATTRIBUTE = "valvepos"


def _is_gen1_trv_valve(unique_id: str) -> bool:
    """Whether a unique ID names the valve number of a Shelly TRV (Gen1).

    Parameters
    ----------
    unique_id : str
        Lower-cased unique ID of the registry entry.

    Returns
    -------
    bool
        True when the ID ends in the device block's ``valvePos`` attribute.
    """
    parts = unique_id.rsplit("-", 2)
    if len(parts) != 3:
        return False
    _mac, block, attribute = parts
    return (
        attribute == _GEN1_VALVE_ATTRIBUTE
        and block.split("_", 1)[0] == _GEN1_VALVE_BLOCK
    )


def _is_trv_valve_entity(self: AdapterProbeHost, entity_id: str) -> bool:
    """Whether the entity is the valve number of a Shelly BLU or Gen1 TRV.

    Parameters
    ----------
    self : AdapterProbeHost
        Host providing Home Assistant access.
    entity_id : str
        Entity ID to look up in the entity registry.

    Returns
    -------
    bool
        True when the registry entry's unique ID names a BLU TRV component
        or the valve attribute of a Gen1 TRV.
    """
    entry = er.async_get(self.hass).async_get(entity_id)
    if entry is None:
        return False
    unique_id = (entry.unique_id or "").lower()
    return _BLU_TRV_KEY in unique_id or _is_gen1_trv_valve(unique_id)


async def get_info(self: AdapterProbeHost, entity_id: str) -> DeviceChannels:
    """Report offset and valve capabilities of the TRV.

    The offset follows the generic adapter. The valve is offered once the
    TRV publishes a writable BLU TRV or Gen1 TRV valve number. The Shelly
    integration publishes a BLU TRV's only while the TRV's own thermostat is
    switched off.
    """
    channels = await generic_get_info(self, entity_id)
    valve = await find_valve_entity(self, entity_id)
    valve_entity = valve.get("entity_id") if valve is not None else None
    support_valve = bool(
        valve is not None
        and valve_entity
        and valve.get("writable", False)
        and _is_trv_valve_entity(self, valve_entity)
    )
    return replace(channels, valve_write=support_valve)


async def init(self: AdapterHost, entity_id: str) -> None:
    """Initialize the Shelly adapter for a TRV entity.

    Adopts the valve number of a BLU TRV or a Gen1 TRV and the local
    calibration entity. Any other valve entity discovery finds is let go
    again, so no valve channel exists for it.
    """
    await discover_valve_entity(self, entity_id)
    trv = self.real_trvs[entity_id]
    if trv.valve_position_entity and not _is_trv_valve_entity(
        self, trv.valve_position_entity
    ):
        _LOGGER.debug(
            "better_thermostat %s: valve entity %s of %s is no Shelly TRV "
            "valve, not adopted",
            self.device_name,
            trv.valve_position_entity,
            entity_id,
        )
        trv.valve_position_entity = None
        trv.valve_position_writable = None
    await discover_calibration_entity(self, entity_id)


async def set_temperature(
    self: AdapterHost, entity_id: str, temperature: float
) -> None:
    """Set the device target only while BT controls its thermostat."""
    trv = self.real_trvs[entity_id]
    if trv.uses_valve_only_control:
        trv.write_log.nothing_sent("temperature")
        return
    await generic_set_temperature(self, entity_id, temperature)


async def set_hvac_mode(self: AdapterHost, entity_id: str, hvac_mode: str) -> None:
    """Leave the device thermostat disabled while BT controls its valve."""
    trv = self.real_trvs[entity_id]
    if trv.uses_valve_only_control:
        trv.write_log.nothing_sent("hvac_mode")
        return
    await generic_set_hvac_mode(self, entity_id, hvac_mode)


async def set_calibration_offset(
    self: AdapterHost, entity_id: str, calibration_offset: float
) -> bool:
    """Write an offset only while BT controls the device thermostat."""
    if self.real_trvs[entity_id].uses_valve_only_control:
        return False
    return await generic_set_calibration_offset(self, entity_id, calibration_offset)


async def set_valve(self: AdapterHost, entity_id: str, valve: float) -> None:
    """Write a valve position (0-100 %) to the TRV's valve number entity."""
    await write_valve_percent(self, entity_id, valve)
