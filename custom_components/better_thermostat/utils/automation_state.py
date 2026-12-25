"""What a published thermostat state says to the triggers and conditions.

``trigger.py`` and ``condition.py`` ask the same questions of the same state,
so the answers live here. Each reader answers ``None`` when the state does not
carry what it needs, which is neither a yes nor a no: a trigger does not take
the value coming back for the change it watches for.
"""

from __future__ import annotations

from typing import Final

from homeassistant.components.climate.const import ClimateEntityStateAttribute
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import json_loads

from ..core.desired import HeatingBlock
from ..core.fsm.airing import AiringPhase
from .const import ATTR_STATE_AIRING, ATTR_STATE_ERRORS
from .helpers import is_bt_climate_entity

CONF_REASON: Final = "reason"

# The blocks an automation can choose from. The thermostat is unavailable for
# as long as it starts up, so no automation ever reads the startup block.
SELECTABLE_HEATING_BLOCKS: Final = tuple(
    block.value for block in HeatingBlock if block is not HeatingBlock.STARTUP
)


def bt_thermostats(hass: HomeAssistant, entity_ids: set[str]) -> set[str]:
    """Return the Better Thermostat climate entities among ``entity_ids``.

    An area, floor or label holds the climate entities of every integration,
    the TRVs a thermostat drives among them.
    """
    registry = er.async_get(hass)
    return {
        entity_id
        for entity_id in entity_ids
        if (entry := registry.async_get(entity_id)) is not None
        and is_bt_climate_entity(entry)
    }


def _temperature(state: State, attribute: str) -> float | None:
    """Return a temperature attribute, or None when it holds no number."""
    value: object = state.attributes.get(attribute)
    return float(value) if isinstance(value, (int, float)) else None


def is_target_temperature_reached(state: State) -> bool | None:
    """Return whether the room is at or above the heating target.

    Both values come from one state and so share its unit. A thermostat with a
    cooler publishes a range instead of a single target, and its heating
    target is the lower end of that range.

    Parameters
    ----------
    state : State
        A published state of the thermostat.

    Returns
    -------
    bool or None
        None while the room temperature or the target is missing.
    """
    current = _temperature(state, ClimateEntityStateAttribute.CURRENT_TEMPERATURE)
    target = _temperature(state, ClimateEntityStateAttribute.TARGET_TEMPERATURE)
    if target is None:
        target = _temperature(state, ClimateEntityStateAttribute.TARGET_TEMP_LOW)
    if current is None or target is None:
        return None
    return current >= target


def has_device_error(state: State) -> bool | None:
    """Return whether the thermostat lists at least one TRV in error.

    Parameters
    ----------
    state : State
        A published state of the thermostat.

    Returns
    -------
    bool or None
        None when the state carries no readable error list.
    """
    published: object = state.attributes.get(ATTR_STATE_ERRORS)
    if not isinstance(published, str):
        return None
    try:
        errors = json_loads(published)
    except ValueError:
        return None
    return bool(errors) if isinstance(errors, list) else None


def is_airing_finished(state: State) -> bool | None:
    """Return whether the window in the room is open for longer than it is of use.

    Parameters
    ----------
    state : State
        A published state of the thermostat.

    Returns
    -------
    bool or None
        None for a thermostat without a window sensor, which publishes no
        phase.
    """
    phase: object = state.attributes.get(ATTR_STATE_AIRING)
    return None if phase is None else phase == AiringPhase.FINISHED
