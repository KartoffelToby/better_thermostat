"""Provide the triggers Home Assistant's climate triggers do not cover.

Each trigger takes a target, so one automation can watch every Better
Thermostat of an area, a floor or a label. The device triggers in
``device_trigger.py`` watch one device each.
"""

from __future__ import annotations

from typing import Final, override

from homeassistant.components.climate.const import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import CONF_OPTIONS
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.automation import DomainSpec
from homeassistant.helpers.trigger import (
    ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR,
    EntityTargetStateTriggerBase,
    EntityTransitionTriggerBase,
    EntityTriggerBase,
    NotTriggeredReasonReporter,
    Trigger,
    TriggerConfig,
)
import probatio as vol

from .core.fsm.airing import AiringPhase
from .utils.automation_state import (
    CONF_REASON,
    SELECTABLE_HEATING_BLOCKS,
    bt_thermostats,
    has_device_error,
    is_airing_finished,
    is_target_temperature_reached,
)
from .utils.const import ATTR_STATE_AIRING, ATTR_STATE_HEATING_BLOCKED_BY

HEATING_BLOCKED_TRIGGER_SCHEMA = ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR.extend(
    {
        vol.Required(CONF_OPTIONS, default={}): {
            vol.Optional(CONF_REASON): vol.All(
                vol.EnsureList(), vol.NonEmpty(), [vol.In(SELECTABLE_HEATING_BLOCKS)]
            )
        }
    }
)


class _ThermostatTriggerBase(EntityTriggerBase):
    """A trigger that watches Better Thermostat climate entities only."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec()}

    @override
    def entity_filter(self, entities: set[str]) -> set[str]:
        """Keep the Better Thermostats of the target."""
        return bt_thermostats(self._hass, super().entity_filter(entities))


class TargetTemperatureReachedTrigger(_ThermostatTriggerBase):
    """Fires when the room gets to its heating target."""

    @override
    def is_valid_transition(self, from_state: State, to_state: State) -> bool:
        """Require a room that was known to be below its target."""
        return is_target_temperature_reached(from_state) is False

    @override
    def is_valid_state(
        self, state: State, report_not_triggered: NotTriggeredReasonReporter
    ) -> bool:
        """Return whether the room is at or above its heating target."""
        return is_target_temperature_reached(state) is True

    @override
    def _should_include(self, state: State) -> bool:
        """Leave out a thermostat without a temperature to compare."""
        return (
            super()._should_include(state)
            and is_target_temperature_reached(state) is not None
        )


class DeviceErrorDetectedTrigger(_ThermostatTriggerBase):
    """Fires when a thermostat without a device error reports one."""

    @override
    def is_valid_transition(self, from_state: State, to_state: State) -> bool:
        """Require a thermostat that listed no error before."""
        return has_device_error(from_state) is False

    @override
    def is_valid_state(
        self, state: State, report_not_triggered: NotTriggeredReasonReporter
    ) -> bool:
        """Return whether the thermostat lists a TRV in error."""
        return has_device_error(state) is True


class DegradedModeEnteredTrigger(_ThermostatTriggerBase, EntityTransitionTriggerBase):
    """Fires when a thermostat loses a sensor and carries on without it."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec(value_source="degraded_mode")}
    _from_states = {False}
    _to_states = {True}


class AiringFinishedTrigger(_ThermostatTriggerBase, EntityTransitionTriggerBase):
    """Fires when an open window has aired the room and only costs heat."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec(value_source=ATTR_STATE_AIRING)}
    _from_states = {AiringPhase.AIRING}
    _to_states = {AiringPhase.FINISHED}

    @override
    def _should_include(self, state: State) -> bool:
        """Leave out a thermostat without a window sensor."""
        return super()._should_include(state) and is_airing_finished(state) is not None


class HeatingBlockedTrigger(_ThermostatTriggerBase, EntityTargetStateTriggerBase):
    """Fires when one of the chosen reasons starts to block the heating.

    A block that passes from one chosen reason to another is still the same
    block and does not fire again.
    """

    _domain_specs = {
        CLIMATE_DOMAIN: DomainSpec(value_source=ATTR_STATE_HEATING_BLOCKED_BY)
    }
    _schema = HEATING_BLOCKED_TRIGGER_SCHEMA

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Read the chosen reasons; without any, every reason counts."""
        super().__init__(hass, config)
        self._to_states = set(self._options.get(CONF_REASON, SELECTABLE_HEATING_BLOCKS))


TRIGGERS: Final[dict[str, type[Trigger]]] = {
    "airing_finished": AiringFinishedTrigger,
    "degraded_mode_entered": DegradedModeEnteredTrigger,
    "device_error_detected": DeviceErrorDetectedTrigger,
    "heating_blocked": HeatingBlockedTrigger,
    "target_temperature_reached": TargetTemperatureReachedTrigger,
}


async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
    """Return the triggers of Better Thermostat."""
    return TRIGGERS
