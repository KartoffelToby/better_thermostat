"""Provide the triggers Home Assistant's climate triggers do not cover.

Each trigger takes a target, so one automation can watch every Better
Thermostat of an area, a floor or a label. The device triggers in
``device_trigger.py`` watch one device each.
"""

from __future__ import annotations

from typing import ClassVar, Final, override

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.climate.const import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_OPTIONS, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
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

from . import BetterThermostatData
from .core.desired import AnomalyCode
from .core.fsm.airing import AiringPhase
from .core.fsm.anomaly import ParasiticLossWatch
from .utils.anomaly_evidence import HeatSourceStrength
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
    ATTR_STATE_ANOMALIES,
    ATTR_STATE_HEATING_BLOCKED_BY,
    DOMAIN,
)

CONF_STRENGTH: Final = "strength"
STRENGTH_ANY: Final = "any"
ADDITIONAL_HEAT_LOSS_STATE: Final = "additional_loss"

HEAT_SOURCE_STRENGTH_STATES: Final[dict[str, frozenset[str]]] = {
    STRENGTH_ANY: frozenset(
        {HeatSourceStrength.WEAK.value, HeatSourceStrength.STRONG.value}
    ),
    HeatSourceStrength.WEAK.value: frozenset({HeatSourceStrength.WEAK.value}),
    HeatSourceStrength.STRONG.value: frozenset({HeatSourceStrength.STRONG.value}),
}

ADDITIONAL_HEAT_SOURCE_TRIGGER_SCHEMA = (
    ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR.extend(
        {
            vol.Optional(CONF_OPTIONS, default=dict): {
                vol.Optional(CONF_STRENGTH, default=STRENGTH_ANY): vol.In(
                    tuple(HEAT_SOURCE_STRENGTH_STATES)
                )
            }
        }
    )
)


def _filter_bt_entities(
    hass: HomeAssistant, entities: set[str], translation_key: str
) -> set[str]:
    """Return the subset of ``entities`` belonging to Better Thermostat with ``translation_key``.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entities : set[str]
        Candidate entity ids after domain-spec filtering.
    translation_key : str
        Expected entity registry translation key.

    Returns
    -------
    set[str]
        Matching Better Thermostat entity ids.
    """
    registry = er.async_get(hass)
    matched: set[str] = set()
    for entity_id in entities:
        entry = registry.async_get(entity_id)
        if (
            entry is not None
            and entry.platform == DOMAIN
            and entry.translation_key == translation_key
        ):
            matched.add(entity_id)
    return matched


def _anomaly_detection_active(hass: HomeAssistant, entity_id: str) -> bool:
    """Return whether anomaly detection is active for ``entity_id``.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entity_id : str
        Climate entity id belonging to Better Thermostat.

    Returns
    -------
    bool
        False only when a loaded Better Thermostat entry reports anomaly detection off.
    """
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None or entry.config_entry_id is None:
        return True
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    if config_entry is None or config_entry.state is not ConfigEntryState.LOADED:
        return True
    runtime_data = config_entry.runtime_data
    if (
        not isinstance(runtime_data, BetterThermostatData)
        or runtime_data.climate is None
    ):
        return True
    return runtime_data.climate.kernel_state.anomaly_detection


def _has_anomaly(state: State, anomaly_code: AnomalyCode) -> bool:
    """Return whether ``state`` publishes ``anomaly_code`` in its ``anomalies`` attribute.

    Parameters
    ----------
    state : State
        Climate entity state to inspect.
    anomaly_code : AnomalyCode
        Fault code to check for.

    Returns
    -------
    bool
        True when ``anomalies`` is a list containing ``anomaly_code.value``.
    """
    raw_anomalies: object = state.attributes.get(ATTR_STATE_ANOMALIES)
    return isinstance(raw_anomalies, list) and anomaly_code.value in raw_anomalies


class _BtTargetStateTriggerBase(EntityTargetStateTriggerBase):
    """Target-state trigger scoped to Better Thermostat entities by translation key."""

    _entity_translation_key: ClassVar[str]

    @override
    def entity_filter(self, entities: set[str]) -> set[str]:
        """Filter entities to Better Thermostat entities matching ``_entity_translation_key``.

        Parameters
        ----------
        entities : set[str]
            Candidate entity ids from target resolution.

        Returns
        -------
        set[str]
            Filtered Better Thermostat entity ids.
        """
        return _filter_bt_entities(
            self._hass, super().entity_filter(entities), self._entity_translation_key
        )


class HeatLossDetectedTrigger(_BtTargetStateTriggerBase):
    """Trigger when the insulation sensor reports additional heat loss."""

    _domain_specs = {SENSOR_DOMAIN: DomainSpec(device_class=SensorDeviceClass.ENUM)}
    _entity_translation_key = "insulation"
    _to_states = {ADDITIONAL_HEAT_LOSS_STATE}


class SustainedHeatLossDetectedTrigger(_BtTargetStateTriggerBase):
    """Trigger when the sustained heat loss sensor detects persistent heat loss."""

    _domain_specs = {SENSOR_DOMAIN: DomainSpec(device_class=SensorDeviceClass.ENUM)}
    _entity_translation_key = "sustained_heat_loss_detection"
    _to_states = {ParasiticLossWatch.DETECTED.value}


