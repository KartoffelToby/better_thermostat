"""Provide the conditions Home Assistant's climate conditions do not cover.

Each condition takes a target, so one automation can test every Better
Thermostat of an area, a floor or a label. The device conditions in
``device_condition.py`` test one device each.
"""

from __future__ import annotations

from typing import Final, override

from homeassistant.components.climate.const import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityStateAttribute,
)
from homeassistant.const import CONF_OPTIONS
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.automation import DomainSpec
from homeassistant.helpers.condition import (
    ENTITY_STATE_CONDITION_SCHEMA_ANY_ALL,
    Condition,
    ConditionConfig,
    EntityConditionBase,
    EntityStateConditionBase,
)
import probatio as vol

from .utils.automation_state import (
    CONF_REASON,
    SELECTABLE_HEATING_BLOCKS,
    bt_thermostats,
    has_device_error,
    is_airing_finished,
    is_target_temperature_reached,
)
from .utils.const import (
    ATTR_STATE_AIRING,
    ATTR_STATE_ERRORS,
    ATTR_STATE_HEATING_BLOCKED_BY,
)

HEATING_BLOCKED_CONDITION_SCHEMA = ENTITY_STATE_CONDITION_SCHEMA_ANY_ALL.extend(
    {
        vol.Required(CONF_OPTIONS, default={}): {
            vol.Optional(CONF_REASON): vol.All(
                vol.EnsureList(), vol.NonEmpty(), [vol.In(SELECTABLE_HEATING_BLOCKS)]
            )
        }
    }
)


class _ThermostatConditionBase(EntityConditionBase):
    """A condition that tests Better Thermostat climate entities only.

    Every ``_domain_specs`` names an attribute: Home Assistant then dates the
    ``for`` duration by the last update rather than by the last mode change.
    """

    @override
    def entity_filter(self, entities: set[str]) -> set[str]:
        """Keep the Better Thermostats of the target."""
        return bt_thermostats(self._hass, super().entity_filter(entities))


class TargetTemperatureReachedCondition(_ThermostatConditionBase):
    """Passes while the room is at or above its heating target."""

    _domain_specs = {
        CLIMATE_DOMAIN: DomainSpec(
            value_source=ClimateEntityStateAttribute.CURRENT_TEMPERATURE
        )
    }

    @override
    def is_valid_state(self, entity_state: State) -> bool:
        """Return whether the room is at or above its heating target."""
        return is_target_temperature_reached(entity_state) is True

    @override
    def _should_include(self, _state: State) -> bool:
        """Leave out a thermostat without a temperature to compare."""
        return (
            super()._should_include(_state)
            and is_target_temperature_reached(_state) is not None
        )


class DeviceErrorCondition(_ThermostatConditionBase):
    """Passes while the thermostat lists a TRV in error."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec(value_source=ATTR_STATE_ERRORS)}

    @override
    def is_valid_state(self, entity_state: State) -> bool:
        """Return whether the thermostat lists a TRV in error."""
        return has_device_error(entity_state) is True


class DegradedModeCondition(_ThermostatConditionBase, EntityStateConditionBase):
    """Passes while the thermostat runs without one of its sensors."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec(value_source="degraded_mode")}
    _states = {True}


class AiringFinishedCondition(_ThermostatConditionBase):
    """Passes while a window is open for longer than the airing needs."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec(value_source=ATTR_STATE_AIRING)}

    @override
    def is_valid_state(self, entity_state: State) -> bool:
        """Return whether the airing is finished and the window still open."""
        return is_airing_finished(entity_state) is True

    @override
    def _should_include(self, _state: State) -> bool:
        """Leave out a thermostat without a window sensor."""
        return (
            super()._should_include(_state) and is_airing_finished(_state) is not None
        )


class HeatingBlockedCondition(_ThermostatConditionBase, EntityStateConditionBase):
    """Passes while one of the chosen reasons blocks the heating."""

    _domain_specs = {
        CLIMATE_DOMAIN: DomainSpec(value_source=ATTR_STATE_HEATING_BLOCKED_BY)
    }
    _schema = HEATING_BLOCKED_CONDITION_SCHEMA

    def __init__(self, hass: HomeAssistant, config: ConditionConfig) -> None:
        """Read the chosen reasons; without any, every reason counts."""
        super().__init__(hass, config)
        options = config.options or {}
        self._states = set(options.get(CONF_REASON, SELECTABLE_HEATING_BLOCKS))


CONDITIONS: Final[dict[str, type[Condition]]] = {
    "has_device_error": DeviceErrorCondition,
    "is_airing_finished": AiringFinishedCondition,
    "is_degraded": DegradedModeCondition,
    "is_heating_blocked": HeatingBlockedCondition,
    "is_target_temperature_reached": TargetTemperatureReachedCondition,
}


async def async_get_conditions(hass: HomeAssistant) -> dict[str, type[Condition]]:
    """Return the conditions of Better Thermostat."""
    return CONDITIONS
