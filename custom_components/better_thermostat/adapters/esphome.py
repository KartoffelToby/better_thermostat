"""ESPHome adapter for TRV devices.

ESPHome serves a TRV through a climate entity, so the setpoint, the mode
and the offset follow the generic adapter. On top of that a node can publish
its valve opening as a number entity, which this adapter offers as the valve
channel.

The author of a node decides what it publishes and what each entity is
called: one node may drive several heating zones, and a number that limits
the valve travel sits next to the one that sets the opening. A valve number
is therefore adopted only where it is the single one on a device that holds
a single climate entity. Any other device is driven through its setpoint.
"""

from __future__ import annotations

import logging
import re
from typing import Final

from homeassistant.const import PERCENTAGE
from homeassistant.helpers import entity_registry as er

from ..utils.const import CalibrationOutput
from .base import AdapterCapabilities, DeviceChannels
from .generic import (
    discover_calibration_entity,
    get_calibration_offset,
    get_calibration_offset_step,
    get_max_calibration_offset,
    get_min_calibration_offset,
    set_calibration_offset,
    set_hvac_mode,
    set_temperature,
)
from .types import AdapterHost, AdapterProbeHost
from .valve_entity import (
    discover_valve_entity,
    find_entity_channels,
    write_valve_percent,
)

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

# ESPHome: offset and valve position via discovered number entities.
CAPABILITIES = AdapterCapabilities(
    offset_write=True, valve_write=True, restores_mode_after_offset=True
)

# What the name of a valve number ends in, once a trailing zone number or
# percentage is set aside: "Valve position", "Valve opening degree 2".
_OPENING_WORDS: Final = frozenset({"position", "opening", "degree"})
_TRAILING_WORDS: Final = frozenset({"percent", "percentage"})

# Words that turn the name of an opening into the name of a setting for it.
_SETTING_WORDS: Final = frozenset(
    {
        "boost",
        "closed",
        "closing",
        "default",
        "failsafe",
        "fallback",
        "highest",
        "idle",
        "initial",
        "limit",
        "lowest",
        "max",
        "maximal",
        "maximum",
        "min",
        "minimal",
        "minimum",
        "startup",
    }
)


def _names_the_opening(name: str) -> bool:
    """Whether the name of a number entity stands for the valve opening.

    Parameters
    ----------
    name : str
        Name the node's configuration gives the number.

    Returns
    -------
    bool
        True for a valve's position, opening or opening degree; False for a
        limit or preset of it and for anything else.
    """
    words = re.findall(r"[a-z]+", name.lower())
    while words and words[-1] in _TRAILING_WORDS:
        words.pop()
    return (
        bool(words)
        and words[-1] in _OPENING_WORDS
        and "valve" in words
        and _SETTING_WORDS.isdisjoint(words)
    )


def _is_valve_number(entry: er.RegistryEntry) -> bool:
    """Whether a registry entry is a number that sets a valve opening."""
    return (
        entry.domain == "number"
        and entry.unit_of_measurement in (None, "", PERCENTAGE)
        and _names_the_opening(entry.original_name or "")
    )


def _own_valve_number(
    self: AdapterProbeHost, entity_id: str, *, refusal_level: int = logging.DEBUG
) -> str | None:
    """Return the valve number that belongs to one climate entity.

    Disabled entries count as well: a zone whose climate entity is disabled
    still has its valve on the device.

    Parameters
    ----------
    self : AdapterProbeHost
        Host providing Home Assistant access and the name to log under.
    entity_id : str
        Entity ID of the climate entity.
    refusal_level : int
        Level to log at when the device has valve numbers but none of them
        can be told to belong to this climate entity.

    Returns
    -------
    str or None
        Entity ID of the valve number, or None when the device has none or
        when it has several climate entities or several valve numbers.
    """
    registry = er.async_get(self.hass)
    climate = registry.async_get(entity_id)
    if climate is None or climate.device_id is None:
        return None
    on_device = er.async_entries_for_device(
        registry, climate.device_id, include_disabled_entities=True
    )
    on_node = [entry for entry in on_device if entry.platform == climate.platform]
    valves = [entry.entity_id for entry in on_node if _is_valve_number(entry)]
    if not valves:
        return None
    climates = [entry.entity_id for entry in on_node if entry.domain == "climate"]
    if len(valves) == 1 and len(climates) == 1:
        return valves[0]
    _LOGGER.log(
        refusal_level,
        "better_thermostat %s: cannot tell which valve belongs to %s, so none is "
        "used: its ESPHome device has the climate entities %s and the valve "
        "numbers %s. Give each zone a sub-device of its own in the ESPHome "
        "configuration",
        self.device_name,
        entity_id,
        ", ".join(sorted(climates)),
        ", ".join(sorted(valves)),
    )
    return None


async def get_info(self: AdapterProbeHost, entity_id: str) -> DeviceChannels:
    """Report the offset and valve channels of the TRV.

    The offset follows the generic adapter. The valve is offered where one
    valve number can be told to belong to the climate entity.
    """
    valve_number = _own_valve_number(self, entity_id)
    return await find_entity_channels(
        self, entity_id, accepts=lambda entry: entry.entity_id == valve_number
    )


async def init(self: AdapterHost, entity_id: str) -> None:
    """Initialize the ESPHome adapter for a TRV entity.

    Adopts the valve number entity and the local calibration entity. A TRV
    configured for direct valve control whose valve number cannot be told
    is named in the log as a warning.

    Initialization can run again for the same record, so a valve adopted by
    an earlier run is let go before the lookup: the entities the device has
    now decide whether there is a valve channel.
    """
    trv = self.real_trvs[entity_id]
    trv.valve_position_entity = None
    trv.valve_position_writable = None
    direct_valve = trv.calibration is CalibrationOutput.DIRECT_VALVE_BASED
    valve_number = _own_valve_number(
        self,
        entity_id,
        refusal_level=logging.WARNING if direct_valve else logging.DEBUG,
    )
    await discover_valve_entity(
        self, entity_id, accepts=lambda entry: entry.entity_id == valve_number
    )
    await discover_calibration_entity(self, entity_id)


async def set_valve(self: AdapterHost, entity_id: str, valve: float) -> None:
    """Write a valve position (0-100 %) to the TRV's valve number entity."""
    await write_valve_percent(self, entity_id, valve)