class AdditionalHeatSourceDetectedTrigger(_BtTargetStateTriggerBase):
    """Trigger when an additional heat source of the configured strength appears."""

    _domain_specs = {SENSOR_DOMAIN: DomainSpec(device_class=SensorDeviceClass.ENUM)}
    _entity_translation_key = "additional_heat_source"
    _schema = ADDITIONAL_HEAT_SOURCE_TRIGGER_SCHEMA

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Initialize the trigger with the selected heat-source strength.

        Parameters
        ----------
        hass : HomeAssistant
            The running Home Assistant instance.
        config : TriggerConfig
            Validated trigger configuration.
        """
        super().__init__(hass, config)
        strength = self._options.get(CONF_STRENGTH, STRENGTH_ANY)
        self._to_states = set(HEAT_SOURCE_STRENGTH_STATES[strength])


class WindowOpenedTrigger(_BtTargetStateTriggerBase):
    """Trigger when a Better Thermostat window or door sensor confirms opening."""

    _domain_specs = {
        BINARY_SENSOR_DOMAIN: DomainSpec(device_class=BinarySensorDeviceClass.OPENING)
    }
    _entity_translation_key = "window_door"
    _to_states = {STATE_ON}


class WindowClosedTrigger(_BtTargetStateTriggerBase):
    """Trigger when a Better Thermostat window or door sensor confirms closing."""

    _domain_specs = {
        BINARY_SENSOR_DOMAIN: DomainSpec(device_class=BinarySensorDeviceClass.OPENING)
    }
    _entity_translation_key = "window_door"
    _to_states = {STATE_OFF}


class _BtClimateAnomalyTriggerBase(EntityTriggerBase):
    """Trigger firing when a Better Thermostat climate entity gains an anomaly code."""

    _domain_specs = {CLIMATE_DOMAIN: DomainSpec()}
    _entity_translation_key: ClassVar[str] = "better_thermostat"
    _anomaly_code: ClassVar[AnomalyCode]

    @override
    def entity_filter(self, entities: set[str]) -> set[str]:
        """Filter entities to Better Thermostat climate entities.

        Parameters
        ----------
        entities : set[str]
            Candidate entity ids from target resolution.

        Returns
        -------
        set[str]
            Filtered Better Thermostat climate entity ids.
        """
        return _filter_bt_entities(
            self._hass, super().entity_filter(entities), self._entity_translation_key
        )

    @override
    def _should_include(self, state: State) -> bool:
        """Exclude rooms whose anomaly detection switch is turned off.

        Parameters
        ----------
        state : State
            Current entity state.

        Returns
        -------
        bool
            True when the entity is available and anomaly detection is enabled.
        """
        return super()._should_include(state) and _anomaly_detection_active(
            self._hass, state.entity_id
        )

    @override
    def is_valid_state(
        self, state: State, report_not_triggered: NotTriggeredReasonReporter
    ) -> bool:
        """Return whether ``state`` currently lists ``_anomaly_code``.

        Parameters
        ----------
        state : State
            Candidate target state.
        report_not_triggered : NotTriggeredReasonReporter
            Diagnostic callback for trace reporting.

        Returns
        -------
        bool
            True while ``_anomaly_code`` is present in ``anomalies``.
        """
        return _has_anomaly(state, self._anomaly_code)

    @override
    def is_valid_transition(self, from_state: State, to_state: State) -> bool:
        """Return whether ``_anomaly_code`` was absent before this state change.

        Parameters
        ----------
        from_state : State
            Previous entity state.
        to_state : State
            New entity state.

        Returns
        -------
        bool
            True when ``_anomaly_code`` was not present in ``from_state``.
        """
        return not _has_anomaly(from_state, self._anomaly_code)


class SuspectedOpenWindowDetectedTrigger(_BtClimateAnomalyTriggerBase):
    """Trigger when Better Thermostat reports a suspected open window."""

    _anomaly_code = AnomalyCode.UNEXPECTED_RAPID_LOSS


class NoHeatDeliveryDetectedTrigger(_BtClimateAnomalyTriggerBase):
    """Trigger when Better Thermostat reports no heat delivery."""

    _anomaly_code = AnomalyCode.NO_HEAT_DELIVERY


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
    "additional_heat_source_detected": AdditionalHeatSourceDetectedTrigger,
    "degraded_mode_entered": DegradedModeEnteredTrigger,
    "device_error_detected": DeviceErrorDetectedTrigger,
    "heat_loss_detected": HeatLossDetectedTrigger,
    "heating_blocked": HeatingBlockedTrigger,
    "no_heat_delivery_detected": NoHeatDeliveryDetectedTrigger,
    "suspected_open_window_detected": SuspectedOpenWindowDetectedTrigger,
    "sustained_heat_loss_detected": SustainedHeatLossDetectedTrigger,
    "target_temperature_reached": TargetTemperatureReachedTrigger,
    "window_closed": WindowClosedTrigger,
    "window_opened": WindowOpenedTrigger,
}


async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
    """Return the triggers of Better Thermostat."""
    return TRIGGERS
