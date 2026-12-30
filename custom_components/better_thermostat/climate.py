"""Better Thermostat."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
import json
import logging
import math
from random import randint
from typing import TYPE_CHECKING, Any, override

# Home Assistant imports
from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_PRESET_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    PRESET_ACTIVITY,
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_NAME,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_STATE_CHANGED,
    PRECISION_TENTHS,
    PRECISION_WHOLE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util.unit_conversion import TemperatureConverter

# Local imports
from .adapters.delegate import (
    get_calibration_offset,
    get_calibration_offset_step,
    get_max_calibration_offset,
    get_min_calibration_offset,
    init,
    load_adapter,
    set_temperature as adapter_set_temperature,
    set_valve as adapter_set_valve,
    write_hvac_mode,
)
from .calibration import _get_current_outdoor_temperature
from .core.clock import Clock
from .core.containers import BtConfig, BtRuntime
from .core.decide import KernelState
from .core.desired import DesiredState, HeatingBlock
from .core.fsm.airing import DEFAULT_TEMPERATURE_DROP_KELVIN, AiringClosed
from .core.fsm.anomaly import AnomalyState, visible_codes as anomaly_visible_codes
from .core.fsm.boost import (
    cap_start as boost_cap_start,
    ends_at as boost_ends_at,
    follow_preset as boost_follow_preset,
    is_over as boost_is_over,
    observe as boost_observe,
    select_preset as boost_select_preset,
)
from .core.fsm.contact_recovery import ContactRecovery, recovery_after_restart
from .core.fsm.control_mode import LADDER_TICK_S, ControlMode, start_on_rung
from .core.fsm.lifecycle import (
    startup_finished as lifecycle_startup_finished,
    stop as lifecycle_stop,
)
from .core.fsm.maintenance import (
    MaintenanceDue,
    MaintenanceIdle,
    evaluate_tick as maintenance_evaluate_tick,
    finish_run as maintenance_finish_run,
    reschedule as maintenance_reschedule,
    start_run as maintenance_start_run,
)
from .core.fsm.mode import (
    set_hvac_mode as mode_set_hvac_mode,
    set_preset as mode_set_preset,
)
from .core.fsm.night_setback import NightSetbackState
from .core.fsm.quiet_valve import DEFAULT_TOLERANCE_KELVIN
from .core.fsm.window import WindowPhase, WindowState
from .core.recorder import FlightRecorder
from .core.snapshot import WorldSnapshot, parse_preset
from .core.target_change import ChangeCause
from .core.watchdog import CONTROL_TICK_S
from .device_binding import async_bind_trv_device
from .entity import (
    RestoresLastAvailableState,
    announce_learned_state,
    announce_thermostat_renamed,
    publish_when_availability_changed,
)
from .events.airing import is_from_this_airing, step_airing
from .events.channel_reports import ChannelReports
from .events.contact import (
    CLOSED_WORDS,
    INACTIVE_WORDS,
    OPEN_WORDS,
    advance_contact_recovery,
)
from .events.control_thermostat import (
    ControlThermostatWrites,
    sync_control_thermostat,
    trigger_control_thermostat_change,
)
from .events.cooler import COOLING_MODES, trigger_cooler_change
from .events.door import door_queue, trigger_door_change
from .events.temperature import (
    EXTERNAL_TEMPERATURE_WRITE_TIMEOUT_S,
    ROOM_TEMPERATURE_EMA_TAU_S,
    _update_room_temperature_ema,
    temperature_filter_lock,
    trigger_temperature_change,
)
from .events.trv import (
    end_withdrawn_mode_on_cool_report,
    hand_over_trv,
    note_trv_report,
    trigger_trv_change,
)
from .events.window import trigger_window_change, window_queue
from .model_fixes.model_quirks import (
    highest_applied_calibration_offset,
    initial_tweak,
    is_plausible_trv_temperature,
    load_model_quirks,
    local_calibration_inverted,
    lowest_applied_calibration_offset,
    lowest_setpoint,
    offset_from_device,
    quirk_ignores_calibration_offset,
    trv_report_is_unreadable,
)
from .model_fixes.types import ExternalTemperatureQuirk, OffsetResetNotSentError
from .switch import (
    anomaly_detection_at_startup,
    restored_anomaly_suppression,
    restored_child_lock,
    restored_window_detection,
)
from .trv import Trv
from .utils.absence import (
    RoomAbsence,
    absence_to_save,
    actor_behind,
    has_presence_source,
    hold_setting,
    keep_preset_for_return,
    keep_targets_for_return,
    limit_to_return_setting,
    lower_after_boost,
    on_presence_source,
    presence_memory,
    preset_before_boost,
    restore_absence,
    saved_absence,
    step_presence,
)
from .utils.advanced_flags import advanced_flag
from .utils.anomaly_evidence import AnomalyEvidenceTracker
from .utils.anomaly_repairs import sync_anomaly_repairs_and_actions
from .utils.calibration.disturbance_forecast import HourlyForecastPoint
from .utils.calibration.pid import PIDParams, build_pid_loop_key
from .utils.clock import SystemClock, wait_for_change, wait_for_ha_timer
from .utils.command_context import CommandContexts, call_context
from .utils.const import (
    ATTR_STATE_ACTIVE_OVERRIDES,
    ATTR_STATE_AIRING,
    ATTR_STATE_AIRING_STARTED_AT,
    ATTR_STATE_ANOMALIES,
    ATTR_STATE_BATTERIES,
    ATTR_STATE_BOOST_ENDS_AT,
    ATTR_STATE_BOOST_PRESET_BEFORE,
    ATTR_STATE_BOOST_STARTED_AT,
    ATTR_STATE_BOOST_WAS_BELOW_TARGET,
    ATTR_STATE_CALL_FOR_HEAT,
    ATTR_STATE_DEGRADED_FOR_SECONDS,
    ATTR_STATE_DEVICES_RELEASED,
    ATTR_STATE_DOOR_OPEN,
    ATTR_STATE_ERRORS,
    ATTR_STATE_HEAT_LOSS,
    ATTR_STATE_HEATING_BLOCKED_BY,
    ATTR_STATE_HEATING_POWER,
    ATTR_STATE_LEARNING_PAUSED,
    ATTR_STATE_MAIN_MODE,
    ATTR_STATE_NEXT_VALVE_MAINTENANCE,
    ATTR_STATE_OFF_FROM_REPORTED_MINIMUM,
    ATTR_STATE_OFF_TEMPERATURE,
    ATTR_STATE_PRESET_COOL_TEMPERATURE,
    ATTR_STATE_PRESET_COOL_TEMPERATURES,
    ATTR_STATE_PRESET_HEAT_TEMPERATURES,
    ATTR_STATE_PRESET_TEMPERATURE,
    ATTR_STATE_REGULATION_TARGET,
    ATTR_STATE_RELEASED_TRVS,
    ATTR_STATE_ROOM_TEMPERATURE_FILTERED,
    ATTR_STATE_TARGET_OFFSET,
    ATTR_STATE_TRV_ANOMALIES,
    ATTR_STATE_TRV_ENTITIES,
    ATTR_STATE_TRV_ENTITY_IDS,
    ATTR_STATE_WINDOW_DETECTION,
    ATTR_STATE_WINDOW_OPEN,
    CONF_AIRING_TEMPERATURE_DROP,
    CONF_AVAILABILITY_GUARD,
    CONF_AVAILABILITY_GUARD_GRACE_SECONDS,
    CONF_BOOST_DURATION_MINUTES,
    CONF_CHILD_LOCK,
    CONF_CONTROL_THERMOSTAT,
    CONF_COOLER,
    CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE,
    CONF_DOOR_OFF_DELAY,
    CONF_DOOR_OFF_DELAY_AFTER,
    CONF_DOOR_SENSORS,
    CONF_FLOW_TEMPERATURE_SENSOR,
    CONF_HEAT_AUTO_SWAPPED,
    CONF_HUMIDITY_SENSOR,
    CONF_MODEL,
    CONF_NO_OFF_SYSTEM_MODE,
    CONF_OFF_TEMPERATURE,
    CONF_OUTDOOR_SENSOR,
    CONF_PERSON_DELAY_SECONDS,
    CONF_PERSONS,
    CONF_PRESENCE_SENSORS,
    CONF_PRESETS,
    CONF_ROOM_DELAY_SECONDS,
    CONF_SLEEP_VALVE_TOLERANCE,
    CONF_TARGET_TEMP_MAX,
    CONF_TARGET_TEMP_MIN,
    CONF_TARGET_TEMP_STEP,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CONF_TOLERANCE,
    CONF_WEATHER,
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
    CONF_WINDOW_SENSORS,
    DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DEFAULT_PERSON_DELAY_SECONDS,
    DEFAULT_ROOM_DELAY_SECONDS,
    DEFAULT_TARGET_TEMP,
    DEPRECATED_STATE_ATTRIBUTES,
    DOMAIN,
    MAX_AIRING_TEMPERATURE_DROP_KELVIN,
    MAX_BOOST_DURATION_MINUTES,
    MAX_SLEEP_VALVE_TOLERANCE_KELVIN,
    MIN_AIRING_TEMPERATURE_DROP_KELVIN,
    MIN_SLEEP_VALVE_TOLERANCE_KELVIN,
    SIGNAL_TARGET_CHANGED,
    SUPPORT_FLAGS,
    VERSION,
    CalibrationMode,
    CalibrationOutput,
    Override,
)
from .utils.controlling import (
    TaskManager,
    check_system_mode,
    check_target_temperature,
    compute_control_cycle,
    control_queue,
    control_trv,
    cooler_send_cache,
    publish_kernel_verdict,
    reconcile_tick,
    store_night_setback,
)
from .utils.entry_schema import (
    BtSettings,
    TrvAdvanced,
    TrvSettings,
    parse_settings,
    target_temperature_bound,
    target_temperature_step,
)
from .utils.helpers import (
    COOLER_SETPOINT_KEYS,
    SETPOINT_MATCH_TOLERANCE,
    TRV_SETPOINT_KEYS,
    CoolerSendCache,
    InboundSetpoint,
    async_fire_logbook_entry,
    async_normalize_bt_entity_ids,
    attr_to_celsius,
    configured_calibration_mode,
    configured_calibration_output,
    convert_to_float,
    device_released,
    device_setpoint_step,
    dual_role_entity_id,
    entry_settings,
    every_trv_released,
    find_battery_entity,
    get_cool_temperature_bounds,
    get_cool_temperature_range,
    get_device_model,
    get_heat_temperature_range,
    get_hvac_bt_mode,
    member_counts_as_off,
    mode_remap,
    normalize_hvac_mode,
    normalize_step,
    read_bound_celsius,
    read_setpoint_celsius,
    regulation_target,
    remote_sensing_entity,
    reported_setpoint_step_celsius,
    resolve_inbound_setpoint,
    room_mode_intent,
    round_by_step,
    state_is_live,
    target_offset_of,
)
from .utils.hvac_action import (
    HvacActionResult,
    ToleranceHysteresis,
    compute_hvac_action,
)
from .utils.migrate_v0_stores import migrate_v0_stores
from .utils.preset_manager import PresetManager
from .utils.quiet_valve import resting_commands, resting_valve_heats
from .utils.renamed_entities import apply_recorded_moves, stored_state_lock
from .utils.restore import (
    clamp_heat_loss,
    clamp_heating_power,
    mean_trv_target,
    offset_in_trv_setpoints,
    restore_boost,
    restore_cooling_target,
    restore_reported_minimum,
    restore_target_temperature,
    saved_cooling_target,
    saved_heating_target,
)
from .utils.retry import CommandCancelledError, command_cancellation_as_disconnect
from .utils.scheduler import request_control_cycle
from .utils.snapshot import compared_heat_target
from .utils.state_manager import FilterState, StateManager, ThermalStats
from .utils.target_changes import ChangeLog, attribute_changes, change_cause
from .utils.telemetry import (
    TELEMETRY_ATTRIBUTES,
    collect_balance_attrs,
    collect_cycle_telemetry,
    collect_mpc_v2_debug_attrs,
    collect_pid_debug_attrs,
    published_temperature_slope,
)
from .utils.thermal_learning import (
    HeatingCycle,
    HeatingPowerTracker,
    HeatingStats,
    HeatLossTracker,
    LossCycle,
    LossStats,
)
from .utils.valve_maintenance import (
    build_trv_snapshots,
    collect_maintenance_trvs,
    compute_next_maintenance,
    first_maintenance_due,
    restored_maintenance_due,
    run_valve_maintenance,
)
from .utils.watcher import (
    STARTUP_CRITICAL_GRACE_PERIOD,
    STARTUP_DEGRADED_GRACE_PERIOD,
    BatteryReading,
    await_critical_entities,
    await_optional_sensors,
    check_and_update_degraded_mode,
    check_critical_entities,
    get_device_errors,
    is_entity_available,
    is_trv_available,
    room_sensor_reading,
    unavailable_trvs_reportable,
)
from .utils.weather import DampedSource, check_ambient_air_temperature, check_weather
from .utils.write_log import RoomWriteLogs, log_quirk_write

_LOGGER = logging.getLogger(__name__)

# Every entity is pushed and none polls; actions are not limited per platform.
PARALLEL_UPDATES = 0


def _supersede_held_reports(
    self: BetterThermostat, *, snapshot_setpoints: bool
) -> None:
    """Discard held TRV reports superseded by a newer room command."""
    hass = getattr(self, "hass", None)
    for entity_id, trv in self.real_trvs.items():
        if device_released(self, entity_id):
            continue
        trv.forget_held_reports()
        if not snapshot_setpoints or hass is None:
            continue
        trv_state = hass.states.get(entity_id)
        if (
            not isinstance(trv_state, State)
            or trv_report_is_unreadable(self, entity_id, trv_state)
            or trv_state.state == HVACMode.OFF
        ):
            continue
        live_setpoint = read_setpoint_celsius(
            self, trv_state, TRV_SETPOINT_KEYS, "async_set_temperature()"
        )
        if live_setpoint is not None:
            trv.remember_setpoint_confirmed(live_setpoint, trv.confirmed_write_id)


def _measured_room_temperature(self: BetterThermostat) -> float | None:
    """Return the room temperature while the room sensor supplies it.

    ``None`` on the lower rungs of the ladder: ``room_temperature`` then
    holds the sensor's last reading, or since the startup the internal
    temperature of a TRV, which its radiator heats well above the room.

    The value is on the grid of :func:`compared_heat_target`, so a room at
    its target compares equal to it.
    """
    if self.kernel_state.control_mode.mode != ControlMode.OPTIMAL:
        return None
    return convert_to_float(
        self.native_current_temperature, self.device_name, "boost room temperature"
    )


def _select_preset(
    self: BetterThermostat,
    preset_mode: str,
    *,
    cause: ChangeCause,
    origin: Context | None,
    by_user: bool,
) -> None:
    """Switch the room to ``preset_mode`` and to the targets it asks for.

    A selected preset, the end of a boost and a preset the presence asks for
    all take this path, so the targets, the saved targets and the kernel's
    regions agree after each.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose preset changes.
    preset_mode : str
        The preset to switch to.
    cause : ChangeCause
        What the change is recorded as. A changed preset temperature applies
        the preset again without selecting it, so a running boost keeps its
        start.
    origin : Context | None
        The context of the call behind the change; ``None`` for a change
        that is the thermostat's own.
    by_user : bool
        Whether a call selected the preset. Only then the next writes are
        paced as the answer to a user's change, and only then the preset can
        switch on a room that a device without an off mode switched off by
        reporting its minimum.
    """
    self.bt_update_lock = True
    try:
        old_preset = self.preset_mgr.mode
        with change_cause(self, cause, origin=origin):
            new_temperature = self.preset_mgr.activate(
                preset_mode,
                current_target_temperature=self.heat_target_temperature,
                min_temp=get_heat_temperature_range(self)[0],
                max_temp=get_heat_temperature_range(self)[1],
            )
        self._advance_preset_region()

        if (
            new_temperature is None
            and preset_mode not in self.preset_mgr.available_modes
        ):
            _LOGGER.warning(
                "better_thermostat %s: Unsupported preset mode %s",
                self.device_name,
                preset_mode,
            )
            return
        if by_user:
            self.last_user_change_monotonic = self.clock.monotonic()

        # Capture the manual cooling target before a preset overwrites it, so it
        # can be preserved and restored when returning to PRESET_NONE.
        with change_cause(self, cause, origin=origin):
            previous_cooltemp = self.cool_target_temperature
            if new_temperature is not None:
                self.heat_target_temperature = self._applied_target(new_temperature)
                # A room that a device without an off mode switched off by
                # reporting its minimum heats again for a preset above that
                # minimum: on such a device the setpoint is the only way the
                # room can be switched on, and the preset names one.
                if (
                    by_user
                    and self.off_from_reported_minimum is not None
                    and self.heat_target_temperature > self.off_from_reported_minimum
                ):
                    self.bt_hvac_mode = HVACMode.HEAT
                if (
                    self.cooler_entity_id is not None
                    and preset_mode != PRESET_NONE
                    and preset_mode in self._preset_cool_temperatures
                ):
                    self.cool_target_temperature = self._applied_target(
                        self._preset_cool_temperatures[preset_mode], cooling=True
                    )
                    _LOGGER.debug(
                        "better_thermostat %s: Applied preset %s cooling temperature: %s°C",
                        self.device_name,
                        preset_mode,
                        self.cool_target_temperature,
                    )

            if (
                old_preset == PRESET_NONE
                and preset_mode != PRESET_NONE
                and self.cooler_entity_id is not None
                and self._preset_cool_temperature is None
            ):
                self._preset_cool_temperature = previous_cooltemp
            elif (
                preset_mode == PRESET_NONE
                and self.cooler_entity_id is not None
                and self._preset_cool_temperature is not None
            ):
                self.cool_target_temperature = self._bound_cool_target_to_range(
                    self._preset_cool_temperature
                )
                self._preset_cool_temperature = None

            limit_to_return_setting(self)

            # Both targets a preset change writes are re-injected rather than
            # chosen, so the pair is ordered the moment it is stored: the HVAC
            # mode can change without it being looked at again, and
            # async_set_hvac_mode does not re-enforce the ordering.
            self._enforce_cool_above_heat(regardless_of_hvac_mode=True)

        if cause is not ChangeCause.PRESET_TEMPERATURE:
            boost = boost_select_preset(
                self.kernel_state.boost,
                before=parse_preset(preset_before_boost(self, old_preset)),
                after=parse_preset(preset_mode),
                now=self.clock.utcnow(),
            )
            if boost is not None:
                boost = boost_observe(
                    boost, _measured_room_temperature(self), compared_heat_target(self)
                )
            self.kernel_state = replace(self.kernel_state, boost=boost)

        _LOGGER.debug(
            "better_thermostat %s: After preset change %s -> %s, heat_target_temperature=%s, bt_hvac_mode=%s",
            self.device_name,
            old_preset,
            preset_mode,
            self.heat_target_temperature,
            self.bt_hvac_mode,
        )

        if new_temperature is not None:
            _supersede_held_reports(self, snapshot_setpoints=True)
        self.async_write_ha_state()
        if self.in_maintenance:
            self._control_needed_after_maintenance = True
            self.command_contexts.note_origin(origin)
            return
        request_control_cycle(self, origin=origin)
    finally:
        self.bt_update_lock = False


def _maintenance_restore_confirmed(
    self: BetterThermostat,
    entity_id: str,
    restored_target: float | None,
    last_completed: float | None,
) -> bool:
    """Return whether maintenance finished restoring ``restored_target`` on the TRV."""
    if (
        restored_target is None
        or last_completed is None
        or abs(last_completed - restored_target) > SETPOINT_MATCH_TOLERANCE
    ):
        return False
    hass = getattr(self, "hass", None)
    if hass is None:
        return False
    trv_state = hass.states.get(entity_id)
    if not isinstance(trv_state, State) or trv_report_is_unreadable(
        self, entity_id, trv_state
    ):
        return False
    live_setpoint = read_setpoint_celsius(
        self, trv_state, TRV_SETPOINT_KEYS, "_run_valve_maintenance()"
    )
    return (
        live_setpoint is not None
        and abs(live_setpoint - restored_target) <= SETPOINT_MATCH_TOLERANCE
    )


# Modes in which a head's setpoint is no heating target.
_MODES_WITHOUT_A_HEATING_SETPOINT = frozenset(
    {HVACMode.COOL, HVACMode.DRY, HVACMode.FAN_ONLY}
)

# How many attempts a TRV that arrives after startup gets before a step that
# keeps failing is accepted with defaults, the way startup accepts it for the
# TRVs it has. A device that is still waking up gets two more reports to
# complete its setup; one that can never complete a step, such as a device
# without a readable offset, is driven after its third report instead of
# being set up again on every report.
LATE_TRV_INITIALIZATION_ATTEMPTS = 3

# Longest a startup waiting for its devices goes without checking again.
# A report of the room sensor or a TRV ends the wait at once; this bound
# runs the critical-entity check and catches the end of the grace window.
STARTUP_RECHECK_SECONDS = 20.0

# How often the room temperature is re-sent to TRVs that mirror it into an
# input of their own. Such a device falls back to its own sensor after a fixed
# silence, two hours on a Sonoff TRVZB, and BT's own writes are driven by
# sensor changes, which a room holding its temperature does not produce. The
# interval sits well inside the shortest fallback window rather than near it.
EXTERNAL_TEMPERATURE_KEEPALIVE_INTERVAL = timedelta(minutes=30)

# How long one TRV may occupy the serial startup sync before the loop moves
# on to the next one. The budget has to outlast the retry ladder of the write
# it wraps, because a device that is not reachable in the first seconds after
# a restart is precisely what that ladder exists for: five retries at a delay
# doubling from one second spend 31 s of backoff, or 37 s once the retry
# jitter is counted against them, and a control call settles for three more
# seconds after its writes. A shorter budget cancels the write mid-ladder and
# abandons the device with attempts still unspent. The budget stays a liveness
# guard for the loop, so a call in which several write channels each spend a
# full ladder is still cut off.
STARTUP_CONTROL_BUDGET_S = 45.0

# How long a TRV's initial tweak may take before its initialisation counts as
# failed and the startup moves on. A tweak makes several device calls in a
# row, and one that never returns would otherwise keep the entity unavailable
# until Home Assistant restarts.
INITIAL_TWEAK_BUDGET_S = 60.0

# Default temperature when no sensor data is available (last resort fallback)
DEFAULT_FALLBACK_TEMPERATURE = 20.0


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the Better Thermostat platform."""
    _LOGGER.debug("better_thermostat: async_setup_platform called (deprecated no-op)")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BetterThermostatConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Better Thermostat climate entity for a config entry."""
    settings = entry.runtime_data.settings
    if settings is None:
        settings = parse_settings(entry_settings(entry))
    _LOGGER.debug(
        "better_thermostat %s: async_setup_entry start (entry_id=%s)",
        settings[CONF_NAME],
        entry.entry_id,
    )

    name = settings[CONF_NAME]
    unit = hass.config.units.temperature_unit
    bt_entity = BetterThermostat(
        config=_configured_bt_config(settings, unit),
        trv_configs=settings[CONF_THERMOSTAT],
        min_target_temperature=_configured_temperature_bound(
            settings.get(CONF_TARGET_TEMP_MIN), name, CONF_TARGET_TEMP_MIN
        ),
        max_target_temperature=_configured_temperature_bound(
            settings.get(CONF_TARGET_TEMP_MAX), name, CONF_TARGET_TEMP_MAX
        ),
        target_temperature_step=_configured_temperature_step(
            settings.get(CONF_TARGET_TEMP_STEP), name
        ),
        enabled_presets=settings.get(CONF_PRESETS),
        unit=unit,
        unique_id=entry.entry_id,
        state_mgr=StateManager(hass, entry.entry_id),
        device_class="better_thermostat",
        state_class="better_thermostat_state",
    )
    entry.runtime_data.climate = bt_entity
    async_normalize_bt_entity_ids(hass, entry, Platform.CLIMATE)
    async_add_entities([bt_entity])
    _LOGGER.debug(
        "better_thermostat %s: async_setup_entry finished creating entity",
        settings[CONF_NAME],
    )


def _stopped_in_an_airing(saved_state: State) -> bool:
    """Return whether a contact was open or the room recovering at the last stop."""
    overrides = saved_state.attributes.get(ATTR_STATE_ACTIVE_OVERRIDES)
    return (
        saved_state.attributes.get(ATTR_STATE_WINDOW_OPEN) is True
        or saved_state.attributes.get(ATTR_STATE_DOOR_OPEN) is True
        or (
            isinstance(overrides, list)
            and Override.LEARNING_HELD_BY_AIRING.value in overrides
        )
    )


def _seed_contact_region_at_startup(
    self: BetterThermostat, entity_id: str | None, kind: str
) -> WindowState:
    """Seed a contact region (window/door) from the sensor's startup state.

    At startup, unavailable/unknown usually means the sensor has not joined
    HA yet, so the region starts closed and heating continues normally. The
    runtime handlers (events/window.py, events/door.py) treat the same
    states as closed too, logging the lost sensor so it does not go
    unnoticed.
    """
    if entity_id is None:
        return WindowState()
    self.all_entities[entity_id] = None
    state = self.hass.states.get(entity_id)

    if not state_is_live(state):
        _LOGGER.debug(
            "better_thermostat %s: %s sensor unavailable, assuming closed",
            self.device_name,
            kind,
        )
        return WindowState()

    is_open = _contact_reads_open(state)
    _LOGGER.debug(
        "better_thermostat %s: detected %s state at startup: %s",
        self.device_name,
        kind,
        "Open" if is_open else "Closed",
    )
    return WindowState(phase=WindowPhase.OPEN if is_open else WindowPhase.CLOSED)


def _contact_reads_open(state: State | None) -> bool:
    """Return whether a contact sensor's state reads as open.

    Anything but an open reading counts as closed, a sensor that is missing,
    unavailable or unknown included, so a lost sensor does not stop heating.
    """
    return state is not None and state.state in OPEN_WORDS


def _read_at_startup(self: BetterThermostat, entity_id: str) -> bool:
    """Return whether the startup takes the room's state from this device.

    A TRV released on its own is the user's, and its setpoint, mode and
    temperature say nothing about the room, as an unreachable TRV's say
    nothing. It is read once it is taken back. A room whose TRVs are all
    released has nothing else to read and starts from them, as a room
    whose devices are released does.
    """
    return entity_id not in self.released_trvs or every_trv_released(
        self, self.real_trvs
    )


def _room_sensor_reads(self: BetterThermostat) -> bool:
    """Return whether the room sensor gives a reading right now.

    The external temperature keepalive re-sends the room temperature only
    while it does; a skipped tick is logged.
    """
    sensor_entity_id = self.sensor_entity_id
    if room_sensor_reading(self, self.hass.states.get(sensor_entity_id)) is not None:
        return True
    _LOGGER.debug(
        "better_thermostat %s: external_temperature keepalive skipped (room sensor %s gives no reading)",
        self.device_name,
        sensor_entity_id,
    )
    return False


def _room_sensor_missing(sensor_state: State | None) -> bool:
    """Return whether the room sensor's state carries no reading at all."""
    return sensor_state is None or sensor_state.state in (
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
        None,
    )


def _manages_several_trvs(all_trvs: Iterable[TrvSettings]) -> bool:
    """Return whether more than one TRV is configured, so no single via device fits."""
    return sum(1 for trv in all_trvs if trv.get("trv")) > 1


def _restored_attribute(old_state: State, name: str) -> object:
    """Return an attribute of a restored state under its current or deprecated name.

    A state 1.9 wrote carries only the name in `DEPRECATED_STATE_ATTRIBUTES`.
    """
    value = old_state.attributes.get(name)
    if value is None:
        value = old_state.attributes.get(DEPRECATED_STATE_ATTRIBUTES[name])
    return value


def _seed_maintenance_schedule(self: BetterThermostat) -> list[str]:
    """Take up the valve maintenance schedule for this run.

    The schedule the restored state publishes is kept, so a restart
    does not move it; ``first_maintenance_due`` says when a new one is
    rolled instead.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose schedule is seeded.

    Returns
    -------
    list[str]
        The TRVs with valve maintenance enabled; empty when none has it
        or the options cannot be read, and the schedule is then left as
        it is.
    """
    try:
        maint_trvs = collect_maintenance_trvs(self.real_trvs)
    except Exception:
        _LOGGER.warning(
            "better_thermostat %s: could not read which TRVs have valve "
            "maintenance enabled; the maintenance tick stays off",
            self.device_name,
            exc_info=True,
        )
        return []
    if not maint_trvs:
        return []
    restored = (
        restored_maintenance_due(
            self._saved_state.attributes.get(ATTR_STATE_NEXT_VALVE_MAINTENANCE)
        )
        if self._saved_state is not None
        else None
    )
    first_due = first_maintenance_due(
        self.real_trvs, maint_trvs, restored, now=self.clock.now()
    )
    self.kernel_state = replace(
        self.kernel_state,
        maintenance=maintenance_reschedule(self.kernel_state.maintenance, first_due),
    )
    return maint_trvs


def _last_updates(
    hass: HomeAssistant, *entity_ids: str
) -> tuple[tuple[str, datetime | None], ...]:
    """Return when each entity last updated its state, None for one without.

    Parameters
    ----------
    hass : HomeAssistant
        The Home Assistant instance whose states are read.
    *entity_ids : str
        The entities to read.

    Returns
    -------
    tuple[tuple[str, datetime | None], ...]
        (entity id, last updated) per entity, in the order given.
    """
    return tuple(
        (entity_id, None if state is None else state.last_updated)
        for entity_id in entity_ids
        for state in (hass.states.get(entity_id),)
    )


def _held_back_unchanged(self: BetterThermostat, entity_id: str) -> bool:
    """Whether nothing a TRV was held back on has updated since.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat the TRV belongs to.
    entity_id : str
        The TRV.

    Returns
    -------
    bool
        True when the TRV, the offset entity that held it back and the
        TRV's remote-sensing sensor carry the states the attempt that held
        it back saw.
    """
    held_back_on = self.real_trvs[entity_id].initialization_held_back_on
    return held_back_on == _last_updates(
        self.hass, *(watched for watched, _ in held_back_on)
    )


def _look_again_once_offset_returns(
    self: BetterThermostat,
    entity_id: str,
    offset_entity: str,
    remote_sensing: str | None = None,
) -> None:
    """Look for returned TRVs once the offset entity holding one back is available.

    A TRV held back by an offset reset that could not be sent is otherwise
    looked for again only when a TRV reports, which a TRV in a room at rest
    may not do for a long while. The listener ends with the first state of
    the offset entity that is not unavailable, with the next one set up for
    the TRV, and with the thermostat. Each look counts toward the TRV's
    bound on failed attempts as a report does.

    The TRV's remote-sensing sensor is watched as well. A TRV that turns to
    a remote sensor bound to it owes no reset any more, and neither does one
    whose sensor no longer rules that out, so any state of that sensor ends
    the listener with a look, an unavailable one included.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat the TRV belongs to.
    entity_id : str
        The TRV held back.
    offset_entity : str
        The offset entity whose reset could not be sent.
    remote_sensing : str | None
        The TRV's remote-sensing sensor; None for a TRV without one.
    """
    trv = self.real_trvs[entity_id]
    watched = (
        [offset_entity] if remote_sensing is None else [offset_entity, remote_sensing]
    )
    if trv.stop_offset_return_watch is not None:
        trv.stop_offset_return_watch()

    def stop() -> None:
        if trv.stop_offset_return_watch is stop:
            trv.stop_offset_return_watch = None
            unsubscribe()

    @callback
    def _on_change(event: Event[EventStateChangedData]) -> None:
        new_state = event.data.get("new_state")
        if (
            trv.stop_offset_return_watch is not stop
            or new_state is None
            or (
                event.data["entity_id"] == offset_entity
                and new_state.state == STATE_UNAVAILABLE
            )
        ):
            return
        stop()
        if trv.awaiting_initialization and not self.is_removed:
            self._spawn_owned(
                self._initialize_arrived_trvs(),
                name=f"bt_initialize_arrived_trvs_{self.device_name}",
            )

    unsubscribe = async_track_state_change_event(self.hass, watched, _on_change)
    trv.stop_offset_return_watch = stop


async def _refresh_trv_model(self: BetterThermostat, entity_id: str) -> None:
    """Take up the model the device registry names for a TRV by now.

    The model is resolved when the entity is added, and a device whose
    integration registers it later is then known by its configured model
    or as generic. The initialisation is what derives everything the
    model's quirks decide, so the model is resolved again right before
    it. A registry that still names no model leaves the TRV on the model
    it has.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat holding the TRV.
    entity_id : str
        The TRV about to be initialised.
    """
    trv = self.real_trvs[entity_id]
    resolved_model = await get_device_model(self, entity_id, configured_model=trv.model)
    if resolved_model != trv.model:
        _LOGGER.info(
            "better_thermostat %s: device registry now names model '%s' for %s "
            "(was '%s'); loading its model quirks",
            self.device_name,
            resolved_model,
            entity_id,
            trv.model,
        )
        trv.model_quirks = await load_model_quirks(self, resolved_model, entity_id)
        trv.model = resolved_model
    # Asked once per initialisation, after the model is settled. The answer
    # may read the entity registry, so every runtime path reads it off the
    # record rather than asking the registry each cycle.
    trv.calibration_offset_ignored = quirk_ignores_calibration_offset(
        trv.model_quirks, self, entity_id
    )


def _arm_degraded_grace(self: BetterThermostat) -> datetime:
    """Arm the degraded-mode annunciation grace window once.

    Stores the deadline on the entity and mirrors it into the lifecycle
    region, so every degraded-mode check that runs while startup is still in
    progress already sees the grace window. A deadline that is already armed
    is kept unchanged.

    Returns the armed deadline.
    """
    if self._degraded_grace_until is not None:
        return self._degraded_grace_until
    grace_until = self.clock.now() + STARTUP_DEGRADED_GRACE_PERIOD
    self._degraded_grace_until = grace_until
    self.kernel_state = replace(
        self.kernel_state,
        lifecycle=replace(
            self.kernel_state.lifecycle, grace_until=self._degraded_grace_until
        ),
    )
    return grace_until


def _configured_delay(value: str | float | None, device_name: str, field: str) -> float:
    """Return a configured contact delay in seconds.

    The flows store a whole number of seconds; no delay, or one that does not
    read as a finite number, is no delay at all.
    """
    if not value:
        return 0.0
    try:
        delay = float(value)
    except ValueError:
        delay = math.nan
    if math.isfinite(delay):
        return delay
    _LOGGER.warning(
        "better_thermostat %s: invalid %s '%s', using no delay",
        device_name,
        field,
        value,
    )
    return 0.0


def _configured_availability_guard_grace(
    value: str | float | None, device_name: str
) -> float:
    """Return the configured availability guard grace period in seconds.

    An entry that carries none takes the default. One that does not read as
    a finite number, or a negative one, is logged and takes the default too.
    """
    if value is None or value == "":
        return float(DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS)
    try:
        grace = float(value)
    except ValueError:
        grace = math.nan
    if math.isfinite(grace) and grace >= 0:
        return grace
    _LOGGER.warning(
        "better_thermostat %s: invalid %s '%s', using %d seconds",
        device_name,
        CONF_AVAILABILITY_GUARD_GRACE_SECONDS,
        value,
        DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS,
    )
    return float(DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS)


def _configured_absence_delay(
    value: str | float | None, device_name: str, field: str, default: int
) -> float:
    """Return how long nobody has to be there before the room is away.

    An entry that carries no delay takes ``default``. One that does not read
    as a finite number, or a negative one, is logged and takes it too.
    """
    if value is None or value == "":
        return float(default)
    try:
        delay = float(value)
    except ValueError:
        delay = math.nan
    if math.isfinite(delay) and delay >= 0:
        return delay
    _LOGGER.warning(
        "better_thermostat %s: invalid %s '%s', using %d seconds",
        device_name,
        field,
        value,
        default,
    )
    return float(default)


def _configured_temperature_bound(
    value: str | float | None, device_name: str, field: str
) -> float | None:
    """Return a configured target temperature bound in degrees Celsius.

    ``None`` means the bound follows the controlled entities: either the entry
    carries no value for it, or it carries the one the config flow stores for a
    bound left on automatic. A value that reads as no finite number is logged
    and treated the same way.
    """
    try:
        return target_temperature_bound(value)
    except ValueError:
        _LOGGER.warning(
            "better_thermostat %s: invalid %s '%s', deriving the bound from the "
            "controlled entities instead",
            device_name,
            field,
            value,
        )
        return None


def _configured_temperature_step(
    value: str | float | None, device_name: str
) -> float | None:
    """Return the configured target temperature step in degrees Celsius.

    The step is picked from options labelled in Celsius, the unit the
    configured range is picked in, so it is read as Celsius on every system.
    ``None`` means the step is derived from the controlled entities; a value
    that reads as no finite number is logged and treated the same way.
    """
    try:
        return target_temperature_step(value)
    except ValueError:
        _LOGGER.warning(
            "better_thermostat %s: invalid %s '%s', deriving the step from the "
            "controlled entities instead",
            device_name,
            CONF_TARGET_TEMP_STEP,
            value,
        )
        return None


def _configured_off_temperature(
    value: str | float | None, device_name: str, unit: UnitOfTemperature
) -> float | None:
    """Return the configured off temperature in degrees Celsius.

    The flows store it in the system unit. No value, one that does not read
    as a number, and one outside a plausible outdoor range mean no off
    temperature; 0 is a valid one.
    """
    if value in (None, "", "None"):
        return None
    try:
        parsed_off = float(value)
    except ValueError:
        _LOGGER.warning(
            "better_thermostat %s: invalid off_temperature '%s', ignoring",
            device_name,
            value,
        )
        return None
    if not -100.0 < parsed_off < 150.0:
        _LOGGER.warning(
            "better_thermostat %s: off_temperature %.2f outside plausible range, ignoring",
            device_name,
            parsed_off,
        )
        return None
    if unit == UnitOfTemperature.FAHRENHEIT:
        return TemperatureConverter.convert(
            parsed_off, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
        )
    return parsed_off


def _configured_tolerance(
    value: str | float | None, device_name: str, unit: UnitOfTemperature
) -> float:
    """Return the configured tolerance as a Celsius delta.

    The flows store it in the system unit. No value, one that does not read
    as a finite number, and a negative one mean no tolerance.
    """
    try:
        tolerance = float(value) if value is not None else 0.0
        if not math.isfinite(tolerance):
            raise ValueError
    except ValueError:
        _LOGGER.warning(
            "better_thermostat %s: invalid tolerance '%s', falling back to 0.0",
            device_name,
            value,
        )
        return 0.0
    if unit == UnitOfTemperature.FAHRENHEIT:
        tolerance = tolerance * 5.0 / 9.0
    if tolerance < 0:
        _LOGGER.warning(
            "better_thermostat %s: negative tolerance '%s' adjusted to 0.0",
            device_name,
            tolerance,
        )
        return 0.0
    if tolerance > 10:
        _LOGGER.warning(
            "better_thermostat %s: unusually high tolerance '%s' (>10) may cause sluggish response",
            device_name,
            tolerance,
        )
    return tolerance


def _configured_airing_temperature_drop(
    value: str | float | None, device_name: str, unit: UnitOfTemperature
) -> float:
    """Return how far the room may cool during an airing, in kelvin.

    The number stores it in the system unit. No value and one that does not
    read as a finite number mean the default; any other is kept to the range
    the number offers.
    """
    if value is None:
        return DEFAULT_TEMPERATURE_DROP_KELVIN
    drop = convert_to_float(value, device_name, "_configured_airing_temperature_drop()")
    if drop is None:
        return DEFAULT_TEMPERATURE_DROP_KELVIN
    if unit == UnitOfTemperature.FAHRENHEIT:
        drop = drop * 5.0 / 9.0
    return _bound_into(
        drop, MIN_AIRING_TEMPERATURE_DROP_KELVIN, MAX_AIRING_TEMPERATURE_DROP_KELVIN
    )


def _configured_boost_duration(value: str | float | None, device_name: str) -> float:
    """Return the configured boost duration in minutes.

    No value means that a boost has no end of its own, which is 0. A value
    that does not read as a number of minutes up to a day is logged and means
    the same.
    """
    if value is None:
        return 0.0
    try:
        minutes = float(value)
    except ValueError:
        minutes = math.nan
    if 0 <= minutes <= MAX_BOOST_DURATION_MINUTES:
        return minutes
    _LOGGER.warning(
        "better_thermostat %s: invalid %s '%s', a boost lasts until it is ended",
        device_name,
        CONF_BOOST_DURATION_MINUTES,
        value,
    )
    return 0.0


def _configured_sleep_valve_tolerance(
    value: str | float | None, device_name: str, unit: UnitOfTemperature
) -> float:
    """Return how far the room may drift while the valve rests, in kelvin.

    The number stores it in the system unit. No value and one that does not
    read as a finite number mean the default. Zero and less switch the rest
    off; any other value is kept between the smallest and the widest tolerance
    a valve rests by.
    """
    if value is None:
        return DEFAULT_TOLERANCE_KELVIN
    tolerance = convert_to_float(
        value, device_name, "_configured_sleep_valve_tolerance()"
    )
    if tolerance is None:
        return DEFAULT_TOLERANCE_KELVIN
    if unit == UnitOfTemperature.FAHRENHEIT:
        tolerance = tolerance * 5.0 / 9.0
    if tolerance <= 0.0:
        return 0.0
    return _bound_into(
        tolerance, MIN_SLEEP_VALVE_TOLERANCE_KELVIN, MAX_SLEEP_VALVE_TOLERANCE_KELVIN
    )


def _configured_bt_config(settings: BtSettings, unit: UnitOfTemperature) -> BtConfig:
    """Return the static configuration of a thermostat from its settings.

    Every stored number is read here, once, into the type and unit the entity
    works in; an entity id left empty is no entity.
    """
    name = settings[CONF_NAME]
    return BtConfig(
        device_name=name,
        model=settings.get(CONF_MODEL),
        sensor_entity_id=settings[CONF_TEMPERATURE_SENSOR],
        humidity_sensor_entity_id=settings.get(CONF_HUMIDITY_SENSOR) or None,
        cooler_entity_id=settings.get(CONF_COOLER) or None,
        control_thermostat_entity_id=settings.get(CONF_CONTROL_THERMOSTAT) or None,
        window_sensor_entity_id=settings.get(CONF_WINDOW_SENSORS) or None,
        window_open_delay_seconds=_configured_delay(
            settings.get(CONF_WINDOW_OFF_DELAY), name, CONF_WINDOW_OFF_DELAY
        ),
        window_close_delay_seconds=_configured_delay(
            settings.get(CONF_WINDOW_OFF_DELAY_AFTER), name, CONF_WINDOW_OFF_DELAY_AFTER
        ),
        door_sensor_entity_id=settings.get(CONF_DOOR_SENSORS) or None,
        door_open_delay_seconds=_configured_delay(
            settings.get(CONF_DOOR_OFF_DELAY), name, CONF_DOOR_OFF_DELAY
        ),
        door_close_delay_seconds=_configured_delay(
            settings.get(CONF_DOOR_OFF_DELAY_AFTER), name, CONF_DOOR_OFF_DELAY_AFTER
        ),
        weather_entity_id=settings.get(CONF_WEATHER) or None,
        outdoor_sensor_entity_id=settings.get(CONF_OUTDOOR_SENSOR) or None,
        flow_sensor_entity_id=settings.get(CONF_FLOW_TEMPERATURE_SENSOR) or None,
        off_temperature=_configured_off_temperature(
            settings.get(CONF_OFF_TEMPERATURE), name, unit
        ),
        tolerance=_configured_tolerance(settings.get(CONF_TOLERANCE), name, unit),
        airing_temperature_drop_kelvin=_configured_airing_temperature_drop(
            settings.get(CONF_AIRING_TEMPERATURE_DROP), name, unit
        ),
        boost_duration_minutes=_configured_boost_duration(
            settings.get(CONF_BOOST_DURATION_MINUTES), name
        ),
        sleep_valve_tolerance_kelvin=_configured_sleep_valve_tolerance(
            settings.get(CONF_SLEEP_VALVE_TOLERANCE), name, unit
        ),
        availability_guard_entity_id=settings.get(CONF_AVAILABILITY_GUARD) or None,
        availability_guard_grace_seconds=_configured_availability_guard_grace(
            settings.get(CONF_AVAILABILITY_GUARD_GRACE_SECONDS), name
        ),
        distribute_valve_by_trv_temperature=settings.get(
            CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE, False
        ),
        person_entity_ids=tuple(settings.get(CONF_PERSONS) or ()),
        presence_sensor_entity_ids=tuple(settings.get(CONF_PRESENCE_SENSORS) or ()),
        person_delay_seconds=_configured_absence_delay(
            settings.get(CONF_PERSON_DELAY_SECONDS),
            name,
            CONF_PERSON_DELAY_SECONDS,
            DEFAULT_PERSON_DELAY_SECONDS,
        ),
        room_delay_seconds=_configured_absence_delay(
            settings.get(CONF_ROOM_DELAY_SECONDS),
            name,
            CONF_ROOM_DELAY_SECONDS,
            DEFAULT_ROOM_DELAY_SECONDS,
        ),
    )


def _bound_into(value: float, lower: float | None, upper: float | None) -> float:
    """Bound ``value`` into ``[lower, upper]``, each side only when it is known.

    The lower bound is applied first and the upper bound second, so an
    inverted range, which :meth:`BetterThermostat._resolve_temperature_range`
    permits, is decided by the upper bound.
    """
    if lower is not None and value < lower:
        value = lower
    if upper is not None and upper < value:
        value = upper
    return value


def _cool_target_above(
    heating_target: float, step: float | None, maximum: float | None
) -> float:
    """Return the cooling target one step above ``heating_target``.

    The step is normalised to a positive value, and the result is capped at
    the cooling range's ``maximum`` unless the heating target lies above it;
    :meth:`BetterThermostat._enforce_cool_above_heat` describes both cases.
    """
    adjusted = heating_target + normalize_step(step)
    if maximum is not None and maximum >= heating_target:
        adjusted = min(adjusted, maximum)
    return adjusted


def _target_temperature_step_celsius(
    state: State | None, device_name: str, system_unit: UnitOfTemperature
) -> float | None:
    """Read a child's own setpoint step and return it as a Celsius delta.

    ``None`` stays ``None``: a child that publishes no convertible step
    contributes nothing, which is what lets the callers tell "no child told us
    anything" apart from a step that was read off a child. The positive-step
    fallback that ``device_setpoint_step`` applies on top of the same rule is
    deliberately not applied here.
    """
    return reported_setpoint_step_celsius(
        state, device_name, system_unit, "_target_temperature_step_celsius"
    )


def unsupported_hvac_mode_error(
    bt: BetterThermostat, hvac_mode: object
) -> ServiceValidationError:
    """Build the error refusing ``hvac_mode``, naming the modes ``bt`` offers."""
    mode = hvac_mode.value if isinstance(hvac_mode, HVACMode) else hvac_mode
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="unsupported_hvac_mode",
        translation_placeholders={
            "device_name": bt.device_name,
            "mode": str(mode),
            "modes": ", ".join(bt.hvac_modes),
        },
    )


def _heating_bounds(
    self: BetterThermostat, states: list[State]
) -> tuple[list[float], list[float]]:
    """Return the lower and upper heating bounds of the heaters among ``states``.

    Every state but the cooler's is a heater's, and a device that is both
    counts as one. A TRV gives the heating range kept for it once it has
    published one while it heated: an integration may publish a range for
    off that the device does not heat in, and a heating report may leave out
    a bound the kept range still holds. Before that, and for any other
    heater, the state's bounds are read.
    """
    minimums: list[float] = []
    maxes: list[float] = []
    for s in states:
        if s.entity_id == self.cooler_entity_id and s.entity_id not in self.real_trvs:
            continue
        _low = read_bound_celsius(
            self, s, ATTR_MIN_TEMP, lower=True, context="_heating_bounds(min)"
        )
        _high = read_bound_celsius(
            self, s, ATTR_MAX_TEMP, lower=False, context="_heating_bounds(max)"
        )
        trv = self.real_trvs.get(s.entity_id)
        if trv is not None and trv.heating_range is not None:
            _low, _high = trv.heating_range
        if _low is not None:
            minimums.append(_low)
        if _high is not None:
            maxes.append(_high)
    return minimums, maxes


def _warn_if_inverted(
    self: BetterThermostat, channel: str, lower: float | None, upper: float | None
) -> None:
    """Warn when a channel's range is inverted."""
    if lower is not None and upper is not None and lower > upper:
        _LOGGER.warning(
            "better_thermostat %s: %s min temp (%.1f°) > max temp "
            "(%.1f°). This indicates non-overlapping temperature "
            "ranges between the devices of that channel, or a "
            "configured bound outside them. Please check your "
            "configuration.",
            self.device_name,
            channel,
            lower,
            upper,
        )


def _bound_heating_channel(
    self: BetterThermostat, minimums: list[float], maxes: list[float]
) -> None:
    """Set the heating range from the given bounds or the configured ones."""
    if self.configured_min_temperature is None:
        self.bt_min_temp = max(minimums) if minimums else None
    else:
        self.bt_min_temp = self.configured_min_temperature
    if self.configured_max_temperature is None:
        self.bt_max_temp = min(maxes) if maxes else None
    else:
        self.bt_max_temp = self.configured_max_temperature


class BetterThermostat(ClimateEntity, RestoresLastAvailableState):
    """Representation of a Better Thermostat device."""

    _attr_has_entity_name = True
    _attr_name = None
    # Names the catalog entry that translates the thermostat's own attributes;
    # the entity keeps the device's name.
    _attr_translation_key = "better_thermostat"
    # ``degraded_for_seconds`` counts up on every write while degraded; the
    # recorded ``control_mode`` already says when the degradation began. The
    # filtered room temperature changes with nearly every reading, and the
    # Temperature EMA sensor records its history. An attribute stays out of
    # the recorder under its deprecated name too.
    _unrecorded_attributes = (
        TELEMETRY_ATTRIBUTES
        | {
            ATTR_STATE_DEGRADED_FOR_SECONDS,
            ATTR_STATE_ROOM_TEMPERATURE_FILTERED,
            ATTR_STATE_TRV_ENTITIES,
        }
        | {
            DEPRECATED_STATE_ATTRIBUTES[name]
            for name in (TELEMETRY_ATTRIBUTES | {ATTR_STATE_ROOM_TEMPERATURE_FILTERED})
            & DEPRECATED_STATE_ATTRIBUTES.keys()
        }
    )

    async def reset_heating_power(self) -> None:
        """Reset heating power to default value."""
        self._heating_tracker.reset_power()
        self.schedule_save_state()
        self.async_write_ha_state()

    # Thermal tracker properties
    # These forward to self._heating_tracker / self._loss_tracker and provide
    # the read-only surface that the TelemetrySource protocol (utils/telemetry.py)
    # consumes, plus the values sensor.py reads through _climate_value. Keeping
    # them on the entity is what lets telemetry stay decoupled from the tracker
    # internals instead of reaching into the private trackers directly.
    # ------------------------------------------------------------------

    # -- Container bridges -----------------------------------------------
    # Flat attribute names delegating into the typed containers
    # (BtConfig is frozen: config bridges are read-only by design).

    @property
    def device_name(self) -> str:
        """Return the configured device name."""
        return self.config.device_name

    @property
    def model(self) -> str | None:
        """Return the configured model string."""
        return self.config.model

    @property
    def sensor_entity_id(self) -> str:
        """Return the room temperature sensor entity id."""
        return self.config.sensor_entity_id

    @property
    def humidity_sensor_entity_id(self) -> str | None:
        """Return the humidity sensor entity id."""
        return self.config.humidity_sensor_entity_id

    @property
    def cooler_entity_id(self) -> str | None:
        """Return the cooler entity id."""
        return self.config.cooler_entity_id

    @property
    def control_thermostat_entity_id(self) -> str | None:
        """Return the entity id of the control thermostat."""
        return self.config.control_thermostat_entity_id

    @property
    def window_sensor_entity_id(self) -> str | None:
        """Return the window sensor entity id."""
        return self.config.window_sensor_entity_id

    @property
    def window_open_delay_seconds(self) -> float:
        """Return the window-open debounce delay in seconds."""
        return self.config.window_open_delay_seconds

    @property
    def window_close_delay_seconds(self) -> float:
        """Return the window-close debounce delay in seconds."""
        return self.config.window_close_delay_seconds

    @property
    def door_sensor_entity_id(self) -> str | None:
        """Return the door sensor entity id."""
        return self.config.door_sensor_entity_id

    @property
    def door_open_delay_seconds(self) -> float:
        """Return the door-open debounce delay in seconds."""
        return self.config.door_open_delay_seconds

    @property
    def door_close_delay_seconds(self) -> float:
        """Return the door-close debounce delay in seconds."""
        return self.config.door_close_delay_seconds

    @property
    def weather_entity_id(self) -> str | None:
        """Return the weather entity id."""
        return self.config.weather_entity_id

    @property
    def outdoor_sensor_entity_id(self) -> str | None:
        """Return the outdoor sensor entity id."""
        return self.config.outdoor_sensor_entity_id

    @property
    def flow_sensor_entity_id(self) -> str | None:
        """Return the flow temperature sensor entity id."""
        return self.config.flow_sensor_entity_id

    @property
    def off_temperature(self) -> float | None:
        """Return the outdoor threshold temperature."""
        return self.config.off_temperature

    @property
    def tolerance(self) -> float:
        """Return the configured tolerance in Kelvin."""
        return self.config.tolerance

    @property
    def airing_temperature_drop_kelvin(self) -> float:
        """Return how far the room may cool before an airing is finished."""
        return self.config.airing_temperature_drop_kelvin

    @property
    def boost_duration_minutes(self) -> float:
        """Return how long a boost lasts, 0 for one without an end of its own."""
        return self.config.boost_duration_minutes

    @property
    def sleep_valve_tolerance_kelvin(self) -> float:
        """Return how far the room may drift while Sleep rests the valve, 0 for off."""
        return self.config.sleep_valve_tolerance_kelvin

    @property
    def sleep_is_quiet(self) -> bool:
        """Return whether the Sleep preset is selected and keeps the valve still.

        It says nothing about the heating: a room that sleeps with the
        heating off or a window open is to be left in peace as well.
        """
        return (
            self.preset_mgr.mode == PRESET_SLEEP
            and self.sleep_valve_tolerance_kelvin > 0
        )

    def apply_live_settings(self, settings: BtSettings) -> None:
        """Take the settings that need no reload from ``settings``.

        Each is read the way setup reads it. A changed threshold runs the
        outdoor check again, which requests a control cycle when its decision
        flips; a changed tolerance, or sleep valve tolerance while Sleep is
        selected, requests a control cycle; a changed airing
        temperature drop counts for the window that is open now; a changed
        boost duration moves the end of the running boost, which the next
        ladder tick checks. While the startup sequence runs, its own checks
        and its first cycle read the new values.

        Parameters
        ----------
        settings : BtSettings
            The entry's settings, parsed.
        """
        config = replace(
            self.config,
            off_temperature=_configured_off_temperature(
                settings.get(CONF_OFF_TEMPERATURE), self.device_name, self._unit
            ),
            tolerance=_configured_tolerance(
                settings.get(CONF_TOLERANCE), self.device_name, self._unit
            ),
            airing_temperature_drop_kelvin=_configured_airing_temperature_drop(
                settings.get(CONF_AIRING_TEMPERATURE_DROP), self.device_name, self._unit
            ),
            boost_duration_minutes=_configured_boost_duration(
                settings.get(CONF_BOOST_DURATION_MINUTES), self.device_name
            ),
            sleep_valve_tolerance_kelvin=_configured_sleep_valve_tolerance(
                settings.get(CONF_SLEEP_VALVE_TOLERANCE), self.device_name, self._unit
            ),
        )
        if config == self.config:
            return
        threshold_changed = config.off_temperature != self.config.off_temperature
        tolerance_changed = config.tolerance != self.config.tolerance or (
            config.sleep_valve_tolerance_kelvin
            != self.config.sleep_valve_tolerance_kelvin
            and self.preset_mgr.mode == PRESET_SLEEP
        )
        airing_drop_changed = (
            config.airing_temperature_drop_kelvin
            != self.config.airing_temperature_drop_kelvin
        )
        self.config = config
        self.async_write_ha_state()
        if self.startup_running:
            return
        if airing_drop_changed:
            self.observe_airing(readings_belong_together=False)
        if threshold_changed:
            self._spawn_owned(
                self._trigger_check_weather(self.clock.utcnow()),
                name=f"bt_outdoor_threshold_{self.device_name}",
            )
        if tolerance_changed and self.bt_hvac_mode != HVACMode.OFF:
            request_control_cycle(self)

    @property
    def availability_guard_entity_id(self) -> str | None:
        """Return the entity that says whether the TRVs have power."""
        return self.config.availability_guard_entity_id

    @property
    def availability_guard_grace_seconds(self) -> float:
        """Return how long a TRV may stay away after the guard turns on."""
        return self.config.availability_guard_grace_seconds

    @property
    def distribute_valve_by_trv_temperature(self) -> bool:
        """Return whether a group's valve command is split by the TRVs' readings."""
        return self.config.distribute_valve_by_trv_temperature

    @property
    def person_entity_ids(self) -> tuple[str, ...]:
        """Return the persons, trackers and guest switches of the room."""
        return self.config.person_entity_ids

    @property
    def presence_sensor_entity_ids(self) -> tuple[str, ...]:
        """Return the presence sensors of the room."""
        return self.config.presence_sensor_entity_ids

    @property
    def person_delay_seconds(self) -> float:
        """Return how long all persons have to be gone before the room is away."""
        return self.config.person_delay_seconds

    @property
    def room_delay_seconds(self) -> float:
        """Return how long the room has to be empty before it is away."""
        return self.config.room_delay_seconds

    @property
    def room_temperature(self) -> float:
        """Return the room temperature the thermostat regulates on.

        Startup sets it before it starts anything that reads it. Home
        Assistant's own reads go through ``current_temperature``, which
        answers ``None`` until then.

        Raises
        ------
        RuntimeError
            when read before startup has set it
        """
        value = self.runtime.room_temperature
        if value is None:
            raise RuntimeError(
                f"better_thermostat {self.device_name}: room temperature read "
                "before startup set it"
            )
        return value

    @room_temperature.setter
    def room_temperature(self, value: float) -> None:
        """Set the current room temperature."""
        self.runtime.room_temperature = value

    @property
    def room_temperature_filtered(self) -> float | None:
        """Return the EMA-filtered room temperature."""
        return self.runtime.room_temperature_filtered

    @room_temperature_filtered.setter
    def room_temperature_filtered(self, value: float | None) -> None:
        """Set the EMA-filtered room temperature."""
        self.runtime.room_temperature_filtered = value

    @property
    def room_temperature_ema(self) -> float | None:
        """Return the raw external temperature EMA."""
        return self.runtime.room_temperature_ema

    @room_temperature_ema.setter
    def room_temperature_ema(self, value: float | None) -> None:
        """Set the raw external temperature EMA."""
        self.runtime.room_temperature_ema = value

    @property
    def temperature_slope(self) -> float | None:
        """Return the temperature slope in K/min."""
        return self.runtime.temperature_slope

    @temperature_slope.setter
    def temperature_slope(self, value: float | None) -> None:
        """Set the temperature slope in K/min."""
        self.runtime.temperature_slope = value

    @property
    def window_open(self) -> bool:
        """Return the committed window-open state (window region)."""
        return self.kernel_state.window.effective_open

    @property
    def door_open(self) -> bool:
        """Return the committed door-open state (door region)."""
        return self.kernel_state.door.effective_open

    @property
    def call_for_heat(self) -> bool:
        """Return whether the room currently demands heat."""
        return self.runtime.call_for_heat

    @call_for_heat.setter
    def call_for_heat(self, value: bool) -> None:
        """Set whether the room currently demands heat."""
        self.runtime.call_for_heat = value

    @property
    def ignore_states(self) -> bool:
        """Return the control queue's reentrancy guard."""
        return self.runtime.ignore_states

    @ignore_states.setter
    def ignore_states(self, value: bool) -> None:
        """Set the control queue's reentrancy guard and wake a held loop."""
        self.runtime.ignore_states = value
        self.control_hold_changed.set()

    @property
    def kernel_state(self) -> KernelState:
        """Return the kernel's regions: lifecycle, maintenance, control mode."""
        return self._kernel_state

    @kernel_state.setter
    def kernel_state(self, value: KernelState) -> None:
        """Replace the kernel's regions and wake a held control loop.

        Startup and valve maintenance hold the control loop through these
        regions, so every replacement may have lifted a hold.
        """
        self._kernel_state = value
        self.control_hold_changed.set()

    @property
    def in_maintenance(self) -> bool:
        """Return whether valve maintenance pre-empts control.

        Derived from the maintenance region; a stale RUNNING phase stops
        blocking (liveness invariant).
        """
        return self.kernel_state.maintenance.is_blocking(self.clock.monotonic())

    @property
    def startup_running(self) -> bool:
        """Return whether the startup sequence is running (lifecycle region)."""
        return self.kernel_state.lifecycle.startup_running

    @property
    def degraded_mode(self) -> bool:
        """Return the degraded-mode annunciation (control-mode region)."""
        return self.kernel_state.control_mode.degraded

    @property
    def heat_target_temperature(self) -> float:
        """Return the BT-internal target temperature."""
        return self.runtime.heat_target_temperature

    @heat_target_temperature.setter
    def heat_target_temperature(self, value: float) -> None:
        """Set the BT-internal target temperature."""
        self.runtime.heat_target_temperature = value

    @property
    def cool_target_temperature(self) -> float | None:
        """Return the BT-internal cooling target temperature."""
        return self.runtime.cool_target_temperature

    @cool_target_temperature.setter
    def cool_target_temperature(self, value: float | None) -> None:
        """Set the BT-internal cooling target temperature."""
        self.runtime.cool_target_temperature = value

    @property
    def heating_power(self) -> float:
        """Return the current heating power in °C/min."""
        return self._heating_tracker.heating_power

    @heating_power.setter
    def heating_power(self, value: float) -> None:
        self._heating_tracker.heating_power = value

    @property
    def heating_power_normalized(self) -> float | None:
        """Return the normalized heating power."""
        return self._heating_tracker.normalized_power

    @heating_power_normalized.setter
    def heating_power_normalized(self, value: float | None) -> None:
        self._heating_tracker.normalized_power = value

    @property
    def last_heating_power_stats(self) -> deque[HeatingStats]:
        """Return recent heating power statistics."""
        return self._heating_tracker.stats

    @property
    def heating_cycles(self) -> deque[HeatingCycle]:
        """Return recorded heating cycles."""
        return self._heating_tracker.cycles

    @property
    def heat_loss_rate(self) -> float:
        """Return the current heat loss rate in °C/min."""
        return self._loss_tracker.heat_loss_rate

    @heat_loss_rate.setter
    def heat_loss_rate(self, value: float) -> None:
        self._loss_tracker.heat_loss_rate = value

    @property
    def cooling_time_constant_minutes(self) -> float | None:
        """Return how long the room takes to follow the outdoors, in minutes.

        ``None`` until an idle cooling cycle with a known outdoor
        temperature has taught it.
        """
        return self._loss_tracker.cooling_time_constant_minutes

    @cooling_time_constant_minutes.setter
    def cooling_time_constant_minutes(self, value: float | None) -> None:
        self._loss_tracker.cooling_time_constant_minutes = value

    @property
    def last_heat_loss_stats(self) -> deque[LossStats]:
        """Return recent heat loss statistics."""
        return self._loss_tracker.stats

    @property
    def loss_cycles(self) -> deque[LossCycle]:
        """Return recorded heat loss cycles."""
        return self._loss_tracker.cycles

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device info."""
        info = DeviceInfo(
            identifiers={(DOMAIN, self.unique_id)},
            name=self.device_name,
            manufacturer="Better Thermostat",
            model=self.model,
            sw_version=VERSION,
        )
        if _manages_several_trvs(self.all_trvs):
            info.via_device_id = None
        elif (via_device_id := self._main_trv_device_id()) is not None:
            info.via_device_id = via_device_id
        return info

    def _main_trv_device_id(self) -> str | None:
        """Return the registry id of the main TRV's device, if it can be a via device."""
        if not self.hass or not self.all_trvs:
            return None
        main_trv_id = self.all_trvs[0].get("trv")
        if not main_trv_id:
            return None
        trv_ent = er.async_get(self.hass).async_get(main_trv_id)
        if not trv_ent or not trv_ent.device_id:
            return None
        # Only a real device can be a via device: the registry rejects a
        # child device, and a composite id stands for a set of devices, not one.
        trv_dev = dr.async_get(self.hass).async_get(
            trv_ent.device_id,
            include_child_devices=False,
            include_composite_devices=False,
        )
        # The registry refuses a device as its own via device, which is what a
        # TRV entity sitting on this very BT device would ask for.
        if trv_dev is None or (DOMAIN, self.unique_id) in trv_dev.identifiers:
            return None
        return trv_dev.id

    def __init__(
        self,
        *,
        config: BtConfig,
        trv_configs: list[TrvSettings],
        min_target_temperature: float | None,
        max_target_temperature: float | None,
        target_temperature_step: float | None,
        enabled_presets: list[str] | None,
        unit: UnitOfTemperature,
        unique_id: str,
        state_mgr: StateManager,
        device_class: str | None,
        state_class: str | None,
    ) -> None:
        """Initialize the thermostat.

        Parameters
        ----------
        config : BtConfig
            Static configuration, read from the entry's settings.
        trv_configs : list[TrvSettings]
            TRV configuration entries controlled by this thermostat.
        min_target_temperature : float | None
            Lower bound of the target temperature range in degrees Celsius,
            or None to derive it from the controlled entities.
        max_target_temperature : float | None
            Upper bound of the target temperature range in degrees Celsius,
            or None to derive it from the controlled entities.
        target_temperature_step : float | None
            Step size for target temperature adjustments in degrees Celsius,
            or None to derive it from the controlled entities.
        enabled_presets : list[str] | None
            Presets enabled for this thermostat, or None for the defaults.
        unit : UnitOfTemperature
            Temperature unit of the Home Assistant system.
        unique_id : str
            Unique id of the config entry.
        state_mgr : StateManager
            Persistence of the entry's learned state; the entity loads it
            when it is added.
        device_class : str | None
            Device class of the climate entity.
        state_class : str | None
            State class of the climate entity.
        """
        self.real_trvs: dict[str, Trv] = {}
        self.entity_ids: list[str] = []
        self.all_trvs: list[TrvSettings] = trv_configs
        # Static configuration and live runtime values each get a container;
        # the flat attribute names delegate into them via properties.
        # apply_live_settings replaces the configuration as a whole.
        self.config = config
        self.runtime = BtRuntime(heat_target_temperature=DEFAULT_TARGET_TEMP)
        self.target_offset = 0.0
        self._unique_id = unique_id
        self._unit: UnitOfTemperature = unit
        self._device_class = device_class
        self._state_class = state_class
        self._hvac_list = [HVACMode.HEAT, HVACMode.OFF]
        self.map_on_hvac_mode = HVACMode.HEAT
        self.clock: Clock = SystemClock()
        self.control_hold_changed = asyncio.Event()
        self.kernel_state = KernelState(
            maintenance=MaintenanceIdle(
                next_due=self.clock.now() + timedelta(hours=randint(1, 24 * 5))
            )
        )
        # The contact state the window and door settle workers last
        # announced, keyed by contact kind.
        self.announced_contact_open: dict[str, bool] = {}
        self.contact_recovery = ContactRecovery()
        self.flight_recorder = FlightRecorder()
        self.anomaly_evidence = AnomalyEvidenceTracker()
        self._anomaly_followup_due: float | None = None
        self._anomaly_followup_task: asyncio.Task[None] | None = None
        self._current_humidity: float | None = None
        # A configured bound overrides what the controlled entities report, so
        # it is kept apart from the resolved ``bt_min_temp`` / ``bt_max_temp``.
        self.configured_min_temperature: float | None = min_target_temperature
        self.configured_max_temperature: float | None = max_target_temperature
        self.bt_target_temperature_step: float | None = target_temperature_step
        # ``bt_target_temperature_step`` also absorbs the step derived from the child
        # entities, so the explicitly configured value is kept apart: it is the
        # only step that may coarsen a device's own grid.
        self._configured_temperature_step: float | None = target_temperature_step
        # ``bt_min_temp`` / ``bt_max_temp`` bound the heating channel, and the
        # only channel of a thermostat without a cooler. With a cooler the
        # cooling channel is held to the cooler's own range instead; a bound it
        # has not resolved falls back to the heating one.
        self.bt_min_temp: float | None = DEFAULT_MIN_TEMP
        self.bt_max_temp: float | None = DEFAULT_MAX_TEMP
        self.cool_min_temperature: float | None = None
        self.cool_max_temperature: float | None = None
        self.cool_target_temperature = None
        # Per-channel cooler send bookkeeping: the last successfully sent
        # command, the settled reading of each written channel, the mode the
        # last cycle decided on, and each channel's run of consecutive send
        # failures. Every reader reaches it through ``cooler_send_cache()``.
        self._cooler_last_sent: CoolerSendCache = {}
        # The state saved before the last stop, read when the entity is added.
        self._saved_state: State | None = None
        self._support_flags = SUPPORT_FLAGS | ClimateEntityFeature.PRESET_MODE
        # The room's intent, not a device spelling: HEAT means "on" in every
        # room, with or without a cooler. room_mode_intent() maps every mode
        # the room is switched into onto it; get_hvac_bt_mode() publishes it
        # and mode_remap() spells it for each device.
        self._bt_hvac_mode: HVACMode | None = None
        # The minimum setpoint in °C a device without an off mode reported that
        # switched the room off, while the room is off for that report alone;
        # ``None`` otherwise. Any other change of the room's mode clears it.
        self.off_from_reported_minimum: float | None = None
        self.call_for_heat = True
        # The user has handed the room's devices over: Better Thermostat
        # writes nothing to them, takes over nothing they report and learns
        # nothing until they are taken back.
        self.devices_released = False
        # The TRVs the user has released one by one, by entity id. Each is
        # left alone like an unreachable TRV while the others are controlled.
        self.released_trvs: set[str] = set()
        # The block the kernel named in its latest decision, published as
        # ``heating_blocked_by``. The thermostat is unavailable until the
        # first decision at the end of the startup sets it.
        self.heating_blocked_by: HeatingBlock | None = None
        self.ignore_states = False
        self.version = VERSION
        # Monotonic time of the user's last change of the room target or mode.
        self.last_user_change_monotonic: float | None = None
        self.control_thermostat_writes = ControlThermostatWrites()
        self.last_external_sensor_change: datetime = self.clock.now() - timedelta(
            hours=2
        )
        self._temperature_lock = asyncio.Lock()
        # Monotonic time the control cycle now running began, for the control
        # watchdog; None between cycles and once an overrun has been reported.
        self.control_cycle_started_monotonic: float | None = None
        # The control cycle whose decision the TRVs are being driven by; a
        # group controller steps once per cycle and hands every TRV of the
        # group the command of that step.
        self.dispatched_control_cycle: tuple[WorldSnapshot, DesiredState] | None = None
        self.bt_update_lock = False
        self.absence = RoomAbsence()
        if enabled_presets is not None:
            self.preset_mgr = PresetManager(enabled_presets=enabled_presets)
        else:
            self.preset_mgr = PresetManager()
        self._preset_cool_temperatures = {
            PRESET_NONE: 24.0,
            PRESET_AWAY: 28.0,
            PRESET_BOOST: 28.0,
            PRESET_COMFORT: 24.0,
            PRESET_ECO: 27.0,
            PRESET_HOME: 24.0,
            PRESET_SLEEP: 22.0,
            PRESET_ACTIVITY: 23.0,
        }
        # The cooling target saved before entering a preset.
        self._preset_cool_temperature: float | None = None
        # Config entry id (same as unique id passed in) used for durable persistence beyond RestoreEntity
        self._config_entry_id = self._unique_id
        self.damped_outdoor_temperature: float | None = None
        self.last_main_hvac_mode: HVACMode | None = None
        self._last_call_for_heat: bool | None = None
        self.weather_verdict_missing_since: float | None = None
        self.weather_fallback_active = False
        self.outdoor_source = DampedSource()
        self.weather_source = DampedSource()
        self.damped_weather_temperature: float | None = None
        self.forecast_temperature: float | None = None
        # Hourly cloud/condition forecast, cached hourly by weather.py for
        # the predictive disturbance horizon. ``None`` while unavailable.
        self.hourly_forecast: tuple[HourlyForecastPoint, ...] | None = None
        self._available = False
        self.context: Context | None = None
        self.command_contexts = CommandContexts()
        self.target_changes = ChangeLog()
        self.write_logs = RoomWriteLogs()
        self.attr_hvac_action: HVACAction | None = None
        self.old_attr_hvac_action: HVACAction | None = None
        self._hysteresis = ToleranceHysteresis()
        # Thermal learning trackers (state machines for heating power / heat loss)
        # Must be initialised before property-based assignments below.
        self._heating_tracker = HeatingPowerTracker()
        self._loss_tracker = HeatLossTracker()
        # Heat loss tracking (idle cooling rate)
        self.heat_loss_rate = 0.01
        # Set by the "Pause learning" switch and published as an attribute.
        self.learning_paused = False
        # What every learner reads through its inputs: while it is set they
        # hold what they learned and regulation carries on with the values
        # held. It turns on with the pause or the release of the devices and
        # off at the end of the first control cycle after both have ended, so
        # no learning interval spans either.
        self.learning_held = False
        # Counts every change of the pause and of the release. A control cycle
        # ends the hold only if neither changed while it ran: a cycle whose
        # learners ran before the change has not held after it.
        self.learning_pause_changes = 0
        self._async_unsub_state_changed: CALLBACK_TYPE | None = None
        # Every configured entity, each once, in the order it was registered;
        # the battery scan visits them in that order.
        self.all_entities: dict[str, None] = {}
        self.devices_states: dict[str, BatteryReading] = {}
        # Monotonic time per entity before which its battery entity, having
        # reported no level, is not read again.
        self._next_battery_read: dict[str, float] = {}
        self.devices_errors: list[str] = []
        # Degraded mode: thermostat continues operating with some sensors unavailable
        self.unavailable_sensors: list[str] = []
        # Startup grace period suppresses the degraded-mode WARNING and the HA
        # repair issue while slow integrations finish initializing.
        self._degraded_grace_until: datetime | None = None
        self._degraded_warning_emitted: bool = False
        # Startup grace period before an unavailable TRV raises a
        # ``missing_entity`` repair; armed when startup begins. Until then it
        # is an instant every clock has passed.
        self._critical_grace_until: datetime = datetime.min.replace(tzinfo=UTC)
        self.control_queue_task: asyncio.Queue[BetterThermostat] = asyncio.Queue(
            maxsize=1
        )
        if self.window_sensor_entity_id is not None:
            self.window_queue_task: asyncio.Queue[bool] = asyncio.Queue(maxsize=1)
        if self.door_sensor_entity_id is not None:
            self.door_queue_task: asyncio.Queue[bool] = asyncio.Queue(maxsize=1)
        self._control_task: asyncio.Task[None] | None = None
        self._window_task: asyncio.Task[None] | None = None
        self._door_task: asyncio.Task[None] | None = None
        self._owned_tasks: set[asyncio.Task[object]] = set()
        # Owner of the background tasks the control loop spawns. It is bound
        # to Home Assistant when the entity is added, before anything can
        # schedule a task on it.
        self.task_manager = TaskManager()
        self._final_flush_task: asyncio.Task[None] | None = None
        # TRVs startup went ahead without whose initialisation is running now.
        self._trvs_initializing: set[str] = set()
        self.is_removed = False
        # Valve maintenance control
        # If control actions are requested during valve maintenance, defer them and
        # trigger one control cycle once maintenance finishes.
        self._control_needed_after_maintenance = False
        # Balance / Hydraulic: temperature trend (K/min)
        self.temperature_slope = None
        # External temperature filter (anti-jitter for controllers like MPC)
        # 900s = 15min, 1800s = 30min
        self.room_temperature_ema_tau_seconds = ROOM_TEMPERATURE_EMA_TAU_S
        self.room_temperature_ema = None
        self._room_temperature_ema_monotonic: float | None = None
        self.room_temperature_filtered = None
        # Unified state persistence (replaces per-controller stores). It holds
        # the stored state, and the entity saves through it, once
        # ``state_loaded`` is set: after the load, and only for an entity that
        # was not removed meanwhile.
        self.state_mgr = state_mgr
        self.state_loaded = False

        self._slope_periodic_last_ts: float | None = None

        # Anti-flicker state; the timer applies a pending reading later, at
        # the end of a plateau or of the debounce interval.
        self.plateau_timer_cancel: CALLBACK_TYPE | None = None
        # Created on first use by ``outdoor_check_lock`` and
        # ``temperature_filter_lock``.
        self._outdoor_check_lock: asyncio.Lock | None = None
        self._temperature_filter_lock: asyncio.Lock | None = None
        self.last_change_direction = 0
        self.prev_stable_temperature: float | None = None
        self.accum_delta = 0.0
        self.accum_dir = 0
        self.pending_temperature: float | None = None
        self.pending_since: datetime | None = None

    def _spawn_owned[T](
        self, coro: Coroutine[Any, Any, T], *, name: str
    ) -> asyncio.Task[T] | None:
        """Start a background task that ends when this entity is removed.

        Home Assistant cancels background tasks at core shutdown, not when a
        single entity goes away, so an untracked task outlives the thermostat
        that started it. Several of them write to TRVs, which then follow a
        thermostat that no longer exists. Keeping the handle lets
        ``async_will_remove_from_hass`` stop the task, and the done callback
        drops finished tasks so the set stays the size of the work in flight.

        Parameters
        ----------
        coro : Coroutine
            The coroutine to run in the background.
        name : str
            The name Home Assistant labels the task with.

        A removed entity starts nothing. ``async_will_remove_from_hass`` takes
        one snapshot of ``_owned_tasks`` and cancels what is in it; a task
        started afterwards is not in that snapshot and would keep writing to
        TRVs. Callers reach here after awaiting, so their own removal checks
        can be stale by the time they spawn, and the check belongs here.

        Returns
        -------
        asyncio.Task or None
            The started task, or ``None`` when the entity is already removed.
        """
        if self.is_removed:
            coro.close()
            return None
        task = self.hass.async_create_background_task(coro, name=name)
        self._owned_tasks.add(task)
        task.add_done_callback(self._owned_tasks.discard)
        return task

    @callback
    def _start_owned_timer_work(
        self,
        coro_fn: Callable[[datetime], Coroutine[Any, Any, None]],
        name: str,
        now: datetime,
    ) -> None:
        """Run one firing of a periodic timer as work this entity owns.

        Handing an async callback to ``async_track_time_interval`` lets Home
        Assistant run it in a task of its own. Unsubscribing the timer on
        removal ends the next firing, not the one already running, and these
        callbacks write setpoints, calibration offsets and the external
        temperature. Spawning each firing through ``_spawn_owned`` puts it in
        the set the removal cancels.

        Registrations bind the first two parameters with ``partial``, which
        Home Assistant unwraps when it classifies the job.

        Parameters
        ----------
        coro_fn : collections.abc.Callable
            The coroutine function this timer runs.
        name : str
            Task name prefix; the device name is appended.
        now : datetime.datetime
            The firing time Home Assistant passes in.
        """
        self._spawn_owned(coro_fn(now), name=f"{name}_{self.device_name}")

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added.

        Returns
        -------
        None
        """
        self.task_manager.hass = self.hass

        # Home Assistant writes its restore cache once it has started and
        # drops the saved state of every entity that already publishes one,
        # so the saved state is read now and not in the startup, which waits
        # until Home Assistant has started.
        self._saved_state = await self.async_get_last_available_state()
        # The release is read here, before the startup that would otherwise
        # initialise the devices and write to them.
        self.devices_released = (
            self._saved_state is not None
            and self._saved_state.attributes.get(ATTR_STATE_DEVICES_RELEASED) is True
        )
        self.released_trvs = self._restored_released_trvs()
        # The pause belongs to the "Pause learning" switch, whose platform is
        # set up after climate, so it comes back from the thermostat's own
        # state. It is read here, before the switch exists and before the
        # startup waits for its devices, so a switch command during that wait
        # is not overwritten and no control cycle learns before it.
        if self._saved_state is not None:
            self.learning_paused = (
                self._saved_state.attributes.get(ATTR_STATE_LEARNING_PAUSED) is True
            )
            self.learning_held = (
                self.learning_paused
                or self.devices_released
                or bool(self.released_trvs)
            )
            if self.has_contact_sensor and _stopped_in_an_airing(self._saved_state):
                self.contact_recovery = recovery_after_restart(self.clock.monotonic())
        # The window detection switch is set up after the thermostat, and
        # control must not run on the default before it restores.
        if self.has_contact_sensor and (
            restored_window_detection(self.hass, self.unique_id) is False
        ):
            self.kernel_state = replace(self.kernel_state, window_detection=False)
        self.kernel_state = replace(
            self.kernel_state,
            anomaly_detection=anomaly_detection_at_startup(self.hass, self.unique_id),
        )
        restored_suppression = restored_anomaly_suppression(self.hass, self.unique_id)
        if restored_suppression is not None:
            self.kernel_state = replace(
                self.kernel_state, anomaly_suppression=restored_suppression
            )

        self._control_task = self.hass.async_create_background_task(
            control_queue(self), name=f"bt_control_queue_{self.device_name}"
        )
        if self.window_sensor_entity_id is not None:
            self._window_task = self.hass.async_create_background_task(
                window_queue(self), name=f"bt_window_queue_{self.device_name}"
            )
        if self.door_sensor_entity_id is not None:
            self._door_task = self.hass.async_create_background_task(
                door_queue(self), name=f"bt_door_queue_{self.device_name}"
            )

        if self.cooler_entity_id is not None:
            self._hvac_list.remove(HVACMode.HEAT)
            self._hvac_list.append(HVACMode.HEAT_COOL)
            self.map_on_hvac_mode = HVACMode.HEAT_COOL

        self.entity_ids = [
            entity for trv in self.all_trvs if (entity := trv["trv"]) is not None
        ]

        for trv in self.all_trvs:
            _advanced: TrvAdvanced = trv.get("advanced", {})
            # A stored entry can enable setpoint-based OFF for a RAMSES zone.
            # RAMSES has its own OFF command, so OFF is never simulated with HEAT.
            # Its adapter heats in HEAT and refuses AUTO, so the two are never
            # swapped either.
            if trv["integration"] == "ramses_cc":
                _advanced = _advanced.copy()
                _advanced[CONF_NO_OFF_SYSTEM_MODE] = False
                _advanced[CONF_HEAT_AUTO_SWAPPED] = False
            _adapter = await load_adapter(self, trv["integration"], trv["trv"])
            # The device registry names the model the quirks are loaded for;
            # the model configured for this TRV stands in when it names none.
            resolved_model = await get_device_model(
                self, trv["trv"], configured_model=trv.get("model")
            )
            if resolved_model != trv.get("model"):
                _LOGGER.info(
                    "better_thermostat %s: detected model '%s' for %s (was '%s' in config), using detected model",
                    self.device_name,
                    resolved_model,
                    trv["trv"],
                    trv.get("model"),
                )
            _LOGGER.debug(
                "better_thermostat %s: loading model quirks: model='%s' trv='%s'",
                self.device_name,
                resolved_model,
                trv.get("trv"),
            )
            _model_quirks = await load_model_quirks(self, resolved_model, trv["trv"])
            self.real_trvs[trv["trv"]] = Trv(
                entity_id=trv["trv"],
                integration=trv["integration"],
                calibration=configured_calibration_output(_advanced),
                adapter=_adapter,
                model_quirks=_model_quirks,
                # Answered here so the record never holds an unasked default;
                # _refresh_trv_model asks again once the model is settled.
                calibration_offset_ignored=quirk_ignores_calibration_offset(
                    _model_quirks, self, trv["trv"]
                ),
                model=resolved_model,
                # A copy: settings changed at runtime, such as the child-lock
                # switch, must not rewrite the settings the entry was set up
                # with.
                advanced=_advanced.copy(),
                write_log=self.write_logs.log_of(trv["trv"]),
            )
            channel_reports = ChannelReports(self, self.real_trvs[trv["trv"]])
            self.async_on_remove(channel_reports.stop)
            # The child lock the startup sends the TRV is the one its switch
            # restores to, so the device is not set to the option first.
            child_lock = restored_child_lock(
                self.hass,
                self.unique_id,
                trv["trv"],
                advanced_flag(_advanced, CONF_CHILD_LOCK),
            )
            if child_lock is not None:
                self.real_trvs[trv["trv"]].advanced[CONF_CHILD_LOCK] = child_lock

        def on_remove() -> None:
            self.is_removed = True
            self.kernel_state = replace(
                self.kernel_state, lifecycle=lifecycle_stop(self.kernel_state.lifecycle)
            )
            # flush() saves immediately; the Store cancels its own
            # pending delayed write when async_save runs.
            # This is the last write of the removal itself, so it is deliberately
            # not one of the entity's owned tasks: cancelling it would drop the
            # state the next start reads back. async_will_remove_from_hass
            # awaits it instead, so the unload, and a removal that deletes the
            # stores after it, follow the write.
            if self.state_loaded:
                self.state_mgr.close()
                try:
                    self._record_runtime_to_state()
                    self._final_flush_task = self.hass.async_create_background_task(
                        self.state_mgr.flush(),
                        name=f"bt_state_flush_{self.device_name}",
                    )
                except RuntimeError:
                    pass

        self.async_on_remove(on_remove)

        async def _save_held_back_state(_event: Event) -> None:
            # A delayed save is flushed by the Store itself. One held back for
            # a copy of the stored payload is taken here: in the final write
            # the Store writes at once, so the copy is confirmed before the
            # state replaces the payload.
            if self.state_loaded and self.state_mgr.copy_pending:
                self._record_runtime_to_state()
                await self.state_mgr.flush()

        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_HOMEASSISTANT_FINAL_WRITE, _save_held_back_state
            )
        )

        await super().async_added_to_hass()

        _LOGGER.info(
            "better_thermostat %s: Waiting for entity to be ready...", self.device_name
        )

        # Unified state persistence. The stored state is read under the
        # entry's lock, and ``state_loaded`` is set only once the renames
        # recorded meanwhile are applied: a rename either finds the state in
        # memory here or leaves the move for this load.
        state_mgr = self.state_mgr
        async with stored_state_lock(self.hass, self._config_entry_id):
            try:
                await state_mgr.load()
                await migrate_v0_stores(
                    self.hass,
                    state_mgr,
                    entity_prefix=f"{self._unique_id}:",
                    config_entry_id=self._config_entry_id,
                )
            except (FileNotFoundError, PermissionError, RuntimeError) as e:
                _LOGGER.debug(
                    "better_thermostat %s: state storage init/load failed: %s",
                    self.device_name,
                    e,
                )
            if self.is_removed:
                # No final save follows; the recorded moves are left for the
                # next load.
                state_mgr.close()
            else:
                moved_to = apply_recorded_moves(
                    self.hass, self._config_entry_id, state_mgr
                )
                state_mgr.forget_thermostats_except([*self.entity_ids, *moved_to])
                self.state_loaded = True
        self._hydrate_thermal_from_state()
        restore_absence(
            self,
            self.saved_extra("absence"),
            None
            if self._saved_state is None
            else self._saved_state.attributes.get(ATTR_PRESET_MODE),
            state_mgr.presence,
        )
        self._restore_night_setback()
        self._restore_heating_shortfall()
        await self.write_logs.load(self.hass, self._config_entry_id)

        @callback
        def _async_startup(*_: object) -> None:
            """Init on startup.

            Parameters
            ----------
            _ :
                    All parameters are piped.
            """
            self.context = self.command_contexts.open()
            self._spawn_owned(
                self.startup(), name=f"better_thermostat_startup_{self.device_name}"
            )

        # Run after Home Assistant has finished starting (CoreState.running),
        # so dependent integrations like ZHA / MQTT have published their
        # entities and are ready to accept service calls. Runs immediately
        # if BT is added after HA is already up.
        self.async_on_remove(async_at_started(self.hass, _async_startup))

    async def _trigger_check_weather(self, event: datetime | None = None) -> None:
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        await check_weather(self)
        if self._last_call_for_heat != self.call_for_heat:
            self._last_call_for_heat = self.call_for_heat
            await self.async_update_ha_state(force_refresh=True)
            self.async_write_ha_state()
            if event is not None:
                request_control_cycle(self)

    async def _availability_tick(self, event: datetime | None = None) -> None:
        """Step the presence, end a boost that is over, advance the ladder.

        Runs every ``LADDER_TICK_S`` in every configuration. The ladder
        commits a downgrade after a 120-second debounce and an upgrade after
        300 seconds of stability, and the evaluation that commits has to come
        after the window has elapsed. The event handlers evaluate it too, but
        the case it exists for is a sensor that stopped reporting, and such a
        sensor produces no events.

        The presence and the boost are checked here because their times run
        out without an event. The presence goes first: an absence that starts
        or ends decides what the end of a boost returns to.

        It queues no control cycle and writes to no device; a change of the
        presence, the end of a boost and a committed rung request their own
        cycle. The recompute lives in ``_trigger_time`` and stays gated on the
        calibration mode.

        An airing that ends by time or by humidity ends here too. Nothing
        reports when the time is up, and a report of the humidity waits here
        for the one of the temperature.
        """
        step_presence(self)
        self.end_boost_when_over()
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        self.observe_airing()

    def observe_airing(
        self,
        *,
        window_open: bool | None = None,
        room_report: State | None = None,
        readings_belong_together: bool = True,
    ) -> None:
        """Step the airing on the readings of now and publish a change of phase.

        Parameters
        ----------
        window_open : bool or None
            The reading of the window contact when the contact reported, None
            for every other observation.
        room_report : State or None
            The state the room sensor reported when that report is the
            occasion, None for every other observation.
        readings_belong_together : bool
            False when the temperature and the humidity may be from different
            moments.
        """
        if step_airing(
            self,
            window_open=window_open,
            room_report=room_report,
            readings_belong_together=readings_belong_together,
        ):
            self.async_write_ha_state()

    def observe_airing_on_room_report(self, report: State | None) -> None:
        """Judge the temperature drop on the reading a room sensor report carries.

        A newer report may have arrived while the thermostat handled this one,
        so the report's own reading counts and not the sensor's state of now.
        """
        if report is not None and is_from_this_airing(self, report):
            self.observe_airing(room_report=report, readings_belong_together=False)

    async def _trigger_time(self, event: datetime | None = None) -> None:
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        if self.in_maintenance:
            _LOGGER.debug(
                "better_thermostat %s: periodic tick skipped (valve maintenance running)",
                self.device_name,
            )
            return
        _LOGGER.debug(
            "better_thermostat %s: checking the damped outdoor temperature...",
            self.device_name,
        )
        await check_ambient_air_temperature(self)
        self.async_write_ha_state()
        if event is not None:
            request_control_cycle(self)

    async def _trigger_outdoor_change(
        self, event: Event[EventStateChangedData] | None = None
    ) -> None:
        """Re-evaluate the outdoor-temperature threshold on sensor changes.

        The threshold is otherwise only refreshed at startup and the daily
        tick. Re-running the ambient check when the outdoor sensor changes
        lets heating react promptly. Control is only re-queued when
        ``call_for_heat`` actually flips, so frequent outdoor readings that
        stay on the same side of the threshold do not spam the queue.
        """
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        if self.in_maintenance:
            return
        await check_ambient_air_temperature(self)
        if self._last_call_for_heat != self.call_for_heat:
            if not self.call_for_heat:
                await async_fire_logbook_entry(
                    self,
                    "summer_mode_on",
                    "turned off because the outdoor temperature is too high",
                )
            else:
                await async_fire_logbook_entry(
                    self,
                    "summer_mode_off",
                    "resumed heating because the outdoor temperature dropped",
                )

            self._last_call_for_heat = self.call_for_heat
            self.async_write_ha_state()
            if event is not None:
                request_control_cycle(self)

    async def _trigger_temperature_change(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Hand one room-sensor reading to the temperature filter.

        Home Assistant runs every state change in its own task, so the
        order the readings are handed over in is the order they arrived in
        only as long as this listener reaches the hand-over without
        suspending. Anything awaited before it can take longer for one
        reading than for the next and let a newer reading overtake an older
        one, which would end with the room regulated on the older value.
        The work each reading needs therefore happens on the far side of
        the hand-over, down to deciding whether the event carries a reading
        at all.
        """
        self._spawn_owned(
            self._handle_temperature_reading(event),
            name=f"bt_trigger_temp_change_{self.device_name}",
        )

    async def _handle_temperature_reading(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Check the entities and filter one reading, in the order it arrived.

        The turn is claimed before the checks and not after them. How long
        the checks take depends on what they find: announcing a change of
        degraded mode looks a translation up, while a settled pass waits
        for nothing at all. A reading that ran them first could therefore
        take its turn ahead of one that arrived earlier, and the room
        would end up regulated on the older of the two.
        """
        async with temperature_filter_lock(self):
            await check_and_update_degraded_mode(self, event.data.get("new_state"))
            await check_critical_entities(self)
            self.async_set_context(event.context)
            await trigger_temperature_change(self, event)
            self.observe_airing_on_room_report(event.data.get("new_state"))

    async def _external_temperature_keepalive(
        self, event: datetime | None = None
    ) -> None:
        """Re-send the external temperature regularly to the TRVs.

        Many devices expect an update at least every ~30 minutes.

        The tick writes to the same devices as an incoming reading does, so
        it takes the same turn. Writing across a reading that is being
        applied would leave the TRVs the tick reaches after it on the value
        the tick started with, while Better Thermostat itself already
        regulates on the newer one. The tick waits for its turn instead of
        skipping it, because a device that has forgotten the value has no
        other way of getting it back, and it reads the temperature once the
        turn is its own, so it re-sends the temperature the thermostat is
        regulating on.

        The tick only re-sends a temperature the room sensor still stands
        behind. While the sensor gives no reading, the room temperature is
        the last one it gave, or one startup took from a TRV or made up, and
        nothing measures it any more. A device left without writes falls
        back to its own sensor after its silence window and returns to the
        external value with the next reading, which is the same fallback the
        thermostat itself takes. Re-sending the old value would hold the
        device on a temperature the room has long left. Released devices
        get nothing either, and fall back the same way.
        """
        if self.devices_released:
            return
        try:
            async with temperature_filter_lock(self):
                cur = self.room_temperature
                if not _room_sensor_reads(self):
                    return

                # Use the known TRV entity IDs (keys in real_trvs)
                trv_ids = list(self.real_trvs.keys())
                # Fallback (normally should not be needed)
                if not trv_ids:
                    trv_ids = list(self.entity_ids or [])
                if not trv_ids:
                    _LOGGER.debug(
                        "better_thermostat %s: external_temperature keepalive: no TRVs found",
                        self.device_name,
                    )
                    return
                _LOGGER.debug(
                    "better_thermostat %s: external_temperature keepalive: %d TRV(s) found",
                    self.device_name,
                    len(trv_ids),
                )

                for entity_id in trv_ids:
                    # A write can block for a while, and the sensor can go
                    # away or the devices can be released meanwhile; the
                    # TRVs after it then get nothing. A released TRV gets
                    # nothing either.
                    if not _room_sensor_reads(self) or self.devices_released:
                        return
                    if device_released(self, entity_id):
                        continue
                    try:
                        _mq_trv = self.real_trvs.get(entity_id)
                        if _mq_trv is not None and _mq_trv.awaiting_initialization:
                            # Its first write goes out with its initialization.
                            continue
                        quirks: object = (
                            _mq_trv.model_quirks if _mq_trv is not None else None
                        )
                        if _mq_trv is not None and isinstance(
                            quirks, ExternalTemperatureQuirk
                        ):
                            ok = await log_quirk_write(
                                _mq_trv.write_log,
                                "external_temperature",
                                cur,
                                quirks.maybe_set_external_temperature(
                                    self, entity_id, cur
                                ),
                                deadline_seconds=EXTERNAL_TEMPERATURE_WRITE_TIMEOUT_S,
                            )
                            _LOGGER.debug(
                                "better_thermostat %s: external_temperature keepalive sent to %s (ok=%s, value=%s)",
                                self.device_name,
                                entity_id,
                                ok,
                                cur,
                            )
                        else:
                            _LOGGER.debug(
                                "better_thermostat %s: no quirks with maybe_set_external_temperature for %s",
                                self.device_name,
                                entity_id,
                            )
                    except (
                        HomeAssistantError,
                        OSError,
                        RuntimeError,
                        AttributeError,
                        TypeError,
                    ) as exc:
                        # A device that refuses the write does not hold back the
                        # others, and the value is re-sent on the next tick.
                        _LOGGER.warning(
                            "better_thermostat %s: external_temperature keepalive write failed for %s: %s",
                            self.device_name,
                            entity_id,
                            exc,
                        )
        except (
            HomeAssistantError,
            OSError,
            RuntimeError,
            AttributeError,
            TypeError,
        ) as exc:
            _LOGGER.warning(
                "better_thermostat %s: external_temperature keepalive failed: %s",
                self.device_name,
                exc,
            )

    async def _trigger_humidity_change(
        self, event: Event[EventStateChangedData]
    ) -> None:
        await check_and_update_degraded_mode(self)
        self.async_set_context(event.context)
        # A sensor that stops reporting or is removed leaves the humidity
        # unknown, as it does at startup. The humidity is the sensor's
        # reading, not a head's, so it is published while a head is
        # unavailable as well.
        if self.humidity_sensor_entity_id is not None and is_entity_available(
            self.hass, self.humidity_sensor_entity_id
        ):
            humidity_state = self.hass.states.get(self.humidity_sensor_entity_id)
            if humidity_state is not None:
                self._current_humidity = convert_to_float(
                    humidity_state.state, self.device_name, "humidity_update"
                )
        else:
            self._current_humidity = None
        # Checked for the repair issue an unavailable head raises.
        await check_critical_entities(self)
        self.async_write_ha_state()

    async def _trigger_trv_change(self, event: Event[EventStateChangedData]) -> None:
        note_trv_report(self, event)
        # The TRV can be released or taken back while the report waits here,
        # so the report carries the handover count it arrived under. A mode
        # command can be withdrawn in that time as well, so a COOL report
        # ends the withdrawn command on record now, before the wait.
        reporting = event.data.get("entity_id")
        arrived_for = self.real_trvs.get(reporting)
        handovers = None if arrived_for is None else arrived_for.handovers
        end_withdrawn_mode_on_cool_report(self, reporting, event.data.get("new_state"))
        # A report from a TRV startup went ahead without is the sign it is
        # back; it is initialised before the report is read.
        await self._initialize_arrived_trvs()
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        publish_when_availability_changed(self)
        if self.in_maintenance:
            _LOGGER.debug(
                "better_thermostat %s: TRV change skipped (valve maintenance running)",
                self.device_name,
            )
            return
        self.async_set_context(event.context)
        if self._async_unsub_state_changed is None:
            return

        if (event.data.get("new_state")) is None:
            return
        # A TRV still awaiting its initialisation has nothing its report could
        # be compared against: no mode, no setpoint, no bounds. Its report is
        # read once the initialisation has completed.
        reporting_trv = self.real_trvs.get(event.data.get("entity_id"))
        if reporting_trv is not None and reporting_trv.awaiting_initialization:
            return

        self._spawn_owned(
            trigger_trv_change(self, event, handovers=handovers),
            name=f"bt_trigger_trv_change_{self.device_name}",
        )

    async def _trigger_contact_change(
        self,
        event: Event[EventStateChangedData],
        trigger_fn: Callable[
            [BetterThermostat, Event[EventStateChangedData]], Coroutine[Any, Any, None]
        ],
        task_label: str,
    ) -> None:
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        self.async_set_context(event.context)

        # The window/door handler interprets unknown/unavailable readings and
        # a removed sensor itself (a lost sensor counts as closed so heating
        # resumes), so events are dispatched regardless of sensor availability.
        self._spawn_owned(
            trigger_fn(self, event),
            name=f"bt_trigger_{task_label}_change_{self.device_name}",
        )

    async def _trigger_window_change(self, event: Event[EventStateChangedData]) -> None:
        await self._trigger_contact_change(event, trigger_window_change, "window")

    async def _trigger_door_change(self, event: Event[EventStateChangedData]) -> None:
        await self._trigger_contact_change(event, trigger_door_change, "door")

    async def _trigger_availability_guard_change(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Report or withdraw TRV outages as the availability guard changes.

        A guard that turns off withdraws the reports of the TRVs that are
        away, and one that stops answering reports them. One that turns on
        reports them once its grace period has passed, which the ladder tick
        notices: it checks the TRVs every minute.
        """
        await check_critical_entities(self)

    async def _trigger_cooler_change(self, event: Event[EventStateChangedData]) -> None:
        await check_and_update_degraded_mode(self)
        await check_critical_entities(self)
        self.async_set_context(event.context)
        if (event.data.get("new_state")) is None:
            return

        self._spawn_owned(
            trigger_cooler_change(self, event),
            name=f"bt_trigger_cooler_change_{self.device_name}",
        )

    def _set_trv_calibration_defaults(self, trv: str) -> None:
        """Set default calibration values for TRV.

        The offset range a read left in place is narrowed to the range the
        model's quirk declares the device applies, taken into Better
        Thermostat's convention, so a range the bound readers did not
        deliver holds no offset the device ignores. A range they did deliver
        is narrowed already and stays as it is.
        """
        if self.real_trvs[trv].min_local_calibration is None:
            self.real_trvs[trv].min_local_calibration = -7
        if self.real_trvs[trv].max_local_calibration is None:
            self.real_trvs[trv].max_local_calibration = 7
        if self.real_trvs[trv].local_calibration_step is None:
            self.real_trvs[trv].local_calibration_step = 0.5
        trv_record = self.real_trvs[trv]
        lowest = lowest_applied_calibration_offset(trv_record.model_quirks, -math.inf)
        highest = highest_applied_calibration_offset(trv_record.model_quirks, math.inf)
        if local_calibration_inverted(self, trv):
            lowest, highest = (
                offset_from_device(self, trv, highest),
                offset_from_device(self, trv, lowest),
            )
        trv_record.min_local_calibration = max(trv_record.min_local_calibration, lowest)
        trv_record.max_local_calibration = min(
            trv_record.max_local_calibration, highest
        )

    def _supersede_held_device_reports(self) -> None:
        """Discard held TRV reports a new room target has overtaken."""
        _supersede_held_reports(self, snapshot_setpoints=True)

    async def _trigger_control_thermostat_change(
        self, event: Event[EventStateChangedData]
    ) -> None:
        if not self.control_thermostat_writes.wrote_under(
            event.context, self.clock.monotonic()
        ):
            # The answer to a write of Better Thermostat's own is no cause of
            # what the thermostat does next.
            self.async_set_context(event.context)
        if event.data.get("new_state") is not None:
            # Handed over before anything is awaited, so two reports are
            # taken in the order they arrive.
            self._spawn_owned(
                trigger_control_thermostat_change(self, event),
                name=f"bt_trigger_control_thermostat_{self.device_name}",
            )
        await check_and_update_degraded_mode(self)

    @callback
    def _on_target_changed(self) -> None:
        self._spawn_owned(
            sync_control_thermostat(self),
            name=f"bt_sync_control_thermostat_{self.device_name}",
        )

    async def startup(self) -> None:
        """Orchestrate entity startup."""
        # Start the critical-entity grace window at the very beginning so that
        # any availability check fired during the startup loop (or shortly
        # after) does not raise a premature ``missing_entity`` repair for a
        # slow-to-load underlying integration. The window is re-anchored in
        # ``_finalize_startup`` to cover post-startup reconnection blips.
        self._critical_grace_until = self.clock.now() + STARTUP_CRITICAL_GRACE_PERIOD
        # Arm the degraded-mode grace window before the first degraded check:
        # the startup loop below and the triggers in _finalize_startup all
        # call check_and_update_degraded_mode, whose warning suppression
        # reads the grace deadline from the lifecycle region.
        _arm_degraded_grace(self)
        while self.startup_running:
            if self.is_removed:
                return
            _LOGGER.info(
                "better_thermostat %s: Starting version %s. Waiting for entity to be ready...",
                self.device_name,
                self.version,
            )

            sensor_state = self.hass.states.get(self.sensor_entity_id)
            if not self._check_entities_ready(sensor_state):
                # This loop waits for as long as it takes, and nothing
                # downstream of it runs while it does, so without this call a
                # TRV that never comes back is never reported at all — while
                # one that disappears after startup is. The critical check
                # owns the rule for when waiting turns into reporting and
                # stays quiet for the length of the grace window.
                await check_critical_entities(self)
                await wait_for_change(
                    self.hass,
                    (self.sensor_entity_id, *self.real_trvs),
                    STARTUP_RECHECK_SECONDS,
                )
                if self.is_removed:
                    return
                continue

            # A TRV that is still unavailable here has outlasted the grace
            # window. Startup goes ahead with the others and leaves this one
            # to be initialised when it reports again.
            for entity_id in self._unavailable_trvs():
                self.real_trvs[entity_id].awaiting_initialization = True
                self.all_entities[entity_id] = None
            states = self._collect_trv_states()
            self._resolve_temperature_range(states)
            self._initialize_sensors(sensor_state)
            if room_sensor_reading(self, sensor_state) is None:
                # Without a room temperature from its sensor the room controls
                # on the TRV temperature from the start. A missing sensor has
                # been missing for the whole grace window, which already
                # outlasts the ladder's downgrade debounce, and a sensor with
                # an implausible reading has given the room no temperature
                # that a debounce could hold on to meanwhile.
                self.kernel_state = replace(
                    self.kernel_state,
                    control_mode=start_on_rung(
                        self.kernel_state.control_mode, ControlMode.SENSOR_FALLBACK
                    ),
                )
            await check_and_update_degraded_mode(self)
            await self._restore_state(states)
            # The awaits above yield to the event loop, so the entity may have
            # been removed in the meantime; bail out before writing to TRVs.
            if self.is_removed:
                return
            # A restored preset carries a cooling target the user chose, so the
            # cooler's own setpoint only fills a target that is still unknown.
            # Both the temperature range and the heating target are final at
            # this point, which is what a value read off the device has to be
            # clamped into and ordered against.
            self._seed_cool_target_from_cooler("startup()")
            self._validate_hvac_mode(states)
            if self.devices_released:
                # Initialising a TRV writes to it, and the devices are the
                # user's. They are initialised once they are taken back, the
                # way a TRV startup went ahead without is once it reports.
                for entity_id, trv in self.real_trvs.items():
                    trv.awaiting_initialization = True
                    self.all_entities[entity_id] = None
            else:
                await self._initialize_trvs()
            await self._finalize_startup()
            break

    def _check_entities_ready(self, sensor_state: State | None) -> bool:
        """Decide whether startup can go ahead.

        While the startup grace window is open, the room sensor and every
        TRV have to be available, so a device whose integration is still
        loading is initialised with the others. Once the window has closed,
        startup goes ahead with what is there. A TRV that is still missing is
        initialised when it reports again. A room sensor that is still
        missing is replaced by the internal temperature of a TRV, the same
        fallback the room runs on when its sensor drops out later, and it
        takes over again as soon as it reports. A room with no TRV available
        keeps waiting: there is nothing to control, and the temperature
        range and the mode startup derives from the TRVs would have nothing
        to be read from. A TRV released on its own counts as none: it is
        neither controlled nor read. A room whose devices are released, or whose TRVs
        are each released on their own, controls none of them and starts on
        its saved state once the window has closed, with no TRV available as
        well. Without its room sensor, a room also keeps
        waiting until a TRV reports a plausible temperature to control on.

        Returns True when startup can go ahead, False otherwise.
        """
        in_grace = self.clock.now() < self._critical_grace_until

        if room_sensor_reading(self, sensor_state) is None:
            if in_grace or self._first_plausible_trv_temperature() is None:
                _LOGGER.info(
                    "better_thermostat %s: waiting for sensor entity with id '%s' to become fully available...",
                    self.device_name,
                    self.sensor_entity_id,
                )
                return False
            _LOGGER.warning(
                "better_thermostat %s: room temperature sensor '%s' still gives "
                "no usable reading after the startup grace window; starting on "
                "the TRV internal temperature until it reports one",
                self.device_name,
                self.sensor_entity_id,
            )

        unavailable = self._unavailable_trvs()
        if not unavailable:
            return True
        # A TRV released on its own is not one the room starts on.
        controlled_available = any(
            entity_id not in unavailable and not device_released(self, entity_id)
            for entity_id in self.real_trvs
        )
        if in_grace or (
            not controlled_available and not every_trv_released(self, self.real_trvs)
        ):
            for entity_id in unavailable:
                _LOGGER.info(
                    "better_thermostat %s: waiting for TRV/climate entity with id '%s' to become fully available...",
                    self.device_name,
                    entity_id,
                )
            return False
        # A TRV the availability guard does not expect to be reachable is no
        # fault, so starting without it is no warning either.
        level = logging.WARNING if unavailable_trvs_reportable(self) else logging.INFO
        for entity_id in unavailable:
            _LOGGER.log(
                level,
                "better_thermostat %s: TRV/climate entity '%s' is still unavailable "
                "after the startup grace window; starting without it, it is "
                "initialised as soon as it reports again",
                self.device_name,
                entity_id,
            )
        return True

    def _first_plausible_trv_temperature(self) -> tuple[str, float] | None:
        """Return the first available TRV with a plausible internal temperature.

        Returns
        -------
        tuple[str, float] | None
            The TRV's entity id and its internal temperature in Celsius, or
            ``None`` when no available TRV reports a plausible one.
        """
        for entity_id in self.real_trvs:
            if not is_trv_available(self, entity_id) or not _read_at_startup(
                self, entity_id
            ):
                continue
            trv_state = self.hass.states.get(entity_id)
            if trv_state is None:
                continue
            if trv_state.attributes.get("current_temperature") is None:
                continue
            candidate = attr_to_celsius(
                self, trv_state, "current_temperature", None, "startup() TRV fallback"
            )
            if candidate is None or not is_plausible_trv_temperature(
                self, entity_id, candidate
            ):
                _LOGGER.debug(
                    "better_thermostat %s: TRV '%s' reports implausible "
                    "current_temperature %s; trying next TRV.",
                    self.device_name,
                    entity_id,
                    candidate,
                )
                continue
            return entity_id, candidate
        return None

    def _unavailable_trvs(self) -> list[str]:
        """Return the TRVs that are not in a state they can be driven in."""
        return [
            entity_id
            for entity_id in self.real_trvs
            if not is_trv_available(self, entity_id)
        ]

    def _collect_trv_states(self) -> list[State]:
        """Collect current State objects for the initialised TRVs and the cooler.

        A TRV still awaiting its initialisation is left out: it was
        unavailable when startup read the others, and its state carries none
        of the values read from these states. A TRV released on its own is
        left out as well, unless every TRV is; it is read once it is taken
        back and set up.
        """
        states = [
            state
            for entity_id, trv in self.real_trvs.items()
            if not trv.awaiting_initialization
            and _read_at_startup(self, entity_id)
            and (state := self.hass.states.get(entity_id)) is not None
        ]

        # The cooler's state carries the bounds of the cooling channel. A
        # device that is also a TRV released on its own is left out with it.
        if self.cooler_entity_id is not None and _read_at_startup(
            self, self.cooler_entity_id
        ):
            cooler_state = self.hass.states.get(self.cooler_entity_id)
            if cooler_state is not None and cooler_state.state not in (
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
                None,
            ):
                states.append(cooler_state)

        return states

    def _resolve_temperature_range(self, states: list[State]) -> None:
        """Derive min/max/step temperature from the heater and cooler states.

        Each channel is bounded by the devices that carry it: the heating
        channel by the intersection of the TRV ranges, the cooling channel by
        the cooler's own range. The two are kept apart because a heater and a
        cooler rarely cover the same span, and intersecting them would cap
        the cooling target at the heater's maximum and lift the heating
        target onto the cooler's minimum. A room with a cooler but no TRV
        bounds its heating channel by the cooler as well.

        A bound configured on the entry replaces the one derived from the
        children on both channels, so a thermostat can be held to a narrower
        range than its devices allow.
        """
        # Convert each child's min/max to Celsius before reducing, because
        # children may report in Fahrenheit while BT works internally in °C.
        cool_minimums: list[float] = []
        cool_maxes: list[float] = []
        steps: list[float] = []
        for s in states:
            # A device that carries both roles bounds both channels.
            is_cooler = s.entity_id == self.cooler_entity_id
            if is_cooler:
                _c = read_bound_celsius(
                    self,
                    s,
                    ATTR_MIN_TEMP,
                    lower=True,
                    context="_resolve_temperature_range(min)",
                )
                if _c is not None:
                    cool_minimums.append(_c)
                _c = read_bound_celsius(
                    self,
                    s,
                    ATTR_MAX_TEMP,
                    lower=False,
                    context="_resolve_temperature_range(max)",
                )
                if _c is not None:
                    cool_maxes.append(_c)
            _sf = _target_temperature_step_celsius(
                s, self.device_name, self.hass.config.units.temperature_unit
            )
            if _sf is not None:
                steps.append(_sf)
        heat_minimums, heat_maxes = _heating_bounds(self, states)
        if not heat_minimums and not heat_maxes:
            heat_minimums, heat_maxes = cool_minimums, cool_maxes
        _bound_heating_channel(self, heat_minimums, heat_maxes)
        if self.cooler_entity_id is None:
            self.cool_min_temperature = None
            self.cool_max_temperature = None
        else:
            self.cool_min_temperature = (
                self.configured_min_temperature
                if self.configured_min_temperature is not None
                else (max(cool_minimums) if cool_minimums else None)
            )
            self.cool_max_temperature = (
                self.configured_max_temperature
                if self.configured_max_temperature is not None
                else (min(cool_maxes) if cool_maxes else None)
            )

        _warn_if_inverted(self, "heating", self.bt_min_temp, self.bt_max_temp)
        _warn_if_inverted(
            self, "cooling", self.cool_min_temperature, self.cool_max_temperature
        )

        if self.bt_target_temperature_step is None:
            self.bt_target_temperature_step = max(steps) if steps else None

    def _refresh_heating_range(self) -> None:
        """Bound the room's heating range by its TRVs' ranges, and its target by that.

        A TRV whose heating range changed narrows or widens the room's. A TRV
        that has no state for the moment still bounds the room by the heating
        range kept for it, since it is driven again once its state is back.
        The cooling channel keeps the range it has: the cooler's bounds are
        read where the full range is resolved. A room whose TRVs publish no
        range keeps its heating range as well.
        """
        states = self._collect_trv_states()
        minimums, maxes = _heating_bounds(self, states)
        _read = {state.entity_id for state in states}
        for entity_id, trv in self.real_trvs.items():
            if (
                entity_id in _read
                or trv.heating_range is None
                or trv.awaiting_initialization
                or not _read_at_startup(self, entity_id)
            ):
                continue
            _low, _high = trv.heating_range
            if _low is not None:
                minimums.append(_low)
            if _high is not None:
                maxes.append(_high)
        if not minimums and not maxes:
            return
        _bound_heating_channel(self, minimums, maxes)
        _warn_if_inverted(self, "heating", self.bt_min_temp, self.bt_max_temp)
        with change_cause(self, ChangeCause.RANGE):
            self.heat_target_temperature = self._bound_target_to_range(
                self.heat_target_temperature
            )
            if self.cool_target_temperature is not None:
                self._enforce_cool_above_heat(regardless_of_hvac_mode=True)

    def _initialize_sensors(self, sensor_state: State | None) -> None:
        """Set up room temperature, humidity, window and door sensors."""
        self.all_entities[self.sensor_entity_id] = None

        # Handle room temperature sensor with TRV fallback
        room_candidate = room_sensor_reading(self, sensor_state)
        if room_candidate is None and not _room_sensor_missing(sensor_state):
            _LOGGER.warning(
                "better_thermostat %s: Room temperature sensor '%s' reports "
                "implausible value %s; falling back to TRV internal temperature.",
                self.device_name,
                self.sensor_entity_id,
                sensor_state.state if sensor_state is not None else None,
            )

        if room_candidate is not None:
            room_temperature = room_candidate
        elif (trv_reading := self._first_plausible_trv_temperature()) is not None:
            entity_id, room_temperature = trv_reading
            _LOGGER.info(
                "better_thermostat %s: Using TRV '%s' temperature: %.1f°C",
                self.device_name,
                entity_id,
                room_temperature,
            )
        else:
            room_temperature = DEFAULT_FALLBACK_TEMPERATURE
            _LOGGER.warning(
                "better_thermostat %s: No temperature available, using default %.1f°C",
                self.device_name,
                DEFAULT_FALLBACK_TEMPERATURE,
            )
        self.room_temperature = room_temperature

        # Initialize EMA with current temperature at startup
        try:
            _update_room_temperature_ema(self, float(room_temperature))
            _LOGGER.debug(
                "better_thermostat %s: initialized room_temperature_ema at startup with %.2f",
                self.device_name,
                room_temperature,
            )
        except (ValueError, TypeError) as e:
            _LOGGER.warning(
                "better_thermostat %s: failed to initialize room_temperature_ema at startup: %s",
                self.device_name,
                e,
            )

        # The startup humidity is read here and nowhere else, so the guard
        # below is the only one deciding what the entity publishes until the
        # sensor's first state change arrives.
        if self.humidity_sensor_entity_id is None:
            self._current_humidity = None
        else:
            self.all_entities[self.humidity_sensor_entity_id] = None
            _hum_state = self.hass.states.get(self.humidity_sensor_entity_id)
            if _hum_state is None:
                _LOGGER.warning(
                    "better_thermostat %s: Humidity sensor %s not found or not ready",
                    self.device_name,
                    self.humidity_sensor_entity_id,
                )
                self._current_humidity = None
            elif _hum_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, None):
                self._current_humidity = None
            else:
                # An unreadable value leaves the humidity unknown. 0 % is a
                # reading a room can publish, so coercing to it would pass a
                # missing measurement off as a measured one.
                self._current_humidity = convert_to_float(
                    _hum_state.state, self.device_name, "startup()"
                )

        # Seed the window and door regions from the sensors' startup state.
        # A non-active sensor (unavailable/unknown) is treated as closed so
        # heating continues; the contacts are usually closed and a lost
        # sensor must not stop heating. Runtime handling matches this (see
        # events/window.py and events/door.py).
        self.kernel_state = replace(
            self.kernel_state,
            window=_seed_contact_region_at_startup(
                self, self.window_sensor_entity_id, "window"
            ),
            door=_seed_contact_region_at_startup(
                self, self.door_sensor_entity_id, "door"
            ),
        )
        self.observe_airing(window_open=self.kernel_state.window.effective_open)
        advance_contact_recovery(self, change_seen=False)

    async def _restore_state(self, states: list[State]) -> None:
        """Restore the state saved before the last stop or fall back to defaults."""
        old_state = self._saved_state
        # A missing heating target falls back to the setpoints of the heads
        # that are on. A head that is off, including a no-off device parked at
        # its minimum, holds its off or frost setpoint, not a room target, and
        # the cooler's setpoint belongs to the cooling channel. That includes
        # a head that is also the cooler: in a mode that does not heat, its
        # setpoint is a cooling target. On a heat/cool range it still hands
        # over the lower bound as its heating setpoint.
        head_states = [
            state
            for state in states
            if state.entity_id in self.real_trvs
            and state.state not in _MODES_WITHOUT_A_HEATING_SETPOINT
            and not member_counts_as_off(self, state.entity_id, state)
        ]
        # BT sends a released device no setpoint, so what it holds carries no
        # target offset.
        _released_heads = {
            state.entity_id
            for state in head_states
            if device_released(self, state.entity_id)
        }
        if old_state is not None:
            _LOGGER.debug("better_thermostat %s: restoring state...", self.device_name)
            _LOGGER.debug(
                "better_thermostat %s: restoring target temperature...",
                self.device_name,
            )
            # Clamp the saved target, or fall back to the TRV mean.
            _restored_target = restore_target_temperature(
                saved_heating_target(old_state.attributes),
                head_states,
                self.bt_min_temp,
                self.bt_max_temp,
                self.device_name,
                self.hass.config.units.temperature_unit,
                target_offset=offset_in_trv_setpoints(
                    old_state.attributes, target_offset_of(self)
                ),
                unshifted=_released_heads,
            )
            self.heat_target_temperature = self._bound_target_to_range(
                DEFAULT_TARGET_TEMP if _restored_target is None else _restored_target
            )
            _LOGGER.debug(
                "better_thermostat %s: target temperature restored", self.device_name
            )

            # The cooling target is published as the upper bound of the range
            # and comes back from it. It is read before the preset block below,
            # which owns the pair of an active preset, and before
            # `_seed_cool_target_from_cooler`, which fills a target that is
            # still unknown from the cooler's own setpoint: a target the user
            # chose outranks the one the device happens to sit on.
            if self.cooler_entity_id is not None:
                _restored_cool_target = restore_cooling_target(
                    saved_cooling_target(old_state.attributes),
                    self.device_name,
                    self.hass.config.units.temperature_unit,
                )
                if _restored_cool_target is not None:
                    # The pair was ordered under the range that held when it
                    # was saved. A narrower range can bound both targets onto
                    # the same value, so the ordering is applied again here.
                    self.cool_target_temperature = self._bound_cool_target_to_range(
                        _restored_cool_target
                    )
                    self._enforce_cool_above_heat(regardless_of_hvac_mode=True)

            _LOGGER.debug(
                "better_thermostat %s: restoring preset mode...", self.device_name
            )
            # Restore preset mode if present
            _old_preset = old_state.attributes.get("preset_mode")
            if (
                isinstance(_old_preset, str)
                and _old_preset in self.preset_mgr.available_modes
            ):
                self.preset_mgr.mode = _old_preset
            else:
                self.preset_mgr.mode = PRESET_NONE
            if self.preset_mgr.mode == PRESET_BOOST:
                self.kernel_state = replace(
                    self.kernel_state,
                    boost=restore_boost(
                        old_state.attributes,
                        self.preset_mgr.available_modes,
                        self.clock.utcnow(),
                    ),
                )
            self._advance_preset_region()

            _LOGGER.debug(
                "better_thermostat %s: applying restored preset temperature...",
                self.device_name,
            )
            self._restore_targets_before_preset(old_state, _old_preset)
            # Restore the persisted per-preset cooling map before applying it below,
            # so a restored preset uses its saved cooling target instead of the default.
            stored_cool_temperatures = _restored_attribute(
                old_state, ATTR_STATE_PRESET_COOL_TEMPERATURES
            )
            if stored_cool_temperatures is not None:
                try:
                    restored_cool_temperatures = json.loads(
                        str(stored_cool_temperatures)
                    )
                except TypeError, json.JSONDecodeError:
                    _LOGGER.debug(
                        "better_thermostat %s: could not restore preset cool temperatures",
                        self.device_name,
                    )
                else:
                    if isinstance(restored_cool_temperatures, dict):
                        for preset, temperature in restored_cool_temperatures.items():
                            if preset not in self._preset_cool_temperatures:
                                continue
                            cool_temperature = convert_to_float(
                                str(temperature), self.device_name, "startup()"
                            )
                            if cool_temperature is not None:
                                self._preset_cool_temperatures[preset] = (
                                    cool_temperature
                                )
            # The per-preset heating map is owned by the preset number
            # entities, whose platform is set up after climate, so it comes
            # back from the thermostat's own state here. The block below reads
            # it to pick the target for a restored preset.
            stored_heat_temperatures = _restored_attribute(
                old_state, ATTR_STATE_PRESET_HEAT_TEMPERATURES
            )
            if stored_heat_temperatures is not None:
                try:
                    restored_heat_temperatures = json.loads(
                        str(stored_heat_temperatures)
                    )
                except TypeError, json.JSONDecodeError:
                    _LOGGER.debug(
                        "better_thermostat %s: could not restore preset heat temperatures",
                        self.device_name,
                    )
                else:
                    if isinstance(restored_heat_temperatures, dict):
                        for preset, temperature in restored_heat_temperatures.items():
                            if preset not in self.preset_mgr.temperatures:
                                continue
                            heat_temperature = convert_to_float(
                                str(temperature), self.device_name, "startup()"
                            )
                            if heat_temperature is not None:
                                self.preset_mgr.temperatures[preset] = heat_temperature
            # If we restored a preset (not NONE) and we have a stored temperature for it,
            # ensure target temperature matches (unless the restored target was already equal).
            if self.preset_mgr.mode is not None and self.preset_mgr.mode != PRESET_NONE:
                preset_temperature = self.preset_mgr.get_temperature(
                    self.preset_mgr.mode
                )
                # Only override if different to avoid masking manual restore logic
                if isinstance(
                    preset_temperature, (int, float)
                ) and self.heat_target_temperature != (
                    preset_target := self._applied_target(preset_temperature)
                ):
                    _LOGGER.debug(
                        "better_thermostat %s: Applying restored preset %s temperature %s after startup",
                        self.device_name,
                        self.preset_mgr.mode,
                        preset_temperature,
                    )
                    self.heat_target_temperature = preset_target
                if (
                    self.cooler_entity_id is not None
                    and self.preset_mgr.mode in self._preset_cool_temperatures
                ):
                    cool_temperature = self._preset_cool_temperatures[
                        self.preset_mgr.mode
                    ]
                    if isinstance(cool_temperature, (int, float)):
                        self.cool_target_temperature = self._applied_target(
                            cool_temperature, cooling=True
                        )
                # A target that is re-injected rather than chosen is ordered the
                # moment it is stored: the HVAC mode can change without the pair
                # being looked at again, and async_set_hvac_mode does not
                # re-enforce the ordering.
                if self.cooler_entity_id is not None:
                    self._enforce_cool_above_heat(regardless_of_hvac_mode=True)
            _LOGGER.debug(
                "better_thermostat %s: restored preset temperature applied",
                self.device_name,
            )

            _LOGGER.debug(
                "better_thermostat %s: restoring other attributes...", self.device_name
            )
            if old_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN, None):
                try:
                    self.bt_hvac_mode = room_mode_intent(HVACMode(old_state.state))
                except ValueError:
                    _LOGGER.warning(
                        "better_thermostat %s: restored an unrecognised hvac mode %s; "
                        "leaving it for validation",
                        self.device_name,
                        old_state.state,
                    )
            # A room a device without an off mode switched off by reporting its
            # minimum comes back knowing so, so a preset above that minimum
            # heats it again.
            if self.bt_hvac_mode == HVACMode.OFF:
                self.off_from_reported_minimum = restore_reported_minimum(
                    old_state.attributes.get(ATTR_STATE_OFF_FROM_REPORTED_MINIMUM),
                    self.device_name,
                    self.hass.config.units.temperature_unit,
                )
            # call_for_heat and humidity are observations, not UI state:
            # they are rebuilt from live data within the first cycles, so
            # they are deliberately not restored from entity attributes.
            restored_main_mode = old_state.attributes.get(ATTR_STATE_MAIN_MODE)
            if restored_main_mode is not None:
                try:
                    self.last_main_hvac_mode = HVACMode(str(restored_main_mode))
                except ValueError:
                    _LOGGER.warning(
                        "better_thermostat %s: restored an unrecognised main mode %s; "
                        "ignoring it",
                        self.device_name,
                        restored_main_mode,
                    )

            # Learned values: the StateManager is the persistence
            # authority. The restored attributes only fill in when the
            # store carries nothing — a one-time migration fallback for
            # upgrades from versions that persisted via RestoreEntity.
            stored_thermal = self.state_mgr.clamped_thermal()
            if (
                stored_thermal.heating_power is None
                and old_state.attributes.get(ATTR_STATE_HEATING_POWER, None) is not None
            ):
                self.heating_power = clamp_heating_power(
                    old_state.attributes.get(ATTR_STATE_HEATING_POWER), self.device_name
                )
            if (
                stored_thermal.heat_loss_rate is None
                and old_state.attributes.get(ATTR_STATE_HEAT_LOSS, None) is not None
            ):
                _restored_loss = clamp_heat_loss(
                    old_state.attributes.get(ATTR_STATE_HEAT_LOSS)
                )
                if _restored_loss is not None:
                    self.heat_loss_rate = _restored_loss
            _LOGGER.debug(
                "better_thermostat %s: state restoration completed", self.device_name
            )

            # ECO mode state / saved ECO temperature not restored; Eco preset is supported via PRESET_ECO.

        else:
            # No previous state, try and restore defaults
            _LOGGER.debug(
                "better_thermostat %s: no previous state, restoring defaults...",
                self.device_name,
            )
            _LOGGER.info(
                "better_thermostat %s: No previously saved temperature found on startup, get it from the TRV",
                self.device_name,
            )
            _restored_target = mean_trv_target(
                head_states,
                self.device_name,
                system_unit=self.hass.config.units.temperature_unit,
                unshifted=_released_heads,
                target_offset=target_offset_of(self),
            )
            self.heat_target_temperature = self._bound_target_to_range(
                DEFAULT_TARGET_TEMP if _restored_target is None else _restored_target
            )
            _LOGGER.debug("better_thermostat %s: defaults restored", self.device_name)

    def _restore_targets_before_preset(
        self, old_state: State, old_preset: object
    ) -> None:
        """Restore the targets that were in force before the saved preset.

        A preset keeps the targets it replaced and hands them back when it
        is left. A preset that comes back keeps holding them. A preset that
        is no longer offered is left at startup, the way a switch back to
        none leaves it, so the thermostat comes back on those targets rather
        than on the preset's. Without a preset nothing holds them, and a
        value carried along would be handed back the next time a preset is
        left.

        Called once the restored preset mode is set and the saved targets
        are restored.
        """
        stored_heat_target = old_state.attributes.get(ATTR_STATE_PRESET_TEMPERATURE)
        heat_target_before_preset = (
            None
            if stored_heat_target is None
            else convert_to_float(
                str(stored_heat_target), self.device_name, "startup()"
            )
        )
        stored_cool_target = _restored_attribute(
            old_state, ATTR_STATE_PRESET_COOL_TEMPERATURE
        )
        cool_target_before_preset = (
            None
            if stored_cool_target is None
            else convert_to_float(
                str(stored_cool_target), self.device_name, "startup()"
            )
        )
        if self.preset_mgr.mode != PRESET_NONE:
            self.preset_mgr.saved_temperature = heat_target_before_preset
            self._preset_cool_temperature = cool_target_before_preset
            return
        if not isinstance(old_preset, str) or old_preset == PRESET_NONE:
            return
        _LOGGER.info(
            "better_thermostat %s: the saved preset %s is no longer offered; "
            "returning to the targets in force before it",
            self.device_name,
            old_preset,
        )
        if heat_target_before_preset is not None:
            self.heat_target_temperature = self._applied_target(
                heat_target_before_preset
            )
        if self.cooler_entity_id is None:
            return
        if cool_target_before_preset is not None:
            self.cool_target_temperature = self._bound_cool_target_to_range(
                cool_target_before_preset
            )
        self._enforce_cool_above_heat(regardless_of_hvac_mode=True)

    def _validate_hvac_mode(self, states: list[State]) -> None:
        """Validate and fix HVAC mode after state restoration."""
        # if hvac mode could not be restored, turn heat off
        _LOGGER.debug("better_thermostat %s: checking hvac mode...", self.device_name)
        if self.bt_hvac_mode in (STATE_UNAVAILABLE, STATE_UNKNOWN, None):
            # A room is off only when every one of its heads is off, and it
            # heats as soon as one head heats — the same rule the runtime event
            # path applies, read through the same predicate so the two cannot
            # drift apart. A head that never reports "off" is off at its own
            # minimum setpoint, which is why the bare state is not enough.
            # The list carries the cooler as well, because the temperature
            # range is derived from it too. It is no head of this room, so it
            # is not asked whether the room is heating: `member_counts_as_off`
            # answers "heating" for anything it does not find among the TRVs,
            # and a configured cooler would bring the room back up in HEAT
            # after every restart that lost the mode.
            heating_members = [
                state
                for state in states
                if state.entity_id in self.real_trvs
                and not member_counts_as_off(self, state.entity_id, state)
            ]
            if heating_members:
                self.bt_hvac_mode = HVACMode.HEAT
            else:
                self.bt_hvac_mode = HVACMode.OFF
            _LOGGER.debug(
                "better_thermostat %s: No previously hvac mode found on startup, turn bt to trv mode %s",
                self.device_name,
                self.bt_hvac_mode,
            )

        _LOGGER.debug(
            "better_thermostat %s: Startup config, BT hvac mode is %s, Target temp %s",
            self.device_name,
            self.bt_hvac_mode,
            self.heat_target_temperature,
        )

        if self.last_main_hvac_mode is None:
            self.last_main_hvac_mode = self.bt_hvac_mode

        if self.bt_hvac_mode not in (HVACMode.OFF, HVACMode.HEAT_COOL, HVACMode.HEAT):
            self.bt_hvac_mode = HVACMode.HEAT

        _LOGGER.debug(
            "better_thermostat %s: writing initial state...", self.device_name
        )
        self.async_write_ha_state()

    async def _initialize_trvs(
        self, entity_ids: Iterable[str] | None = None
    ) -> set[str]:
        """Initialize TRVs: model, init, tweak, calibration offsets, attributes.

        A step that fails is logged and the TRV is initialised as far as the
        remaining steps go, with defaults where the failed step would have
        read a value. A tweak that cannot send the reset of an offset the
        TRV's calibration or valve depends on, or whose device drops its
        connection, leaves the TRV awaiting its initialisation, which its
        next report runs. So does the next state of that offset entity that
        is not unavailable, and the next state of the TRV's remote-sensing
        sensor, which decides whether the reset is owed at all.

        The init and the tweak write to the device, so neither starts once
        the devices are released, also when the release comes in while an
        earlier TRV or step is still under way. Such a TRV is left awaiting
        its initialisation, which taking the devices back runs.

        Parameters
        ----------
        entity_ids : Iterable[str] | None
            The TRVs to initialise. ``None`` initialises every TRV that is not
            awaiting a later initialisation.

        Returns
        -------
        set[str]
            The TRVs for which a step failed.
        """
        failed: set[str] = set()
        if entity_ids is None:
            entity_ids = [
                entity_id
                for entity_id, trv in self.real_trvs.items()
                if not trv.awaiting_initialization
            ]
        for entity_id in entity_ids:
            trv = self.real_trvs[entity_id]
            trv.initialization_held_back_on = ()
            self.all_entities[entity_id] = None
            # The refresh writes nothing to the device and may yield while a
            # quirk module is imported, so it runs before the release check
            # that guards the writes.
            try:
                await _refresh_trv_model(self, entity_id)
            except Exception as exc:
                failed.add(entity_id)
                _LOGGER.error(
                    "better_thermostat %s: Error refreshing the model of TRV %s: %s",
                    self.device_name,
                    entity_id,
                    exc,
                    exc_info=True,
                )
            if device_released(self, entity_id):
                trv.awaiting_initialization = True
                continue
            _LOGGER.debug(
                "better_thermostat %s: initializing TRV %s", self.device_name, entity_id
            )
            # A device whose client library drops its connection mid-command
            # cancels the command; that fails this TRV's start like any other
            # device error instead of ending the whole startup.
            try:
                with command_cancellation_as_disconnect():
                    await asyncio.wait_for(init(self, entity_id), timeout=30)
                _LOGGER.debug(
                    "better_thermostat %s: TRV %s initialized",
                    self.device_name,
                    entity_id,
                )
            except TimeoutError:
                failed.add(entity_id)
                _LOGGER.error(
                    "better_thermostat %s: Timeout initializing TRV %s",
                    self.device_name,
                    entity_id,
                )
            except Exception as exc:
                failed.add(entity_id)
                _LOGGER.error(
                    "better_thermostat %s: Error initializing TRV %s: %s",
                    self.device_name,
                    entity_id,
                    exc,
                    exc_info=True,
                )

            if device_released(self, entity_id):
                trv.awaiting_initialization = True
                continue
            try:
                async with asyncio.timeout(INITIAL_TWEAK_BUDGET_S):
                    with command_cancellation_as_disconnect():
                        await initial_tweak(self, entity_id)
            except OffsetResetNotSentError as exc:
                # The TRV's offset entity went unavailable after startup
                # waited for it, so the reset of a stale offset would be
                # dropped. The TRV is initialised again once it reports.
                failed.add(entity_id)
                trv.awaiting_initialization = True
                # A TRV that turns to a remote sensor bound to it owes no
                # reset any more, so its remote-sensing sensor is one of
                # the entities it waits on. The tweak read that sensor
                # before it sent the reset, so the sensor counts as the
                # tweak read it: a change while the reset was on its way
                # is one since.
                remote_sensing = remote_sensing_entity(self.hass, entity_id)
                held_back_on = [
                    *_last_updates(self.hass, entity_id),
                    (exc.entity_id, exc.observed_at),
                ]
                if exc.remote_sensing_read is not None:
                    held_back_on.append(exc.remote_sensing_read)
                elif remote_sensing is not None:
                    held_back_on += _last_updates(self.hass, remote_sensing)
                trv.initialization_held_back_on = tuple(held_back_on)
                _look_again_once_offset_returns(
                    self, entity_id, exc.entity_id, remote_sensing
                )
                _LOGGER.info(
                    "better_thermostat %s: calibration offset %s of TRV %s is "
                    "unavailable; it is initialised once it reports again",
                    self.device_name,
                    exc,
                    entity_id,
                )
            except CommandCancelledError:
                # The device's client library dropped its connection mid-tweak,
                # so the tweak's remaining writes, an offset reset among them,
                # did not reach the device. The TRV is initialised again once
                # it reports.
                failed.add(entity_id)
                trv.awaiting_initialization = True
                trv.initialization_held_back_on = _last_updates(self.hass, entity_id)
                _LOGGER.info(
                    "better_thermostat %s: the connection to TRV %s dropped "
                    "during its initial tweak; it is initialised once it "
                    "reports again",
                    self.device_name,
                    entity_id,
                )
            except TimeoutError:
                failed.add(entity_id)
                _LOGGER.error(
                    "better_thermostat %s: Timeout running initial tweak for TRV %s",
                    self.device_name,
                    entity_id,
                )
            except Exception as exc:
                failed.add(entity_id)
                _LOGGER.error(
                    "better_thermostat %s: Error running initial tweak for TRV %s: %s",
                    self.device_name,
                    entity_id,
                    exc,
                    exc_info=True,
                )

            # Only a TRV calibrated through its offset has one BT reads or
            # writes; every other TRV keeps the neutral defaults.
            if trv.calibration is CalibrationOutput.LOCAL_BASED:
                if trv.calibration_offset_ignored:
                    _LOGGER.warning(
                        "better_thermostat %s: TRV %s (model %s) ignores its "
                        "calibration offset, so no offset is written to it and "
                        "the room is not calibrated; choose target temperature "
                        "based calibration for it in the options",
                        self.device_name,
                        entity_id,
                        trv.model,
                    )
                _LOGGER.debug(
                    "better_thermostat %s: getting offsets for TRV %s",
                    self.device_name,
                    entity_id,
                )

                try:
                    async with asyncio.timeout(10):
                        trv.last_calibration = await get_calibration_offset(
                            self, entity_id
                        )
                        trv.min_local_calibration = await get_min_calibration_offset(
                            self, entity_id
                        )
                        trv.max_local_calibration = await get_max_calibration_offset(
                            self, entity_id
                        )
                        trv.local_calibration_step = await get_calibration_offset_step(
                            self, entity_id
                        )
                    # Ensure None values are replaced with sensible defaults
                    self._set_trv_calibration_defaults(entity_id)
                    _LOGGER.debug(
                        "better_thermostat %s: offsets for TRV %s retrieved",
                        self.device_name,
                        entity_id,
                    )
                except TimeoutError:
                    failed.add(entity_id)
                    _LOGGER.error(
                        "better_thermostat %s: Timeout getting offsets for TRV %s",
                        self.device_name,
                        entity_id,
                    )
                    self._set_trv_calibration_defaults(entity_id)
                except Exception as exc:
                    failed.add(entity_id)
                    _LOGGER.error(
                        "better_thermostat %s: Error getting offsets for TRV %s: %s",
                        self.device_name,
                        entity_id,
                        exc,
                        exc_info=True,
                    )
                    self._set_trv_calibration_defaults(entity_id)
            else:
                trv.min_local_calibration = -7
                trv.max_local_calibration = 7
                trv.local_calibration_step = 0.5

            _s = self.hass.states.get(entity_id)
            _attrs: Mapping[str, object] = _s.attributes if _s else {}
            _LOGGER.debug(
                "better_thermostat %s: reading TRV %s attributes...",
                self.device_name,
                entity_id,
            )
            trv.valve_position = convert_to_float(
                str(_attrs.get("valve_position", None)), self.device_name, "startup"
            )
            # A device that publishes no range gets Better Thermostat's own,
            # which is stated in the Celsius it computes in.
            _max_temp = read_bound_celsius(
                self, _s, "max_temp", lower=False, context="startup"
            )
            _min_temp = read_bound_celsius(
                self, _s, "min_temp", lower=True, context="startup"
            )
            trv.max_temp = 30.0 if _max_temp is None else _max_temp
            # A model whose device reads a setpoint at its minimum as
            # something else gets a higher floor from its quirk module.
            trv.min_temp = lowest_setpoint(
                self, entity_id, 5.0 if _min_temp is None else _min_temp
            )
            # This step is the grid the device rounds to: it sizes the echo
            # window for inbound setpoints and the rounding of outbound ones,
            # so it must be this device's own step and not the coarsest step
            # across all children in ``bt_target_temperature_step``. An explicitly
            # configured step coarser than the device's own replaces it. A
            # finer one does not: the device would hold every write on its own
            # grid and never report the value it was sent. The aggregate only
            # fills in for a device that publishes no usable step.
            _device_step = _target_temperature_step_celsius(
                _s, self.device_name, self.hass.config.units.temperature_unit
            )
            _configured_step = self._configured_temperature_step
            if _device_step is not None and _device_step > 0.0:
                trv.target_temp_step = max(_device_step, _configured_step or 0.0)
            elif _configured_step is not None:
                trv.target_temp_step = _configured_step
            elif (
                self.bt_target_temperature_step
                and self.bt_target_temperature_step > 0.0
            ):
                trv.target_temp_step = self.bt_target_temperature_step
            else:
                trv.target_temp_step = 0.5
            reported_modes = _attrs.get("hvac_modes")
            trv.hvac_modes = (
                reported_modes if isinstance(reported_modes, list) else None
            )
            # A device that is heating already publishes the range it heats in;
            # its mode is decoded against the modes it offers, as at runtime.
            if (
                _s is not None
                and mode_remap(self, entity_id, _s.state, True) == HVACMode.HEAT
            ):
                trv.heating_range = (_min_temp, _max_temp)
            trv.hvac_mode = _s.state if _s else None
            trv.last_hvac_mode = _s.state if _s else None
            _reported_setpoint = attr_to_celsius(
                self, _s, "temperature", None, "startup()"
            )
            trv.commanded_setpoint = _reported_setpoint
            trv.remember_setpoint_confirmed(_reported_setpoint)
            # No reading is no reading: a fabricated value would feed
            # SENSOR_FALLBACK as if it were live and keep the ladder's
            # HOLD rung unreachable.
            _trv_current_temperature = attr_to_celsius(
                self, _s, "current_temperature", None, "startup()"
            )
            # Marker / garbage readings (for example AVM's 126.5 / 127 °C)
            # must not seed the cache and feed the first control cycle.
            if (
                _trv_current_temperature is not None
                and not is_plausible_trv_temperature(
                    self, entity_id, _trv_current_temperature
                )
            ):
                _LOGGER.warning(
                    "better_thermostat %s: TRV %s reports implausible "
                    "current_temperature %s at startup; ignoring",
                    self.device_name,
                    entity_id,
                    _trv_current_temperature,
                )
                _trv_current_temperature = None
            trv.current_temperature = _trv_current_temperature
        return failed

    async def _initialize_arrived_trvs(self) -> None:
        """Initialise the TRVs startup went ahead without, once they are back.

        Such a TRV gets what startup gives every other TRV, and the
        temperature range is derived again with it included. It joins the
        control cycles only once that is done, and a control cycle is
        requested right after so it is commanded without waiting for the
        next event. An attempt in which a step failed keeps it out and its
        next report tries again; after ``LATE_TRV_INITIALIZATION_ATTEMPTS``
        such attempts it joins on the defaults the failed steps left.

        Nothing is set up while valve maintenance runs: the initialisation
        writes to the TRV's device, and maintenance holds the devices for the
        exercise. Maintenance looks again once it has ended. Nothing is set
        up while the devices are released either, nor for a TRV released on
        its own; taking them back looks again, and forgets what held a TRV
        back, so that look tries it.

        A TRV held back by an offset reset that could not be sent, or by a
        connection dropped during its tweak, is tried only once it, that
        offset entity or its remote-sensing sensor has updated its state
        since: any other look would meet the same cause and use up one of
        its attempts on it. A look skips a TRV whose attempt is under way,
        so an update that comes in before the attempt has ended starts
        none; the attempt then starts the next look itself once it has
        ended, which counts toward the bound like any other.
        """
        if self.devices_released:
            return
        for entity_id, trv in list(self.real_trvs.items()):
            # Maintenance can start while an earlier TRV of this pass is
            # being set up, so it is checked before every TRV.
            if self.in_maintenance:
                return
            if (
                not trv.awaiting_initialization
                or (
                    trv.initialization_held_back_on
                    and _held_back_unchanged(self, entity_id)
                )
                or entity_id in self._trvs_initializing
                or not is_trv_available(self, entity_id)
                or device_released(self, entity_id)
            ):
                continue
            self._trvs_initializing.add(entity_id)
            _LOGGER.info(
                "better_thermostat %s: TRV %s is available; initialising it",
                self.device_name,
                entity_id,
            )
            try:
                failed = await self._initialize_trvs([entity_id])
            except Exception:
                # A raise outside the steps that log their own failure ends
                # this attempt the same way a failed step does, so it counts
                # toward the bound instead of repeating on every report.
                _LOGGER.exception(
                    "better_thermostat %s: initialising TRV %s raised",
                    self.device_name,
                    entity_id,
                )
                failed = {entity_id}
            finally:
                self._trvs_initializing.discard(entity_id)
            if self.is_removed or self.real_trvs.get(entity_id) is not trv:
                return
            # Released while it was being set up, it is set up again once it
            # is taken back.
            if device_released(self, entity_id):
                continue
            if entity_id in failed:
                trv.failed_initialization_attempts += 1
                if (
                    trv.failed_initialization_attempts
                    < LATE_TRV_INITIALIZATION_ATTEMPTS
                ):
                    # The failed step has logged its own error; this line
                    # only says what happens next, so it stays below warning.
                    _LOGGER.info(
                        "better_thermostat %s: initialising TRV %s failed "
                        "(attempt %d of %d); it stays out of control and is "
                        "tried again on its next report or when valve "
                        "maintenance ends",
                        self.device_name,
                        entity_id,
                        trv.failed_initialization_attempts,
                        LATE_TRV_INITIALIZATION_ATTEMPTS,
                    )
                    if trv.initialization_held_back_on and not _held_back_unchanged(
                        self, entity_id
                    ):
                        # What held the TRV back updated while this attempt
                        # was under way, when a look skips the TRV, so no
                        # report is left to start the next one.
                        self._spawn_owned(
                            self._initialize_arrived_trvs(),
                            name=f"bt_initialize_arrived_trvs_{self.device_name}",
                        )
                    continue
                _LOGGER.warning(
                    "better_thermostat %s: initialising TRV %s failed %d "
                    "times; it is driven on defaults for what could not be "
                    "read, as at startup",
                    self.device_name,
                    entity_id,
                    trv.failed_initialization_attempts,
                )
            trv.failed_initialization_attempts = 0
            trv.awaiting_initialization = False
            self._refresh_temperature_range()
            self.async_write_ha_state()
            request_control_cycle(self)

    def _refresh_temperature_range(self) -> None:
        """Bound the room's range by the devices it reads, and its targets by that.

        The range is the one :meth:`_resolve_temperature_range` derives from
        the states :meth:`_collect_trv_states` collects, so a TRV that joins
        or leaves that set widens or narrows it. Both targets are then
        brought into the new range.
        """
        self._resolve_temperature_range(self._collect_trv_states())
        with change_cause(self, ChangeCause.RANGE):
            self.heat_target_temperature = self._bound_target_to_range(
                self.heat_target_temperature
            )
            if self.cool_target_temperature is not None:
                self.cool_target_temperature = self._bound_cool_target_to_range(
                    self.cool_target_temperature
                )
                self._enforce_cool_above_heat(regardless_of_hvac_mode=True)

    async def _startup_control_trvs(self) -> None:
        """Write the initial mode/setpoint/calibration to every TRV.

        Must run after the lifecycle gate has opened: while startup is
        running, decide() addresses no TRVs and a control cycle writes
        nothing. One observation and decision covers every TRV; without
        it each call would build its own snapshot and recorder entry.
        """
        try:
            cycle = compute_control_cycle(self)
        except Exception:
            _LOGGER.exception(
                "better_thermostat %s: ERROR computing the startup control cycle",
                self.device_name,
            )
            cycle = None
        for trv in self.real_trvs:
            _LOGGER.debug(
                "better_thermostat %s: controlling TRV %s...", self.device_name, trv
            )
            try:
                await asyncio.wait_for(
                    control_trv(self, trv, cycle=cycle),
                    timeout=STARTUP_CONTROL_BUDGET_S,
                )
                _LOGGER.debug(
                    "better_thermostat %s: TRV %s controlled", self.device_name, trv
                )
            except TimeoutError:
                _LOGGER.error(
                    "better_thermostat %s: Timeout controlling TRV %s",
                    self.device_name,
                    trv,
                )
            except Exception as exc:
                _LOGGER.error(
                    "better_thermostat %s: Error controlling TRV %s: %s",
                    self.device_name,
                    trv,
                    exc,
                    exc_info=True,
                )

    async def _post_grace_recheck(
        self,
        grace_until: datetime,
        recheck: Callable[[BetterThermostat], Awaitable[object]],
    ) -> None:
        """Re-run an availability check once a startup grace window elapses.

        During a startup grace window, availability checks defer their
        Home Assistant repair issue. This helper sleeps for the remaining
        grace time (if any) and runs the check again, so an entity that is
        still unavailable after the window surfaces a repair issue without
        waiting for the next unrelated trigger.

        Parameters
        ----------
        grace_until : datetime
            End of the grace window; a past instant runs the recheck
            immediately.
        recheck : Callable[[BetterThermostat], Awaitable[object]]
            Availability check coroutine function, invoked with this
            thermostat instance.
        """
        remaining = (grace_until - self.clock.now()).total_seconds()
        if remaining > 0:
            await wait_for_ha_timer(self.hass, remaining)
        if self.is_removed:
            return
        try:
            await recheck(self)
        except Exception:
            _LOGGER.warning(
                "better_thermostat %s: post-grace availability recheck failed",
                self.device_name,
                exc_info=True,
            )

    async def _finalize_startup(self) -> None:
        """Run post-init tasks: triggers, listeners, periodic jobs."""
        # The degraded-mode grace window is normally armed at the top of
        # startup(); arming here as well keeps the deadline in place before
        # the triggers below run their degraded checks.
        degraded_grace_until = _arm_degraded_grace(self)
        # Likewise give critical (TRV) entities a short grace before raising
        # ``missing_entity`` repairs; cloud-backed valves (Tado, etc.) can lag
        # behind HA startup and would otherwise produce dismissable noise.
        self._critical_grace_until = self.clock.now() + STARTUP_CRITICAL_GRACE_PERIOD
        # Wait for critical entities (TRVs) with increasing retry delays before
        # any startup path can raise a missing_entity repair issue.  Both
        # _trigger_time and _trigger_check_weather below call
        # check_critical_entities internally, so the retry must complete first.
        # Cloud-backed valves (e.g. Tado) often initialise later than Home
        # Assistant itself; without this wait a single immediate check reports a
        # false-positive that lingers in the repair dashboard even after the
        # valve comes online.
        await await_critical_entities(self)
        if self.is_removed:
            return
        _LOGGER.debug(
            "better_thermostat %s: checking critical entities...", self.device_name
        )
        await check_critical_entities(self)

        # The retry schedule above finishes before the critical grace window
        # ends, so a TRV that is still missing defers its repair issue. Re-run
        # the check once the grace window has elapsed; otherwise the issue
        # only appears when some later event happens to trigger a check.
        self._spawn_owned(
            self._post_grace_recheck(
                self._critical_grace_until, check_critical_entities
            ),
            name=f"bt_post_grace_critical_{self.device_name}",
        )

        _LOGGER.debug("better_thermostat %s: triggering time...", self.device_name)
        await self._trigger_time(None)
        _LOGGER.debug(
            "better_thermostat %s: triggering check weather...", self.device_name
        )
        await self._trigger_check_weather(None)
        _LOGGER.debug("better_thermostat %s: startup finishing...", self.device_name)
        # The transition to STARTING carries the degraded-grace deadline that
        # was armed when startup began; the first control cycle right below
        # already runs a lifecycle tick, which promotes STARTING to RUNNING
        # as soon as no grace deadline is set.
        self.kernel_state = replace(
            self.kernel_state,
            lifecycle=lifecycle_startup_finished(
                self.kernel_state.lifecycle, grace_until=self._degraded_grace_until
            ),
        )
        # The targets, mode and preset startup filled in are where the room
        # starts from. From here on calls and device reports move them again,
        # and every move is recorded.
        limit_to_return_setting(self)
        self._start_recording_changes()
        if has_presence_source(self):
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [*self.person_entity_ids, *self.presence_sensor_entity_ids],
                    partial(on_presence_source, self),
                )
            )
        step_presence(self)
        self.end_boost_when_over()
        await self._startup_control_trvs()
        # The schedule is in place before the first state goes out, so the
        # published date is the one that holds.
        maint_trvs = _seed_maintenance_schedule(self)
        self._available = True
        self.async_write_ha_state()

        if isinstance(self.all_trvs, list):
            # The via device link is single-valued: binding every TRV rewrites
            # the same BT device row, leaving it attached only to the last
            # valve. Only bind when there is exactly one TRV; skip for
            # multi-TRV setups.
            trv_ids = [
                trv_config.get("trv")
                for trv_config in self.all_trvs
                if trv_config.get("trv")
            ]
            if len(trv_ids) == 1:
                await async_bind_trv_device(
                    self.hass, self._unique_id, trv_ids[0], self._config_entry_id
                )

        _LOGGER.debug("better_thermostat %s: waiting 15s...", self.device_name)
        await wait_for_ha_timer(self.hass, 15)
        _LOGGER.debug(
            "better_thermostat %s: finding battery entities...", self.device_name
        )

        # The battery scan below reads all_entities, so every configured
        # device has to be registered before it runs. The cooler, the outdoor
        # sensor and the flow sensor are the ones no earlier init step
        # registers.
        if self.cooler_entity_id is not None:
            self.all_entities[self.cooler_entity_id] = None
        if self.outdoor_sensor_entity_id is not None:
            self.all_entities[self.outdoor_sensor_entity_id] = None
        if self.flow_sensor_entity_id is not None:
            self.all_entities[self.flow_sensor_entity_id] = None

        # try to find battery entities for all related entities
        for entity in self.all_entities:
            battery_id = await find_battery_entity(self, entity)
            if battery_id is not None:
                self.devices_states[entity] = {
                    "battery_id": battery_id,
                    "battery": None,
                }

        if self.is_removed:
            return

        # Add listener
        if self.outdoor_sensor_entity_id is not None:
            self.async_on_remove(
                async_track_time_change(
                    self.hass,
                    partial(
                        self._start_owned_timer_work,
                        self._trigger_time,
                        "bt_outdoor_tick",
                    ),
                    5,
                    0,
                    0,
                )
            )

        # Wait for optional sensors with increasing retry delays before
        # entering degraded mode (see await_optional_sensors for details).
        # During the startup grace window (armed above, carried by the
        # lifecycle region), a transition into degraded mode is logged at
        # DEBUG and the HA repair issue is deferred — slow cloud integrations
        # get time to come online before the user sees a warning.
        await await_optional_sensors(self)
        # That wait can run for the better part of a minute and gives the
        # entity up on its own once the removal starts, so the removal is
        # read here rather than after the two steps below: a degraded-mode
        # evaluation writes entity state, and the recheck outlives the call
        # that starts it.
        if self.is_removed:
            return
        await check_and_update_degraded_mode(self)

        self._spawn_owned(
            self._post_grace_recheck(
                degraded_grace_until, check_and_update_degraded_mode
            ),
            name=f"bt_post_grace_degraded_{self.device_name}",
        )

        if self.is_removed:
            return

        _LOGGER.debug(
            "better_thermostat %s: registering periodic tasks...", self.device_name
        )
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                partial(
                    self._start_owned_timer_work,
                    self._trigger_check_weather,
                    "bt_weather_tick",
                ),
                timedelta(hours=1),
            )
        )

        # Periodic 5-minute tick: only enable when balance is configured
        balance_modes = {"heuristic", "pid"}
        active_balance_modes = set()
        active_calibration_modes = set()
        try:
            for trv in self.real_trvs.values():
                advanced = trv.advanced

                balance_value = advanced.get("balance_mode", "")
                if isinstance(balance_value, str):
                    balance_mode = balance_value.lower()
                    if balance_mode in balance_modes:
                        active_balance_modes.add(balance_mode)

                calibration_mode = configured_calibration_mode(advanced)
                if calibration_mode is not None and calibration_mode in (
                    CalibrationMode.DEFAULT,
                    CalibrationMode.MPC_CALIBRATION,
                    CalibrationMode.MPC_V2_CALIBRATION,
                    CalibrationMode.TPI_CALIBRATION,
                    CalibrationMode.PID_CALIBRATION,
                ):
                    active_calibration_modes.add(calibration_mode.value)
        except Exception:
            # The ladder tick below does not depend on these modes; a failed
            # read costs only the recompute tick.
            _LOGGER.warning(
                "better_thermostat %s: could not read the balance and "
                "calibration modes; the recompute tick stays off",
                self.device_name,
                exc_info=True,
            )
            active_balance_modes = set()
            active_calibration_modes = set()

        # Every configuration evaluates the degradation ladder every
        # LADDER_TICK_S, which is shorter than both of its windows. A sensor
        # that stops reporting produces no events, so this tick is what
        # commits its rung.
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                partial(
                    self._start_owned_timer_work,
                    self._availability_tick,
                    "bt_ladder_tick",
                ),
                timedelta(seconds=LADDER_TICK_S),
            )
        )

        # The five-minute recompute only runs for a balance or calibration
        # mode that needs it; every run queues a control cycle.
        recomputes = bool(active_balance_modes or active_calibration_modes)
        if recomputes:
            self.async_on_remove(
                async_track_time_interval(
                    self.hass,
                    partial(
                        self._start_owned_timer_work,
                        self._trigger_time,
                        "bt_periodic_tick",
                    ),
                    timedelta(seconds=CONTROL_TICK_S),
                )
            )
        _LOGGER.debug(
            "better_thermostat %s: ladder tick every %ds, recompute tick %s "
            "(balance_modes=%s calibration_modes=%s)",
            self.device_name,
            LADDER_TICK_S,
            "enabled" if recomputes else "disabled",
            sorted(active_balance_modes),
            sorted(active_calibration_modes),
        )

        # Valve maintenance is orthogonal to balance/calibration: enable its
        # tick whenever at least one TRV has it turned on.
        if maint_trvs:
            self.async_on_remove(
                async_track_time_interval(
                    self.hass,
                    partial(
                        self._start_owned_timer_work,
                        self._maintenance_tick,
                        "bt_maintenance_tick",
                    ),
                    timedelta(minutes=5),
                )
            )
            _LOGGER.debug(
                "better_thermostat %s: valve maintenance tick enabled (5min), first run at %s",
                self.device_name,
                self.kernel_state.maintenance.next_due,
            )
        else:
            _LOGGER.debug(
                "better_thermostat %s: valve maintenance tick skipped (no TRV enabled)",
                self.device_name,
            )

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self.sensor_entity_id], self._trigger_temperature_change
            )
        )
        await self._hand_over_room_sensor_state()
        if self.humidity_sensor_entity_id is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self.humidity_sensor_entity_id],
                    self._trigger_humidity_change,
                )
            )
            await self._hand_over_humidity_state()
        if self._async_unsub_state_changed is None:
            self._async_unsub_state_changed = async_track_state_change_event(
                self.hass, self.entity_ids, self._trigger_trv_change
            )
            self.async_on_remove(self._async_unsub_state_changed)
        # A TRV startup went ahead without may have come back before the
        # listener above existed, and a TRV that has come back does not
        # necessarily report again soon.
        await self._initialize_arrived_trvs()
        if self.window_sensor_entity_id is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self.window_sensor_entity_id],
                    self._trigger_window_change,
                )
            )
        if self.door_sensor_entity_id is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self.door_sensor_entity_id], self._trigger_door_change
                )
            )
        await self._hand_over_contact_states()
        if self.cooler_entity_id is not None:
            _shared_entity_id = dual_role_entity_id(self)
            if _shared_entity_id is None:
                self.async_on_remove(
                    async_track_state_change_event(
                        self.hass, [self.cooler_entity_id], self._trigger_cooler_change
                    )
                )
            else:
                # A device that carries both roles is already tracked as a
                # thermostat, and one device reporting into two handlers means
                # each handler reads the other channel's write as a user press.
                # The TRV handler is the one that survives: it is the only
                # reader of the device's internal temperature, its model
                # quirks, its valve and its mode, and it files a reported
                # setpoint under whichever channel drives the device.
                _LOGGER.info(
                    "better_thermostat %s: %s is configured as both the "
                    "thermostat and the cooler; one channel drives it per "
                    "cycle and its reports are handled as a thermostat's",
                    self.device_name,
                    _shared_entity_id,
                )
            # A cool target still unknown here means the earlier read of the
            # cooler setpoint yielded nothing: the cooler published no state
            # yet, or the state it published carried no readable setpoint. An
            # unknown cool target holds control_cooler() at OFF on every cycle,
            # and the event handler only ever sees a cooler that changes state
            # again. The subscription above is live from this point on, so this
            # is the last moment a state that never changes again can still be
            # read. It names itself rather than the startup it runs under, so a
            # conversion this read cannot complete is not attributed to the
            # earlier one.
            with change_cause(
                self,
                ChangeCause.COOLER,
                device_report=True,
                entity_id=self.cooler_entity_id,
            ):
                seeded = self._seed_cool_target_from_cooler("_finalize_startup()")
            if seeded and self.bt_hvac_mode != HVACMode.OFF:
                # A thermostat that is off has nothing to act on: the target is
                # stored for the first cycle after it is switched on, and that
                # switch requests a cycle of its own.
                request_control_cycle(self)
        if self.control_thermostat_entity_id is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self.control_thermostat_entity_id],
                    self._trigger_control_thermostat_change,
                )
            )
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    SIGNAL_TARGET_CHANGED.format(self.unique_id),
                    self._on_target_changed,
                )
            )
            # The signal reports moves only; this is where it starts from.
            self._on_target_changed()
        if self.outdoor_sensor_entity_id is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self.outdoor_sensor_entity_id],
                    self._trigger_outdoor_change,
                )
            )
        if self.availability_guard_entity_id is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self.availability_guard_entity_id],
                    self._trigger_availability_guard_change,
                )
            )
        # One keepalive right away, so a TRV that mirrors the room temperature
        # has it before the first interval elapses.
        try:
            _LOGGER.debug(
                "better_thermostat %s: creating keepalive task...", self.device_name
            )
            self._spawn_owned(
                self._external_temperature_keepalive(),
                name=f"bt_ext_temp_keepalive_{self.device_name}",
            )
        except Exception as exc:
            _LOGGER.error(
                "better_thermostat %s: Failed to create external temperature keepalive task: %s",
                self.device_name,
                exc,
                exc_info=True,
            )
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                partial(
                    self._start_owned_timer_work,
                    self._external_temperature_keepalive,
                    "bt_ext_temp_keepalive",
                ),
                EXTERNAL_TEMPERATURE_KEEPALIVE_INTERVAL,
            )
        )
        # Start periodic EMA update (every minute)
        _LOGGER.debug("better_thermostat %s: starting EMA timer...", self.device_name)
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                partial(
                    self._start_owned_timer_work,
                    self._async_update_ema_periodic,
                    "bt_ema_tick",
                ),
                timedelta(minutes=1),
            )
        )
        # Periodic reconciliation: heal lost writes by re-converging the
        # devices onto the kernel's intent.
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                partial(
                    self._start_owned_timer_work,
                    self._reconcile_tick,
                    "bt_reconcile_tick",
                ),
                timedelta(minutes=5),
            )
        )
        _LOGGER.info("better_thermostat %s: startup completed.", self.device_name)
        self.async_write_ha_state()
        await self.async_update_ha_state(force_refresh=True)

    async def _hand_over_room_sensor_state(self) -> None:
        """Hand the room sensor's current reading to the temperature filter.

        The sensor's changes reach the room through its listener, and a
        change the sensor published before the listener existed never does.
        Startup may have taken the TRV temperature because the sensor had no
        reading when it was read, and a sensor that reports once and then
        stays settled may not publish again for a long time. A usable reading
        the room is not on yet is therefore handed over the way the listener
        hands one over, behind any reading the listener has already queued.
        """
        sensor_entity_id = self.sensor_entity_id
        sensor_state = self.hass.states.get(sensor_entity_id)
        reading = room_sensor_reading(self, sensor_state)
        if sensor_state is None or reading is None:
            return
        if round(reading, 2) == round(self.room_temperature, 2):
            return
        await self._trigger_temperature_change(
            Event(
                EVENT_STATE_CHANGED,
                EventStateChangedData(
                    entity_id=sensor_entity_id, old_state=None, new_state=sensor_state
                ),
                context=sensor_state.context,
            )
        )

    async def _hand_over_humidity_state(self) -> None:
        """Read the humidity sensor again once its listener exists.

        Startup reads the humidity once, well before the listener is
        registered, and a sensor that changed in between may not publish
        again for a long time. The current reading is therefore taken the
        way the listener takes one.
        """
        humidity_entity_id = self.humidity_sensor_entity_id
        if humidity_entity_id is None:
            return
        humidity_state = self.hass.states.get(humidity_entity_id)
        if humidity_state is None:
            return
        await self._trigger_humidity_change(
            Event(
                EVENT_STATE_CHANGED,
                EventStateChangedData(
                    entity_id=humidity_entity_id,
                    old_state=None,
                    new_state=humidity_state,
                ),
                context=humidity_state.context,
            )
        )

    async def _hand_over_contact_states(self) -> None:
        """Hand the window and door sensors' current states to their regions.

        The regions are seeded from the sensors when startup begins, and the
        listeners exist only from the end of startup on. A window opened or
        closed in between publishes no further change, so a state that
        disagrees with its region is handed over the way the listener hands
        one over, debounce delays included. A state the handler does not
        recognize is handed over as well, though it reads as closed: the
        handler raises the repair issue for it.
        """
        for entity_id, region, trigger in (
            (
                self.window_sensor_entity_id,
                self.kernel_state.window,
                trigger_window_change,
            ),
            (self.door_sensor_entity_id, self.kernel_state.door, trigger_door_change),
        ):
            if entity_id is None:
                continue
            contact_state = self.hass.states.get(entity_id)
            if contact_state is None:
                continue
            recognized = contact_state.state in (
                *OPEN_WORDS,
                *CLOSED_WORDS,
                *INACTIVE_WORDS,
            )
            if recognized and (
                _contact_reads_open(contact_state) == region.effective_open
            ):
                continue
            await trigger(
                self,
                Event(
                    EVENT_STATE_CHANGED,
                    EventStateChangedData(
                        entity_id=entity_id, old_state=None, new_state=contact_state
                    ),
                    context=contact_state.context,
                ),
            )

    async def _reconcile_tick(self, now: datetime | None = None) -> None:
        """Periodic reconciliation tick (see controlling.reconcile_tick)."""
        await reconcile_tick(self, now)
        # No control cycle writes the control thermostat, so a write it lost
        # is repeated here.
        await sync_control_thermostat(self)

    async def _maintenance_tick(self, event: datetime | None = None) -> None:
        """Periodic maintenance tick: runs valve exercise when due and enabled."""
        # quick availability check - only critical entities needed for maintenance
        try:
            # The ladder has to keep stepping and the repair issues have to
            # stay current, but neither decides this run. A head that reports
            # nothing gets no snapshot and stays out of the exercise; the
            # valves that do answer still need theirs, and a valve left
            # unmoved for a season is what this tick exists to prevent.
            await check_and_update_degraded_mode(self)
            await check_critical_entities(self)
        except Exception:
            _LOGGER.debug(
                "better_thermostat %s: maintenance availability check failed; "
                "skipping this tick",
                self.device_name,
                exc_info=True,
            )
            return

        now = self.clock.now()
        if self.kernel_state.maintenance.is_blocking(self.clock.monotonic()):
            return

        # Check if any TRV actually has maintenance enabled. A released TRV
        # is not exercised; a run that would exercise released TRVs only
        # waits for them like one of a released room.
        enabled = collect_maintenance_trvs(self.real_trvs)
        trvs_to_service = [
            entity_id for entity_id in enabled if not device_released(self, entity_id)
        ]

        region = maintenance_evaluate_tick(
            self.kernel_state.maintenance,
            now,
            window_open=self.contact_open,
            has_enabled_trvs=bool(trvs_to_service),
            sleep_is_quiet=self.sleep_is_quiet,
            devices_released=self.devices_released
            or (bool(enabled) and not trvs_to_service),
        )
        self.kernel_state = replace(self.kernel_state, maintenance=region)

        if not isinstance(region, MaintenanceDue):
            return

        # Run maintenance asynchronously (don't block the tick)
        self._spawn_owned(
            self._run_valve_maintenance(trvs_to_service),
            name=f"bt_valve_maintenance_{self.device_name}",
        )

    async def _run_valve_maintenance(self, trvs: list[str]) -> None:
        """Perform valve exercise: open fully, then close, restore state, and reschedule.

        Manages state flags (ignore_states, in_maintenance,
        ignore_trv_states, control_queue) around the pure maintenance
        logic in ``utils.valve_maintenance``.
        """
        region = self.kernel_state.maintenance
        if region.is_blocking(self.clock.monotonic()):
            return
        if not isinstance(region, MaintenanceDue):
            # Direct invocation (service call / tests): arm before starting.
            region = MaintenanceDue(
                next_due=region.next_due,
                last_anomaly_run_monotonic=region.last_anomaly_run_monotonic,
                anomaly_run_pending=(
                    isinstance(region, MaintenanceIdle) and region.anomaly_run_pending
                ),
            )
        self.kernel_state = replace(
            self.kernel_state,
            maintenance=maintenance_start_run(region, self.clock.monotonic()),
        )
        # Suppress control loop briefly to prevent interference during maintenance
        self.ignore_states = True
        previous_commanded: dict[str, float | None] = {
            entity_id: self.real_trvs[entity_id].commanded_setpoint
            for entity_id in trvs
            if entity_id in self.real_trvs
        }
        setpoint_serviced: set[str] = set()
        mode_serviced: set[str] = set()
        snapshot_setpoints: dict[str, float | None] = {}
        last_maintenance_setpoint: dict[str, float] = {}
        last_completed_setpoint: dict[str, float] = {}
        maintenance_completed = False

        try:
            publish_kernel_verdict(self)
            # Set per-TRV guard
            for entity_id in trvs:
                try:
                    self.real_trvs[entity_id].ignore_trv_states = True
                except KeyError, TypeError:
                    pass

            # Build snapshots. A TRV that publishes no state, or one whose
            # state names no mode to restore, gets none and stays out of the
            # run below.
            infos = build_trv_snapshots(
                self.real_trvs,
                trvs,
                self.hass.states.get,
                self.device_name,
                read_setpoint=lambda state: attr_to_celsius(
                    self, state, "temperature", None, "valve maintenance"
                ),
            )
            snapshot_setpoints = {
                info.entity_id: getattr(info, "setpoint", None) for info in infos
            }
            serviced_ids = {info.entity_id for info in infos}

            # Release guard for the TRVs that got no snapshot
            for entity_id in trvs:
                if entity_id not in serviced_ids:
                    try:
                        self.real_trvs[entity_id].ignore_trv_states = False
                    except KeyError, TypeError:
                        pass

            # Bind adapter callbacks to self. A run under way when the
            # devices or one TRV are released goes on without writing to
            # them: from then on they are the user's, the restore at the end
            # included.
            # Every write takes the control lock. A control cycle that was
            # writing to a TRV when maintenance started holds it for all of
            # that TRV's writes and reads back the setpoint it sent, so an
            # exercise command goes out only after them. A TRV still waiting
            # for the lock then stands down, see control_trv().
            async def _set_valve(entity_id: str, percent: int) -> bool:
                try:
                    async with self._temperature_lock:
                        if device_released(self, entity_id):
                            return False
                        return await adapter_set_valve(self, entity_id, percent)
                except Exception:
                    _LOGGER.debug(
                        "better_thermostat %s: maintenance valve set failed for %s",
                        self.device_name,
                        entity_id,
                        exc_info=True,
                    )
                    return False

            async def _set_temperature(entity_id: str, temperature: float) -> None:
                async with self._temperature_lock:
                    if device_released(self, entity_id):
                        return
                    setpoint_serviced.add(entity_id)
                    trv = self.real_trvs[entity_id]
                    restore_target = snapshot_setpoints.get(entity_id)
                    if restore_target is None:
                        restore_target = previous_commanded.get(entity_id)
                    try:
                        await adapter_set_temperature(self, entity_id, temperature)
                    finally:
                        written = trv.commanded_setpoint
                        if written is not None and (
                            restore_target is None
                            or abs(written - restore_target) > SETPOINT_MATCH_TOLERANCE
                        ):
                            last_maintenance_setpoint[entity_id] = written
                    if trv.commanded_setpoint is not None:
                        last_completed_setpoint[entity_id] = trv.commanded_setpoint

            async def _set_mode(entity_id: str, mode: str) -> None:
                async with self._temperature_lock:
                    if device_released(self, entity_id):
                        return
                    mode_serviced.add(entity_id)
                    await write_hvac_mode(self, entity_id, mode)

            # Run 2× open/close + restore
            await run_valve_maintenance(
                infos,
                set_valve_fn=_set_valve,
                set_temperature_fn=_set_temperature,
                set_hvac_mode_fn=_set_mode,
                get_state=self.hass.states.get,
                device_name=self.device_name,
                wait_fn=partial(wait_for_ha_timer, self.hass),
            )
            maintenance_completed = True

            # Release per-TRV guard for serviced TRVs
            for entity_id in serviced_ids:
                try:
                    self.real_trvs[entity_id].ignore_trv_states = False
                except KeyError, TypeError:
                    pass

            # Schedule next run
            next_due = compute_next_maintenance(self.real_trvs, trvs)
            self.kernel_state = replace(
                self.kernel_state,
                maintenance=maintenance_reschedule(
                    self.kernel_state.maintenance, next_due
                ),
            )
            _LOGGER.info(
                "better_thermostat %s: next valve maintenance at %s",
                self.device_name,
                next_due,
            )
        finally:
            control_needed = self._control_needed_after_maintenance
            self._control_needed_after_maintenance = False
            self.kernel_state = replace(
                self.kernel_state,
                maintenance=maintenance_finish_run(
                    self.kernel_state.maintenance,
                    self.kernel_state.maintenance.next_due,
                ),
            )
            # Release every TRV guard even if maintenance raised before the
            # serviced-TRV cleanup above; a lingering guard suppresses future
            # TRV updates. The setpoints maintenance moved are its own, so none
            # of them is left for the end of a cycle to read as a turn.
            for entity_id in trvs:
                try:
                    trv = self.real_trvs[entity_id]
                except KeyError, TypeError:
                    continue
                trv.ignore_trv_states = False
                trv.forget_held_reports()
                if not maintenance_completed and entity_id in setpoint_serviced:
                    previous = previous_commanded.get(entity_id)
                    restored_target = snapshot_setpoints.get(entity_id)
                    if restored_target is None:
                        restored_target = previous
                    unconfirmed_setpoint = last_maintenance_setpoint.get(entity_id)
                    if (
                        unconfirmed_setpoint is not None
                        and not device_released(self, entity_id)
                        and not _maintenance_restore_confirmed(
                            self,
                            entity_id,
                            restored_target,
                            last_completed_setpoint.get(entity_id),
                        )
                    ):
                        trv.remember_setpoint_echo(unconfirmed_setpoint)
                    trv.commanded_setpoint = previous
            if maintenance_completed:
                task_manager = getattr(self, "task_manager", None)
                for entity_id in setpoint_serviced:
                    trv = self.real_trvs.get(entity_id)
                    if (
                        trv is None
                        or device_released(self, entity_id)
                        or trv.commanded_setpoint is None
                        or task_manager is None
                    ):
                        continue
                    write_id = trv.remember_setpoint_written(trv.commanded_setpoint)
                    trv.target_temperature_received = False
                    task_manager.create_task(
                        check_target_temperature(
                            self, entity_id, write_id, trv.commanded_setpoint
                        ),
                        name=f"bt_check_target_temp_{entity_id}",
                    )
                for entity_id in mode_serviced:
                    trv = self.real_trvs.get(entity_id)
                    if (
                        trv is None
                        or device_released(self, entity_id)
                        or trv.last_hvac_mode is None
                        or trv.system_mode_received is not True
                        or task_manager is None
                    ):
                        continue
                    trv.system_mode_received = False
                    task_manager.create_task(
                        check_system_mode(self, entity_id),
                        name=f"bt_check_system_mode_{entity_id}",
                    )
            # Always release ignore_states after maintenance.
            # If we restore a previous True here, the control_queue loop can get
            # stuck sleeping forever and never consume queued control actions.
            self.ignore_states = False
            publish_kernel_verdict(self)

            # A TRV startup went ahead without that came back meanwhile was
            # left alone, and it does not necessarily report again soon.
            self._spawn_owned(
                self._initialize_arrived_trvs(),
                name=f"bt_initialize_arrived_trvs_{self.device_name}",
            )

            # Trigger one control cycle after maintenance so BT immediately
            # resumes with the latest window/temperature/target states.
            if control_needed or self.bt_hvac_mode != HVACMode.OFF:
                try:
                    request_control_cycle(self)
                except Exception:
                    # This is the last statement of the ``finally``: an
                    # exception leaving here replaces the one the maintenance
                    # run is propagating, so the kick reports and stops.
                    _LOGGER.debug(
                        "better_thermostat %s: control cycle request after "
                        "maintenance failed",
                        self.device_name,
                        exc_info=True,
                    )

    # -- Unified state persistence helpers ------------------------------------

    def _hydrate_thermal_from_state(self) -> None:
        """Apply persisted thermal stats and filter state to the entity.

        The StateManager is the persistence authority; the RestoreEntity
        attributes only serve as a one-time migration fallback.
        """
        if not self.state_loaded:
            return
        stored_thermal = self.state_mgr.clamped_thermal()
        if stored_thermal.heating_power is not None:
            self.heating_power = stored_thermal.heating_power
        if stored_thermal.heat_loss_rate is not None:
            self.heat_loss_rate = stored_thermal.heat_loss_rate
        if stored_thermal.cooling_time_constant_minutes is not None:
            self.cooling_time_constant_minutes = (
                stored_thermal.cooling_time_constant_minutes
            )
        # The filter state is as old as the downtime that followed it. The
        # EMA comes back stamped with the time it was last updated at, so
        # the first live reading is blended in over the real interval and a
        # long stop hands the filter to that reading. A slope only describes
        # the room while the EMA it came from is still current. Without a
        # stamp the age is unknown, and startup seeds both from the live
        # reading instead.
        filters = self.state_mgr.filters
        recorded_at = filters.room_temperature_ema_recorded_at
        if filters.room_temperature_ema is None or recorded_at is None:
            return
        age_seconds = max(0.0, self.clock.utcnow().timestamp() - recorded_at)
        self.room_temperature_ema = filters.room_temperature_ema
        self.room_temperature_filtered = round(filters.room_temperature_ema, 2)
        self._room_temperature_ema_monotonic = self.clock.monotonic() - age_seconds
        if (
            filters.temperature_slope is not None
            and age_seconds <= self.room_temperature_ema_tau_seconds
        ):
            self.temperature_slope = filters.temperature_slope

    @override
    def _extra_restore_data(self) -> dict[str, object]:
        """Save the running absence next to the state it goes with."""
        extra = super()._extra_restore_data()
        if has_presence_source(self):
            extra["absence"] = absence_to_save(self)
        return extra

    def _restore_night_setback(self) -> None:
        """Put the stored night setback into the kernel state once it is loaded."""
        if not self.state_loaded:
            return
        self.kernel_state = replace(
            self.kernel_state, night_setback=self.state_mgr.night_setback
        )

    def _restore_heating_shortfall(self) -> None:
        """Hand the stored heating shortfall to the tracker once it is loaded."""
        if not self.state_loaded:
            return
        self.anomaly_evidence.restore_heating_shortfall(
            self.state_mgr.heating_shortfall
        )

    def _record_runtime_to_state(self) -> None:
        """Push what the entity holds and a restart needs into the StateManager."""
        self.state_mgr.record_presence(presence_memory(self))
        self.state_mgr.record_thermal(
            ThermalStats(
                heating_power=self.heating_power,
                heat_loss_rate=self.heat_loss_rate,
                cooling_time_constant_minutes=self.cooling_time_constant_minutes,
            )
        )
        ema_monotonic = self._room_temperature_ema_monotonic
        self.state_mgr.record_filters(
            FilterState(
                room_temperature_ema=self.room_temperature_ema,
                temperature_slope=self.temperature_slope,
                room_temperature_ema_recorded_at=None
                if ema_monotonic is None
                else self.clock.utcnow().timestamp()
                - (self.clock.monotonic() - ema_monotonic),
            )
        )
        self.state_mgr.record_heating_shortfall(self.anomaly_evidence.heating_shortfall)

    @callback
    def schedule_save_state(self, delay_seconds: float = 15.0) -> None:
        """Schedule a coalesced persist of unified state.

        Delegates to the Store's delayed save: the runtime values are
        recorded at write time, a pending save is flushed on Home
        Assistant's final-write event (normal shutdown), and repeated
        triggers cannot starve the write.
        """
        if not self.state_loaded:
            return
        self.state_mgr.schedule_delay_save(
            pre_save=self._record_runtime_to_state, delay_seconds=delay_seconds
        )

    async def calculate_heating_power(self) -> None:
        """Learn effective heating power (°C/min) from completed heating cycles.

        Delegates to :class:`HeatingPowerTracker` and handles HA side-effects.
        """
        current_action = self._compute_hvac_action()
        outdoor_temperature = self._get_outdoor_temperature()

        result = self._heating_tracker.update(
            self.room_temperature,
            current_action,
            self.clock.utcnow(),
            heat_target_temperature=regulation_target(self),
            outdoor_temperature=outdoor_temperature,
            # A valve that rests holds the room for hours, and one that rests
            # closed gives nothing while another TRV heats: neither is a
            # measure of how fast the room warms up.
            learning_paused=self.lasting_learning_held
            or (current_action == HVACAction.HEATING and bool(resting_commands(self))),
        )

        if result.action_changed:
            self.old_attr_hvac_action = result.current_action
            self.attr_hvac_action = result.current_action

        if result.cycle_result is not None or result.action_changed:
            if result.cycle_result and result.cycle_result.power_changed:
                self.schedule_save_state()
            self.async_write_ha_state()

    async def calculate_heat_loss(self) -> None:
        """Learn effective heat loss (°C/min) during idle cooling periods.

        Delegates to :class:`HeatLossTracker` and handles HA side-effects.
        """
        current_action = self._compute_hvac_action()

        result = self._loss_tracker.update(
            self.room_temperature,
            current_action,
            self.clock.utcnow(),
            learning_paused=self.lasting_learning_held,
            outdoor_temperature=self._get_outdoor_temperature(),
        )

        if result.cycle_result is not None:
            self.async_write_ha_state()
            if result.cycle_result.loss_changed:
                self.schedule_save_state()

    def _get_outdoor_temperature(self) -> float | None:
        """Resolve the outdoor temperature heating-power learning works with.

        Reads it the way the calibration does: the outdoor sensor while it
        reports a number, the weather entity's temperature otherwise.
        """
        try:
            return _get_current_outdoor_temperature(self)
        except AttributeError:
            _LOGGER.debug(
                "better_thermostat %s: outdoor temperature could not be read "
                "(outdoor sensor %s, weather entity %s)",
                self.device_name,
                self.outdoor_sensor_entity_id,
                self.weather_entity_id,
                exc_info=True,
            )
        return None

    @callback
    def set_learning_paused(self, paused: bool) -> None:
        """Pause or resume learning, and publish the new state.

        The learners hold from now on. They resume at the end of the next
        control cycle, which is requested here: that cycle still holds and
        restarts every learning interval, so the first one evaluated after
        the pause starts after it.

        Parameters
        ----------
        paused : bool
            whether learning is paused
        """
        if paused == self.learning_paused:
            return
        self.learning_paused = paused
        self.learning_pause_changes += 1
        if paused:
            self.learning_held = True
        else:
            request_control_cycle(self)
        _LOGGER.info(
            "better_thermostat %s: learning %s",
            self.device_name,
            "paused" if paused else "resumed",
        )
        self.async_write_ha_state()

    @callback
    def set_anomaly_detection(self, enabled: bool) -> None:
        """Enable or disable sensorless anomaly detection, and publish the new state.

        Parameters
        ----------
        enabled : bool
            Whether sensorless anomaly detection is enabled.
        """
        if self.kernel_state.anomaly_detection == enabled:
            return
        pre_state = self.kernel_state
        if enabled:
            post_state = replace(pre_state, anomaly_detection=True)
        else:
            post_state = replace(
                pre_state,
                anomaly_detection=False,
                anomaly=AnomalyState(),
                night_setback=NightSetbackState(),
            )
            self.anomaly_evidence.reset()
            store_night_setback(self, pre_state.night_setback, post_state.night_setback)
        self.kernel_state = post_state
        if not enabled and self._anomaly_followup_task is not None:
            if not self._anomaly_followup_task.done():
                self._anomaly_followup_task.cancel()
            self._anomaly_followup_task = None
            self._anomaly_followup_due = None
        if not enabled:
            sync_anomaly_repairs_and_actions(self, None, pre_state, post_state)
        if not self.startup_running:
            request_control_cycle(self)
        _LOGGER.info(
            "better_thermostat %s: anomaly detection %s",
            self.device_name,
            "enabled" if enabled else "disabled",
        )
        if self.hass is not None:
            self.async_write_ha_state()
            # Whether detection is on is no attribute of the thermostat, so
            # the entities that show the detection are told of the switch.
            announce_learned_state(self.hass, self._unique_id)

    @callback
    def set_anomaly_suppression(self, enabled: bool) -> None:
        """Enable or disable suspected-window heating suppression.

        Parameters
        ----------
        enabled : bool
            Whether suspected-window suppression is enabled.
        """
        if self.kernel_state.anomaly_suppression == enabled:
            return
        self.kernel_state = replace(self.kernel_state, anomaly_suppression=enabled)
        if not self.startup_running:
            request_control_cycle(self)
        _LOGGER.info(
            "better_thermostat %s: suspected-window suppression %s",
            self.device_name,
            "enabled" if enabled else "disabled",
        )
        if self.hass is not None:
            self.async_write_ha_state()

    @property
    def contact_open(self) -> bool:
        """Return True when an open window or door suppresses heating.

        Both sensor kinds suppress heating once their debounce delay has
        passed, as long as window detection is on; this is the combined
        flag the control logic gates on, the same one ``decide()`` reads.
        """
        return self.kernel_state.window_detection and self.contact_sensed_open

    @property
    def contact_sensed_open(self) -> bool:
        """Return True when a window or door contact is confirmed open.

        Unlike :attr:`contact_open` it holds with window detection off as
        well: an open window still drives the room's temperature.
        """
        return self.window_open or self.door_open

    @property
    def airing_holds_learning(self) -> bool:
        """Return True while a contact is open or the room recovers from it.

        Like :attr:`contact_sensed_open` it holds with window detection off
        as well. An opening that its open delay has not confirmed yet counts
        too.
        """
        return self.contact_recovery.holds_learning(self.clock.monotonic())

    @property
    def lasting_learning_held(self) -> bool:
        """Return whether the learners of lasting values hold what they learned.

        They hold with :attr:`learning_held` and while
        :attr:`airing_holds_learning`. The values PID and MPC v2 regulate
        with (MPC v2's disturbance estimate and the error integrals) read
        ``learning_held`` alone: they are how the heating answers the room,
        so holding them after an airing would change the valve. MPC
        Predictive has no such split. It plans with the gain it learned, so
        holding that gain can change its valve until the room has recovered.
        """
        return self.learning_held or self.airing_holds_learning

    @property
    def learning_interval_held(self) -> bool:
        """Return whether the time since the last control cycle teaches nothing.

        For a learner that measures from one cycle to the next. The first
        cycle after an airing still restarts its interval, because the
        reading the interval would start from was taken in the recovery.
        """
        last_cycle = self.kernel_state.last_control_monotonic
        return self.lasting_learning_held or (
            last_cycle is not None and self.contact_recovery.holds_learning(last_cycle)
        )

    @property
    def has_contact_sensor(self) -> bool:
        """Return whether a window or a door sensor is configured."""
        return (
            self.window_sensor_entity_id is not None
            or self.door_sensor_entity_id is not None
        )

    def _minute_tick_attributes(self) -> tuple[float | None, float | None]:
        """Return the published values the minute EMA tick moves.

        Each is compared at the precision the state publishes it, so a change
        below one display step does not write a new state.
        ``degraded_for_seconds`` is not among them: the ladder tick writes the
        state every minute and keeps it current.
        """
        slope = self.temperature_slope
        return (
            self.room_temperature_filtered,
            None if slope is None else published_temperature_slope(slope),
        )

    def _start_recording_changes(self) -> None:
        """Take the settings in force as the reference and record from now on."""
        self.target_changes.start_tracking()
        attribute_changes(self)

    @override
    @callback
    def _async_write_ha_state(self) -> None:
        """Attribute a move of the targets, mode or preset, then publish.

        A path that moved one of them without declaring a cause is recorded
        here, as the thermostat's own move, before the moved setting is
        published. The absence an available state shows is remembered with it.
        """
        attribute_changes(self)
        super()._async_write_ha_state()
        if self.available and has_presence_source(self):
            self.absence.last_shown = saved_absence(self)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, object]:
        """Return the device specific state attributes.

        Returns
        -------
        dict
                Attribute dictionary for the extra device specific state attributes.
        """
        room_anomalies, trv_anomalies = (
            anomaly_visible_codes(self.kernel_state.anomaly)
            if self.kernel_state.anomaly_detection
            else ((), {})
        )
        boost = self.kernel_state.boost
        boost_end = (
            None if boost is None else boost_ends_at(boost, self.boost_duration_minutes)
        )
        dev_specific: dict[str, object] = {
            ATTR_STATE_TARGET_OFFSET: round(target_offset_of(self), 2),
            ATTR_STATE_REGULATION_TARGET: round(regulation_target(self), 2),
            ATTR_STATE_WINDOW_OPEN: self.window_open,
            ATTR_STATE_DOOR_OPEN: self.door_open,
            ATTR_STATE_CALL_FOR_HEAT: self.call_for_heat,
            ATTR_STATE_DEVICES_RELEASED: self.devices_released,
            ATTR_STATE_TRV_ENTITY_IDS: sorted(self.real_trvs),
            ATTR_STATE_RELEASED_TRVS: sorted(self.released_trvs),
            ATTR_STATE_TRV_ENTITIES: sorted(self.real_trvs),
            ATTR_STATE_PRESET_TEMPERATURE: self.preset_mgr.saved_temperature,
            ATTR_STATE_PRESET_COOL_TEMPERATURE: self._preset_cool_temperature,
            ATTR_STATE_BOOST_ENDS_AT: (
                None if boost_end is None else boost_end.isoformat()
            ),
            ATTR_STATE_BOOST_STARTED_AT: (
                None if boost is None else boost.started_at.isoformat()
            ),
            ATTR_STATE_BOOST_PRESET_BEFORE: (
                None if boost is None else str(boost.preset_before)
            ),
            ATTR_STATE_BOOST_WAS_BELOW_TARGET: (
                None if boost is None else boost.was_below_target
            ),
            ATTR_STATE_MAIN_MODE: self.last_main_hvac_mode,
            ATTR_STATE_OFF_TEMPERATURE: self.off_temperature,
            # Published in the system unit and read back in it at startup.
            ATTR_STATE_OFF_FROM_REPORTED_MINIMUM: (
                None
                if self.off_from_reported_minimum is None
                else round(
                    TemperatureConverter.convert(
                        self.off_from_reported_minimum,
                        UnitOfTemperature.CELSIUS,
                        self.hass.config.units.temperature_unit,
                    ),
                    2,
                )
            ),
            CONF_TOLERANCE: self.tolerance,
            ATTR_STATE_LEARNING_PAUSED: self.learning_paused,
            ATTR_STATE_HEATING_BLOCKED_BY: (
                None
                if self.heating_blocked_by is None
                else str(self.heating_blocked_by)
            ),
            ATTR_STATE_ANOMALIES: [code.value for code in room_anomalies],
            ATTR_STATE_ACTIVE_OVERRIDES: [
                str(override)
                for override, active in (
                    (Override.DEVICES_RELEASED, self.devices_released),
                    (Override.TRVS_RELEASED, bool(self.released_trvs)),
                    (Override.LEARNING_PAUSED, self.learning_paused),
                    (Override.LEARNING_HELD_BY_AIRING, self.airing_holds_learning),
                    (
                        Override.WINDOW_DETECTION_OFF,
                        not self.kernel_state.window_detection,
                    ),
                )
                if active
            ],
            # The learned rates carry full precision; they are rounded here,
            # where they are published.
            ATTR_STATE_HEATING_POWER: round(self.heating_power, 4),
            ATTR_STATE_HEAT_LOSS: round(self.heat_loss_rate, 5),
            ATTR_STATE_ERRORS: json.dumps(get_device_errors(self)),
            ATTR_STATE_BATTERIES: json.dumps(self.devices_states),
            ATTR_STATE_ROOM_TEMPERATURE_FILTERED: self.room_temperature_filtered,
            # Degraded mode: thermostat running with some sensors unavailable
            "degraded_mode": self.degraded_mode,
            "unavailable_sensors": self.unavailable_sensors,
            # Mode annunciation: which fail-soft rung rules, since when
            "control_mode": str(self.kernel_state.control_mode.mode),
            # Calibrator annunciation: worst self-reported health per TRV
            "calibrator_health": {
                entity_id: str(trv.calibrator_health)
                for entity_id, trv in self.real_trvs.items()
            },
            ATTR_STATE_DEGRADED_FOR_SECONDS: (
                round(
                    self.clock.monotonic()
                    - self.kernel_state.control_mode.degraded_since
                )
                if self.kernel_state.control_mode.degraded_since is not None
                else None
            ),
            ATTR_STATE_PRESET_COOL_TEMPERATURES: json.dumps(
                self._preset_cool_temperatures
            ),
            ATTR_STATE_PRESET_HEAT_TEMPERATURES: json.dumps(
                self.preset_mgr.temperatures
            ),
        }
        # The schedule is published only while a TRV has valve maintenance
        # enabled: without one, no run happens on the date it names.
        if collect_maintenance_trvs(self.real_trvs):
            dev_specific[ATTR_STATE_NEXT_VALVE_MAINTENANCE] = (
                self.kernel_state.maintenance.next_due.isoformat()
            )
        if self.has_contact_sensor:
            dev_specific[ATTR_STATE_WINDOW_DETECTION] = (
                self.kernel_state.window_detection
            )
        if trv_anomalies:
            dev_specific[ATTR_STATE_TRV_ANOMALIES] = {
                entity_id: [code.value for code in codes]
                for entity_id, codes in trv_anomalies.items()
            }

        if self.window_sensor_entity_id is not None:
            airing = self.kernel_state.airing
            dev_specific[ATTR_STATE_AIRING] = str(airing.phase)
            dev_specific[ATTR_STATE_AIRING_STARTED_AT] = (
                None
                if isinstance(airing, AiringClosed)
                else airing.started_at.isoformat()
            )

        # Optional: summarize last valve method per TRV (adapter vs override)
        methods = {
            entity_id: info.last_valve_method
            for entity_id, info in self.real_trvs.items()
            if info.last_valve_method
        }
        if methods:
            dev_specific["valve_method"] = methods

        dev_specific.update(collect_cycle_telemetry(self))
        dev_specific.update(collect_balance_attrs(self))
        dev_specific.update(collect_pid_debug_attrs(self))
        dev_specific.update(collect_mpc_v2_debug_attrs(self))
        for name, deprecated_name in DEPRECATED_STATE_ATTRIBUTES.items():
            if name in dev_specific:
                dev_specific[deprecated_name] = dev_specific[name]

        return dev_specific

    @property
    @override
    def available(self) -> bool:
        """Return if thermostat is available.

        A room is available once its startup has finished and while at least
        one of its TRVs is: a room whose sensors fail keeps controlling in
        degraded mode, while a room without any TRV has nothing to control.
        A room whose devices are released controls none of them and stays
        available with its own settings, whatever the devices do. A TRV
        released on its own keeps the room available in the same way.

        Returns
        -------
        bool
                True if the thermostat is available.
        """
        return self._available and (
            self.devices_released
            or any(
                entity_id in self.released_trvs or is_trv_available(self, entity_id)
                for entity_id in self.real_trvs
            )
        )

    @property
    @override
    def should_poll(self) -> bool:
        """Return the polling state.

        Returns
        -------
        bool
                True if the thermostat uses polling.
        """
        return False

    @property
    @override
    def unique_id(self) -> str:
        """Return the unique id of this thermostat.

        Returns
        -------
        string
                The unique id of this thermostat.
        """
        return self._unique_id

    @property
    @override
    def precision(self) -> float:
        """Return the precision the entity's temperatures are published with.

        Home Assistant rounds every temperature this entity publishes (the
        room temperature, the target and the range) to it after converting
        into the system unit. Its default on a Fahrenheit system is whole
        degrees, which would round the thermostat's range outward past the
        device's bounds and hide a target between two degrees, so every
        system publishes tenths, which is Home Assistant's default on a
        Celsius one.

        Returns
        -------
        float
                Precision of the thermostat.
        """
        return PRECISION_TENTHS

    @property
    @override
    def target_temperature_step(self) -> float | None:
        """Return the supported step of target temperature, in the system unit.

        Home Assistant converts every temperature this entity publishes into
        the system unit but publishes the step as given, and the frontend
        steps the converted target by it. ``bt_target_temperature_step`` is a
        Celsius difference, so on a Fahrenheit system it is scaled into
        Fahrenheit. Without one the step is Home Assistant's default
        precision for the system unit, whole degrees on a Fahrenheit system
        and tenths on a Celsius one, not the tenths this entity publishes
        its temperatures in.

        The system unit is the one the entity was set up with; a change of
        the unit system takes effect when the entry is reloaded.

        Returns
        -------
        float
                Step size of target temperature.
        """
        if self.bt_target_temperature_step is not None:
            if self._unit == UnitOfTemperature.FAHRENHEIT:
                return round(self.bt_target_temperature_step * 9.0 / 5.0, 2)
            return self.bt_target_temperature_step

        if self._unit == UnitOfTemperature.FAHRENHEIT:
            return PRECISION_WHOLE
        return PRECISION_TENTHS

    @property
    @override
    def native_temperature_unit(self) -> str:
        """Return the unit of measurement."""
        return UnitOfTemperature.CELSIUS

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self.runtime.room_temperature

    @property
    @override
    def current_humidity(self) -> float | None:
        """Return the current humidity if supported."""
        return self._current_humidity

    @property
    def bt_hvac_mode(self) -> HVACMode | None:
        """Return the BT-internal HVAC mode."""
        return self._bt_hvac_mode

    @bt_hvac_mode.setter
    def bt_hvac_mode(self, value: HVACMode) -> None:
        """Set the BT-internal HVAC mode and advance the mode region."""
        self._bt_hvac_mode = value
        self.off_from_reported_minimum = None
        self.kernel_state = replace(
            self.kernel_state, mode=mode_set_hvac_mode(self.kernel_state.mode, value)
        )

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return current operation."""
        # Fallback if None
        if self.bt_hvac_mode is None:
            return HVACMode.OFF
        result = get_hvac_bt_mode(self, self.bt_hvac_mode)

        # Ensure result is in available modes list
        if result not in self._hvac_list:
            # HEAT should map to map_on_hvac_mode (HEAT_COOL when cooler exists)
            if result == HVACMode.HEAT and self.map_on_hvac_mode in self._hvac_list:
                return self.map_on_hvac_mode
                # Fallback to OFF if mode still invalid
            return HVACMode.OFF

        return result

    @property
    @override
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available operation modes."""
        return self._hvac_list

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return the current HVAC action.

        Every control cycle commits a fresh action; the one computation
        here bridges the gap until the first commit and is cached so
        repeated state reads do not rebuild it.
        """
        if self.attr_hvac_action is None:
            self.attr_hvac_action = self._compute_hvac_action_pure().action
        return self.attr_hvac_action

    def _compute_hvac_action(self) -> HVACAction:
        """Return the current HVAC action enum value."""
        result = self._compute_hvac_action_pure()
        self._commit_hvac_action(result)
        return result.action

    def _cooler_previously_active(self) -> bool:
        """Whether the cooling hysteresis band currently holds its hold edge.

        Seeded the way ``control_cooler`` seeds it: the latched decision wins,
        and the cooler's own reported mode stands in while Better Thermostat
        has not decided a cooler mode of its own.
        """
        if self.cooler_entity_id is None:
            return False
        decided = cooler_send_cache(self).get("hvac_mode_decided")
        if decided is not None:
            return decided == HVACMode.COOL
        cooler_state = self.hass.states.get(self.cooler_entity_id)
        return cooler_state is not None and cooler_state.state == HVACMode.COOL

    def _compute_hvac_action_pure(self) -> HvacActionResult:
        """Compute current HVAC action from the typed containers and regions.

        This runs on every state write (via the hvac_action property), so
        it reads the container-backed attributes directly instead of
        building a full world snapshot; the control path's snapshot is
        built once per cycle in compute_control_cycle().
        """
        return compute_hvac_action(
            hysteresis=self._hysteresis,
            room_temperature=self.room_temperature,
            heat_target_temperature=regulation_target(self),
            cool_target_temperature=self.cool_target_temperature,
            hvac_mode=self.hvac_mode,
            bt_hvac_mode=self.bt_hvac_mode,
            window_open=self.contact_open,
            tolerance=self.tolerance,
            cool_previously_active=self._cooler_previously_active(),
            resting_valve_heats=resting_valve_heats(self),
        )

    def _commit_hvac_action(self, result: HvacActionResult) -> None:
        """Apply computed hysteresis state."""
        self._hysteresis.last_action = result.new_last_action
        self._hysteresis.hold_active = result.new_hold_active

    @property
    @override
    def native_target_temperature(self) -> float:
        """Return the temperature we try to reach.

        Returns
        -------
        float
                Target temperature.
        """
        if self.bt_min_temp is None or self.bt_max_temp is None:
            return self.heat_target_temperature
        # if target temperature is below minimum, return minimum
        if self.heat_target_temperature < self.bt_min_temp:
            return self.bt_min_temp
        # if target temperature is above maximum, return maximum
        if self.heat_target_temperature > self.bt_max_temp:
            return self.bt_max_temp
        return self.heat_target_temperature

    @property
    @override
    def native_target_temperature_low(self) -> float | None:
        """Return the low target temperature."""
        if self.cooler_entity_id is None:
            return None
        return self.heat_target_temperature

    @property
    @override
    def native_target_temperature_high(self) -> float | None:
        """Return the high target temperature."""
        if self.cooler_entity_id is None:
            return None
        return self.cool_target_temperature

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode | str) -> None:
        """Set hvac mode.

        Returns
        -------
        None
        """

        hvac_mode_norm = normalize_hvac_mode(hvac_mode)
        if hvac_mode_norm not in (HVACMode.HEAT, HVACMode.HEAT_COOL, HVACMode.OFF):
            raise unsupported_hvac_mode_error(self, hvac_mode)
        with change_cause(self, ChangeCause.SET_HVAC_MODE, origin=call_context(self)):
            self.bt_hvac_mode = room_mode_intent(HVACMode(hvac_mode_norm))
        self.last_user_change_monotonic = self.clock.monotonic()
        _supersede_held_reports(self, snapshot_setpoints=False)
        self.async_write_ha_state()
        # During valve maintenance we must not block on the control queue (maxsize=1)
        # and must not override maintenance valve exercise.
        if self.in_maintenance:
            self._control_needed_after_maintenance = True
            self.command_contexts.note_origin(call_context(self))
            return

        request_control_cycle(self, origin=call_context(self))

    def _seed_cool_target_from_cooler(self, log_source: str) -> bool:
        """Fill a cooling target that is still unknown from the cooler's state.

        The startup path for a cooling target read off the device;
        ``trigger_cooler_change`` is the runtime one. Here the value is read
        with the key precedence a cooler is driven through — a device that only
        supports TARGET_TEMPERATURE_RANGE reports ``temperature: None`` and
        carries its setpoint in ``target_temp_high`` — then clamped into the
        cooling range and ordered above the heating target. A cooler that was
        unavailable while that range was derived contributed no bounds to it, so
        the setpoint it reports can sit outside the range and is clamped into it
        exactly like a reported one. Echo detection has nothing to compare
        against, because no setpoint is written to a cooler whose target is
        unknown.

        A target that is already known is left alone: it is either the value a
        restored preset carries, which is the user's own choice, or one this
        method took earlier.

        A device that carries both roles is the exception: the setpoint it
        reports belongs to whichever channel last wrote it, and at startup that
        is the heating one, so it says nothing about cooling. A cooler outside
        the cooling modes is the other: one that is off often publishes a
        placeholder, Tado for instance its 5 °C minimum, and one in any other
        mode publishes that mode's setpoint. In both cases the
        preset's own cooling temperature is taken instead, which is a value the
        user can see and change and a setpoint read off the device is not.

        Parameters
        ----------
        log_source : str
            the reading site's own name, forwarded for logging context; the
            startup sequence reads twice, and the line that reports an
            attribute the resolution could not read names this value, so each
            caller passes the name of the site it reads from

        Returns
        -------
        bool
            whether a cooling target was seeded; False when one is already
            known, when no cooler is configured, and when the cooler has no
            state, is unavailable or publishes no readable setpoint
        """
        if self.cooler_entity_id is None or self.cool_target_temperature is not None:
            return False
        _shared_entity_id = dual_role_entity_id(self)
        if _shared_entity_id is not None:
            return self._seed_cool_target_from_preset(
                _shared_entity_id, "drives both channels"
            )
        cooler_state = self.hass.states.get(self.cooler_entity_id)
        if cooler_state is None or cooler_state.state in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            return False
        if cooler_state.state not in COOLING_MODES:
            return self._seed_cool_target_from_preset(
                self.cooler_entity_id, f"reports mode {cooler_state.state}"
            )
        setpoint = resolve_inbound_setpoint(
            self,
            cooler_state,
            keys=COOLER_SETPOINT_KEYS,
            known_values=(),
            step=device_setpoint_step(self, cooler_state, log_source),
            log_source=log_source,
            cooling=True,
        )
        if setpoint is None:
            return False
        self._seed_cool_target(setpoint, self.cooler_entity_id)
        return True

    def _seed_cool_target_from_preset(self, entity_id: str, reason: str) -> bool:
        """Fill an unknown cooling target with the preset's cooling temperature.

        The fallback for a cooler whose reported setpoint says nothing about
        cooling: a device that carries both roles reports the heating
        channel's setpoint, an air conditioner that is off reports whatever
        its integration publishes for that state, which is often a
        placeholder such as the 5 °C a Tado unit shows, and one in a mode
        other than cooling reports that mode's setpoint. The preset's cooling
        temperature is a value the user can see and change; none of these
        readings is.

        Parameters
        ----------
        entity_id : str
            the cooler whose setpoint is passed over, for the log line
        reason : str
            why its setpoint is passed over, completing the log line after
            the entity id

        Returns
        -------
        bool
            whether a cooling target was seeded; False when the active preset
            carries no cooling temperature
        """
        cool_temperature = self._preset_cool_temperatures.get(
            self.preset_mgr.mode or PRESET_NONE
        )
        if not isinstance(cool_temperature, (int, float)):
            return False
        # A stored preset pair is re-injected verbatim, so the value takes
        # the same bound every other re-injected target takes.
        self.cool_target_temperature = self._bound_cool_target_to_range(
            float(cool_temperature)
        )
        _LOGGER.info(
            "better_thermostat %s: %s %s, taking the preset cooling "
            "temperature %s as the cool target",
            self.device_name,
            entity_id,
            reason,
            self.cool_target_temperature,
        )
        self._enforce_cool_above_heat(regardless_of_hvac_mode=True)
        return True

    def _seed_cool_target(self, setpoint: InboundSetpoint, entity_id: str) -> None:
        """Adopt a cooler's own setpoint as the cooling target.

        A cooling target that is unknown holds the cooler off on every control
        cycle, and the cooler's own setpoint is the only value available to fill
        it with. That value is an observation rather than user intent, so the
        cooling side is the one that yields when the two targets collide, and the
        heating target the user set stays where it is. The ordering is applied in
        every HVAC mode, because a target seeded while Better Thermostat is off
        is the one the first cooling cycle after switching on works with and that
        transition does not revisit the pair.

        A value the user never chose has to be traceable, because the stored
        target is written back to the cooler: this annunciates the clamp into the
        cooling range, and :meth:`_enforce_cool_above_heat` annunciates a lift
        above the heating target.

        Parameters
        ----------
        setpoint : InboundSetpoint
            the setpoint the cooler reports, already resolved into BT's range
        entity_id : str
            the cooler whose setpoint is being adopted
        """
        if setpoint.clamped:
            _LOGGER.warning(
                "better_thermostat %s: Cooler %s reported setpoint %s outside of "
                "range while the cool target is unknown, taking %s as the cool "
                "target",
                self.device_name,
                entity_id,
                setpoint.raw,
                setpoint.value,
            )
        else:
            _LOGGER.info(
                "better_thermostat %s: Cooler %s reports setpoint %s while the "
                "cool target is unknown, taking it as the cool target",
                self.device_name,
                entity_id,
                setpoint.value,
            )
        self.cool_target_temperature = setpoint.value
        self._enforce_cool_above_heat(regardless_of_hvac_mode=True)

    def _enforce_cool_above_heat(
        self, *, regardless_of_hvac_mode: bool = False
    ) -> None:
        """Keep the cooling target strictly above the heating target.

        In HEAT_COOL mode the two setpoints must not cross. If the cool target is
        at or below the heat target, bump it up by one temperature step. The step
        is normalised to a positive value first: a configured step of zero or
        below would move the cooling target the wrong way and leave the pair it
        is meant to order inverted.

        The cooling target is reported as ``target_temperature_high`` and written
        to the cooler, so the bump is capped at the cooling range's maximum. Where
        the heating target leaves the range no room, the two invariants collide
        and one of them decides:

        - A heating target resting on the maximum leaves no value above it inside
          the range. The range wins: the cooling target goes to the maximum, the
          closest to ordered that the range holds, and the overlap that remains
          is annunciated. Cooling is gated on the room being warmer than the
          heating target as well, so the two targets meeting does not run the
          cooler against the TRVs.
        - A heating target above the maximum is itself outside the range, so a
          cap would put the cooling target below it. The ordering wins: the bump
          is left uncapped rather than inverting the pair this method exists to
          order.

        Parameters
        ----------
        regardless_of_hvac_mode : bool
            Enforce the ordering outside HEAT_COOL as well. Callers that store a
            cooling target read off the device need this: such a value has to be
            ordered the moment it is stored, because the mode can change without
            the pair being looked at again, and the first cooling cycle after
            that would drive the room down while the TRVs heat it up.
        """
        if not regardless_of_hvac_mode and self.hvac_mode != HVACMode.HEAT_COOL:
            return
        if (
            self.cool_target_temperature is None
            or self.cool_target_temperature > self.heat_target_temperature
        ):
            return
        adjusted = _cool_target_above(
            self.heat_target_temperature,
            self.bt_target_temperature_step,
            get_cool_temperature_bounds(self)[1],
        )
        if adjusted == self.cool_target_temperature:
            # The maximum and the heating target coincide and the cooling target
            # already rests on them, so the bump has nowhere to land.
            return
        if adjusted > self.heat_target_temperature:
            _LOGGER.warning(
                "better_thermostat %s: cooling target %.2f adjusted to %.2f to stay above heating target %.2f",
                self.device_name,
                self.cool_target_temperature,
                adjusted,
                self.heat_target_temperature,
            )
        else:
            _LOGGER.warning(
                "better_thermostat %s: cooling target %.2f raised to the "
                "configured maximum %.2f, which the heating target occupies as "
                "well, because the range holds no value above it",
                self.device_name,
                self.cool_target_temperature,
                adjusted,
            )
        self.cool_target_temperature = adjusted

    def _enforce_heat_below_cool(
        self, *, regardless_of_hvac_mode: bool = False
    ) -> None:
        """Keep the heating target strictly below the cooling target.

        The counterpart to :meth:`_enforce_cool_above_heat`, for the case where
        the cooling target is the value that was just set: the heating target
        yields instead, down to one temperature step below the cooling target
        and never below the configured minimum. The step is normalised to a
        positive value first: a configured step of zero or below would move the
        heating target the wrong way and leave the pair it is meant to order
        inverted.

        A minimum that the cooling target does not clear by at least one step
        pins the heating target on the minimum, at or above the cooling target:
        the range bounds the value that is stored, and the overlap that remains
        is annunciated as such rather than reported as an ordered pair.

        Parameters
        ----------
        regardless_of_hvac_mode : bool
            Enforce the ordering outside HEAT_COOL as well, as
            :meth:`_enforce_cool_above_heat` does for the same callers.
        """
        if not regardless_of_hvac_mode and self.hvac_mode != HVACMode.HEAT_COOL:
            return
        if (
            self.cool_target_temperature is None
            or self.heat_target_temperature < self.cool_target_temperature
        ):
            return
        step = normalize_step(self.bt_target_temperature_step)
        adjusted = self.cool_target_temperature - step
        if self.bt_min_temp is not None:
            adjusted = max(adjusted, self.bt_min_temp)
        if adjusted == self.heat_target_temperature:
            # The minimum pins the drop on the heating target itself, so it has
            # nowhere to land.
            return
        if adjusted < self.cool_target_temperature:
            _LOGGER.warning(
                "better_thermostat %s: heating target %.2f adjusted to %.2f to stay below cooling target %.2f",
                self.device_name,
                self.heat_target_temperature,
                adjusted,
                self.cool_target_temperature,
            )
        else:
            _LOGGER.warning(
                "better_thermostat %s: heating target %.2f set to the configured "
                "minimum %.2f, which is not below the cooling target %.2f",
                self.device_name,
                self.heat_target_temperature,
                adjusted,
                self.cool_target_temperature,
            )
        self.heat_target_temperature = adjusted

    def _bound_target_to_range(self, value: float) -> float:
        """Bound a re-injected heating target into the heating range.

        Stored targets come back into the entity without passing the range
        check the value they replace went through: a preset pair written while
        a cooler was unavailable, or a manual cooling target stashed under a
        different range, is re-injected verbatim. Both targets are published as
        ``target_temperature_low`` / ``target_temperature_high`` and written to
        the devices, so a value outside its channel's range is not a setpoint BT
        can hold.

        The lower bound is applied first and the upper bound second, each only
        when it is known. The order is load-bearing:
        :meth:`_resolve_temperature_range` permits a non-overlapping range
        where ``bt_min_temp`` is above ``bt_max_temp``, and applying the two in
        sequence rather than exclusively lets the upper bound decide there.
        This is the sequencing :func:`resolve_inbound_setpoint` uses for the
        same reason.

        The bound is silent. The stored heating target and the active preset's
        temperature are normally the same number, so a warning here would
        repeat the one :func:`restore_target_temperature` already emitted for
        that value.

        Parameters
        ----------
        value : float
                the target being re-injected, in °C

        Returns
        -------
        float
                the target bounded into the heating range
        """
        return _bound_into(value, self.bt_min_temp, self.bt_max_temp)

    def _bound_cool_target_to_range(self, value: float) -> float:
        """Bound a re-injected cooling target into the cooling range.

        The counterpart of :meth:`_bound_target_to_range` for the cooling
        channel, with the same sequencing and the same silence.

        Parameters
        ----------
        value : float
                the cooling target being re-injected, in °C

        Returns
        -------
        float
                the target bounded into the cooling range
        """
        return _bound_into(value, *get_cool_temperature_bounds(self))

    def _clamp_inbound_cool_target(self, value: float) -> float:
        """Clamp a device-reported cooling setpoint above the heating target.

        A report from the cooler is authoritative for the cooling channel only.
        Rather than pulling the heating target down to make room, the reported
        value is raised onto a floor one step above the heating target, so a
        press on the air conditioner's own remote leaves the radiators alone.
        The floor is capped at the cooling range's maximum because a bound
        outside the range is not a setpoint BT can hold, and that cap is where the
        separation gives way: a heating target resting on the maximum or above
        it puts the floor on that target or below it, so the value returned
        there does not clear it. The residual :meth:`_enforce_heat_below_cool`
        settles that degenerate case, and it does so by moving the heating
        target.

        The bound applies whenever a cooling channel is configured rather than
        only while the live mode is HEAT_COOL, matching
        :meth:`_clamp_inbound_heat_target`: the ordering of the two targets is a
        property of the configuration, so it has to hold whatever mode the group
        happens to be in.

        The one step of separation comes from :func:`normalize_step`, because
        ``bt_target_temperature_step`` can carry whatever a child entity reports: a
        negative step would put the floor below the heating target and invert
        the pair this bound exists to order, and a NaN one would make the
        comparison against it false and drop the bound altogether.

        Parameters
        ----------
        value : float
                the reported cooling setpoint in °C, already clamped into the
                cooling range

        Returns
        -------
        float
                the setpoint to adopt, unchanged unless it had to be raised
                onto the floor the heating target and the cooling range's
                maximum set
        """
        if self.cooler_entity_id is None:
            return value
        step = normalize_step(self.bt_target_temperature_step)
        floor = self.heat_target_temperature + step
        maximum = get_cool_temperature_bounds(self)[1]
        if maximum is not None:
            floor = min(floor, maximum)
        return max(value, floor)

    def _clamp_inbound_heat_target(self, value: float) -> float:
        """Clamp a device-reported heating setpoint below the cooling target.

        The counterpart to :meth:`_clamp_inbound_cool_target`: a TRV knob turn
        is authoritative for the heating channel only, so the reported value is
        lowered onto a ceiling one step below the cooling target instead of
        raising that target. The ceiling is held at the configured minimum, and
        that bound is where the separation gives way in the same way: a cooling
        target resting on the minimum or below it puts the ceiling on that
        target or above it, so the value returned there does not clear it. The
        residual :meth:`_enforce_cool_above_heat` settles that degenerate case,
        and it does so by moving the cooling target. Like its counterpart the
        bound keys off the configured cooling channel rather than the live mode,
        and here that is what makes it hold at all: a valve with
        ``no_off_system_mode`` reports its knob turn while ``bt_hvac_mode`` is
        still OFF, and the same event then resolves the mode to HEAT.

        The one step of separation comes from :func:`normalize_step` for the
        same reason as in the counterpart: a step a child reports as negative or
        non-finite would either invert the pair or drop the bound.

        Parameters
        ----------
        value : float
                the reported heating setpoint in °C, already clamped into the
                configured range

        Returns
        -------
        float
                the setpoint to adopt, unchanged unless it had to be lowered
                onto the ceiling the cooling target and the configured minimum
                set
        """
        if self.cooler_entity_id is None or self.cool_target_temperature is None:
            return value
        step = normalize_step(self.bt_target_temperature_step)
        ceiling = self.cool_target_temperature - step
        if self.bt_min_temp is not None:
            ceiling = max(ceiling, self.bt_min_temp)
        return min(value, ceiling)

    def _onto_target_grid(self, value: float | None) -> float | None:
        """Round a requested target onto the configured step.

        Only a configured step is a grid of the thermostat's own; one derived
        from the devices is left to each device, which rounds onto its own
        grid. A value already on the grid, and every value when no step is
        configured, comes back unchanged.
        """
        step = self._configured_temperature_step
        if value is None or not isinstance(step, float) or step <= 0:
            return value
        rounded = round_by_step(value, step)
        if abs(rounded - value) < 1e-9:
            return value
        # Clear of the float noise the multiplication leaves: 21.2, not
        # 21.200000000000003.
        return round(rounded, 10)

    def _applied_target(self, value: float, *, cooling: bool = False) -> float:
        """Return the target a requested or stored temperature applies as.

        Clamped into the channel's range, rounded onto the configured step,
        and clamped again: the step nearest the clamped value, or the bound
        when that step lies outside the range. Applying the result again
        returns it unchanged, and a value outside the range applies as its
        clamped value does. The range is the heating channel's, or the
        cooling channel's when ``cooling`` is set. A target set directly, a
        preset being selected, a manual target compared against the active
        preset and a preset restored after a restart all go through here, so
        they agree on one number.
        """
        lowest, highest = (
            get_cool_temperature_range(self)
            if cooling
            else get_heat_temperature_range(self)
        )
        in_range = min(highest, max(lowest, value))
        on_grid = self._onto_target_grid(in_range)
        return min(highest, max(lowest, in_range if on_grid is None else on_grid))

    def _preset_cool_target(self, stored: float, heating: float) -> float:
        """Return the cooling target a preset's stored value applies as.

        Selecting the preset applies the stored value and then orders it above
        the ``heating`` target, so a stored value at or below that target
        applies one step above it.
        """
        applied = self._applied_target(stored, cooling=True)
        if applied > heating:
            return applied
        return _cool_target_above(
            heating,
            self.bt_target_temperature_step,
            get_cool_temperature_bounds(self)[1],
        )

    def _record_manual_targets(self, *, heating: bool, cooling: bool) -> None:
        """Take the targets the user just set as manual targets.

        A user sets a target through the entity or at a device itself. If a
        specific preset (Comfort, Eco, …) is active and the heating or the
        cooling target the user set does not match the preset's stored
        temperature for that channel, the preset is left (back to
        PRESET_NONE) and the targets in force are kept. The preset's own
        Number entities do not overwrite their stored temperatures from here:
        the heating one updates its stored temperature before it funnels
        through :meth:`async_set_temperature`, so the values match and the
        preset stays active, and the cooling one sets the cooling target
        without passing through here.

        Leaving the preset this way discards the targets saved on entering
        it, for cooling as for heating: a later return to PRESET_NONE keeps
        what the user set rather than bringing back the targets from before
        the preset.

        In PRESET_NONE the heating target in force is recorded as the stored
        manual temperature. The specific presets are managed through their
        own Number entities and are not overwritten by a manual target.

        Parameters
        ----------
        heating : bool
            whether the user set the heating target, directly or through the
            ordering of the pair
        cooling : bool
            whether the user set the cooling target
        """
        if self.preset_mgr.mode != PRESET_NONE:
            deviating_target = None
            if heating:
                applied = self.heat_target_temperature
                preset_stored = self.preset_mgr.get_temperature(self.preset_mgr.mode)
                if (
                    preset_stored is None
                    or abs(applied - self._applied_target(preset_stored)) > 1e-3
                ):
                    deviating_target = applied
            if (
                deviating_target is None
                and cooling
                and self.cooler_entity_id is not None
                and self.cool_target_temperature is not None
            ):
                applied = float(self.cool_target_temperature)
                preset_stored = self._preset_cool_temperatures.get(self.preset_mgr.mode)
                if (
                    preset_stored is None
                    or abs(
                        applied
                        - self._preset_cool_target(
                            preset_stored, self.heat_target_temperature
                        )
                    )
                    > 1e-3
                ):
                    deviating_target = applied
            if deviating_target is not None:
                old_preset = self.preset_mgr.mode
                self.preset_mgr.deactivate()
                self._advance_preset_region()
                self._preset_cool_temperature = None
                _LOGGER.debug(
                    "better_thermostat %s: Deactivated preset %s due to manual target temperature change to %s",
                    self.device_name,
                    old_preset,
                    deviating_target,
                )

        hold_setting(
            self,
            self.target_changes.actor,
            is_boost=self.preset_mgr.mode == PRESET_BOOST,
        )
        if heating:
            applied = self.heat_target_temperature
            old_value = self.preset_mgr.record_manual_change(applied)
            if old_value is not None:
                _LOGGER.debug(
                    "better_thermostat %s: Updated stored preset temperature for %s from %s to %s due to manual change",
                    self.device_name,
                    self.preset_mgr.mode,
                    old_value,
                    applied,
                )

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        _LOGGER.debug(
            "better_thermostat %s: async_set_temperature kwargs=%s, current preset=%s, hvac_mode=%s",
            self.device_name,
            kwargs,
            self.preset_mgr.mode,
            self.bt_hvac_mode,
        )

        _new_setpoint = None
        _new_setpointlow = None
        _new_setpointhigh = None

        # Validate every field before mutating any state, so a rejected
        # payload (e.g. valid hvac_mode + unparseable temperature) leaves
        # the thermostat unchanged instead of partially applied.
        _new_hvac_mode: HVACMode | None = None
        if ATTR_HVAC_MODE in kwargs:
            hvac_mode_val = kwargs.get(ATTR_HVAC_MODE)
            hvac_mode_norm = (
                normalize_hvac_mode(hvac_mode_val)
                if hvac_mode_val is not None
                else None
            )
            if hvac_mode_norm not in (HVACMode.HEAT, HVACMode.HEAT_COOL, HVACMode.OFF):
                raise unsupported_hvac_mode_error(self, hvac_mode_val)
            # Same normalization as async_set_hvac_mode, so both service
            # entry points map HEAT/HEAT_COOL identically.
            _new_hvac_mode = room_mode_intent(HVACMode(hvac_mode_norm))

        def _validated_setpoint(attr: str, context: str) -> float | None:
            """Cast one temperature kwarg to float or reject the call.

            Frontend cards pass unscrutinized payloads; a present but
            unparseable value is a caller error, not something to drop
            silently.
            """
            if attr not in kwargs:
                return None
            value = convert_to_float(str(kwargs.get(attr)), self.device_name, context)
            if value is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="non_numeric_temperature",
                    translation_placeholders={
                        "device_name": self.device_name,
                        "attribute": attr,
                        "value": str(kwargs.get(attr)),
                    },
                )
            return value

        _new_setpoint = _validated_setpoint(
            ATTR_TEMPERATURE, "controlling.settarget_temperature()"
        )
        _new_setpointlow = _validated_setpoint(
            ATTR_TARGET_TEMP_LOW, "controlling.settarget_temperature_low()"
        )
        _new_setpointhigh = _validated_setpoint(
            ATTR_TARGET_TEMP_HIGH, "controlling.settarget_temperature_high()"
        )

        # Home Assistant hands the target over converted from the unit the
        # user set it in, so a whole or tenth degree Fahrenheit arrives off the
        # Celsius grid; it is put onto the thermostat's step inside its own
        # channel's range here, once: the heating target the heaters', the
        # cooling target the cooler's.
        if _new_setpoint is not None:
            _new_setpoint = self._applied_target(_new_setpoint)
        if _new_setpointlow is not None:
            _new_setpointlow = self._applied_target(_new_setpointlow)
        if _new_setpointhigh is not None:
            _new_setpointhigh = self._applied_target(_new_setpointhigh, cooling=True)

        _heating_setpoint = _new_setpointlow if _new_setpoint is None else _new_setpoint
        if (
            _heating_setpoint is not None or _new_setpointhigh is not None
        ) and keep_targets_for_return(
            self,
            heat=_heating_setpoint,
            cool=_new_setpointhigh if self.cooler_entity_id is not None else None,
            cause=ChangeCause.SET_TEMPERATURE,
            actor=actor_behind(call_context(self)),
            origin=call_context(self),
        ):
            if _new_hvac_mode is not None:
                await self.async_set_hvac_mode(_new_hvac_mode)
            return

        self.last_user_change_monotonic = self.clock.monotonic()
        _mode_changed = (
            _new_hvac_mode is not None and _new_hvac_mode != self.bt_hvac_mode
        )
        if _new_hvac_mode is not None:
            with change_cause(
                self, ChangeCause.SET_TEMPERATURE, origin=call_context(self)
            ):
                self.bt_hvac_mode = _new_hvac_mode

        if (
            _new_setpoint is None
            and _new_setpointlow is None
            and _new_setpointhigh is None
        ):
            if _new_hvac_mode is not None:
                # A mode-only payload still needs to be published and
                # applied, exactly like async_set_hvac_mode.
                _supersede_held_reports(self, snapshot_setpoints=False)
                self.async_write_ha_state()
                if self.in_maintenance:
                    self._control_needed_after_maintenance = True
                    self.command_contexts.note_origin(call_context(self))
                    return
                request_control_cycle(self, origin=call_context(self))
                return
            _LOGGER.debug(
                "better_thermostat %s: received a new setpoint from HA, but temperature attribute was not set, ignoring",
                self.device_name,
            )
            return

        with change_cause(self, ChangeCause.SET_TEMPERATURE, origin=call_context(self)):
            _heating_target_before = self.heat_target_temperature
            # Preserve explicit 0.0 values (avoid Python truthiness bug)
            if _new_setpoint is not None:
                self.heat_target_temperature = _new_setpoint
            elif _new_setpointlow is not None:
                self.heat_target_temperature = _new_setpointlow

            if _new_setpointhigh is not None:
                self.cool_target_temperature = _new_setpointhigh

            # Enforce the ordering of the pair: the target the payload did not set
            # is the one that yields. A payload that sets only the cooling target
            # moves the heating target below it; any payload that sets a heating
            # target moves the cooling target above that. With a cooler the pair is
            # ordered whatever the mode: a switch to HEAT_COOL runs on it without
            # looking at it again.
            _order_in_every_mode = self.cooler_entity_id is not None
            if _new_setpoint is None and _new_setpointlow is None:
                self._enforce_heat_below_cool(
                    regardless_of_hvac_mode=_order_in_every_mode
                )
            else:
                self._enforce_cool_above_heat(
                    regardless_of_hvac_mode=_order_in_every_mode
                )

            # A heating target the ordering moved is a manual heating target like
            # one the payload set: it leaves the preset and is recorded, so the
            # value in force is the one that persists and comes back on restart.
            _heating_target_set = (
                _new_setpoint is not None
                or _new_setpointlow is not None
                or self.heat_target_temperature != _heating_target_before
            )

            # A heating target the payload or the ordering set and a cooling
            # target the payload set are manual targets: they leave a preset they
            # do not match and the heating one is recorded.
            self._record_manual_targets(
                heating=_heating_target_set, cooling=_new_setpointhigh is not None
            )

        if _heating_target_set:
            _supersede_held_reports(self, snapshot_setpoints=True)
        elif _mode_changed:
            _supersede_held_reports(self, snapshot_setpoints=False)

        _LOGGER.debug(
            "better_thermostat %s: HA set target temperature to %s & %s",
            self.device_name,
            self.heat_target_temperature,
            self.cool_target_temperature,
        )

        self.async_write_ha_state()
        # A room that stays OFF keeps the new target for later and sends
        # nothing; a room the payload switched, OFF included, is applied
        # like a mode change.
        if self.bt_hvac_mode != HVACMode.OFF or _mode_changed:
            # During valve maintenance we must not block on the control queue
            # (Queue maxsize=1) and must not override maintenance.
            if self.in_maintenance:
                self._control_needed_after_maintenance = True
                self.command_contexts.note_origin(call_context(self))
                return
            request_control_cycle(self, origin=call_context(self))

    @override
    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_set_devices_released(self, released: bool) -> None:
        """Hand the room's devices to the user, or take them back.

        While the devices are released, the decision kernel commands none of
        them, nothing they report becomes the room's mode or target, the
        learners are held as while learning is paused and an outage of a
        device raises no repair issue. The heating and idle stretches the
        learners were following are given up, since what the room does from
        here on is not the result of the control.

        The room's own mode, targets and preset stay what they were and can
        still be changed meanwhile. Taking the devices back resumes from what
        they hold then: a TRV startup left uninitialised is initialised, one
        held back by a failed attempt without waiting for its next report, the
        outage checks run again, the room temperature goes to the TRVs that
        take an external one, and one control cycle brings the devices onto
        the room's settings. That cycle still holds the learners, so none of
        them learns over the time the devices were the user's.
        """
        # Read before the awaits below, which publish reports under
        # other contexts.
        origin = call_context(self)
        if released == self.devices_released:
            return
        self.devices_released = released
        heating_range_moved = False
        for entity_id, trv in self.real_trvs.items():
            heating_range_moved = (
                hand_over_trv(self, entity_id, trv) or heating_range_moved
            )
        if heating_range_moved:
            self._refresh_heating_range()
        self.learning_pause_changes += 1
        _LOGGER.info(
            "better_thermostat %s: devices %s",
            self.device_name,
            "released to the user" if released else "taken back",
        )
        if released:
            self.learning_held = True
            self._heating_tracker.abort_cycle()
            self._loss_tracker.abort_cycle()
            for trv in self.real_trvs.values():
                trv.forget_external_temperature_writes()
        else:
            for trv in self.real_trvs.values():
                trv.forget_held_reports()
                # The take-back asks for control again, so a TRV held back
                # is tried once more whether or not it has reported since.
                trv.initialization_held_back_on = ()
        await check_critical_entities(self)
        publish_kernel_verdict(self)
        self.async_write_ha_state()
        if released or self.startup_running:
            return
        # The cycles the take-back starts answer the take-back, the one that
        # sets up a TRV that arrived meanwhile included.
        if origin is not None:
            self.command_contexts.note_origin(origin)
        await self._initialize_arrived_trvs()
        await self._external_temperature_keepalive()
        request_control_cycle(self, origin=origin)

    async def async_set_trv_released(self, entity_id: str, released: bool) -> None:
        """Hand one TRV to the user, or take it back.

        A released TRV is left alone like one that is unreachable: the
        decision kernel commands it nothing, nothing it reports becomes the
        room's mode or target, and an outage of it raises no repair issue.
        The room's other TRVs and its cooler stay under control. The room's
        response is then partly the user's doing, so the learners are held
        while any TRV is released, as while the devices are released. The
        room's temperature range is bounded by the TRVs it still reads, so a
        released TRV's narrower range does not cap the others.

        Taking it back resumes as taking the devices back does: an
        initialisation startup left for it is run, also when a failed attempt
        holds it back and it has not reported since, its outage check runs
        again, the room temperature goes to it if it takes an external one,
        and one control cycle brings it onto the room's settings. Nothing
        it held while released becomes the room's.

        Parameters
        ----------
        entity_id : str
            The TRV to release or take back
        released : bool
            Whether the TRV is the user's from now on
        """
        # Read before the awaits below, which publish reports under
        # other contexts.
        origin = call_context(self)
        if entity_id not in self.real_trvs or released == (
            entity_id in self.released_trvs
        ):
            return
        if released:
            self.released_trvs.add(entity_id)
        else:
            self.released_trvs.discard(entity_id)
        hand_over_trv(self, entity_id, self.real_trvs[entity_id])
        self.learning_pause_changes += 1
        _LOGGER.info(
            "better_thermostat %s: TRV %s %s",
            self.device_name,
            entity_id,
            "released to the user" if released else "taken back",
        )
        if released:
            self.learning_held = True
            self._heating_tracker.abort_cycle()
            self._loss_tracker.abort_cycle()
            self.real_trvs[entity_id].forget_external_temperature_writes()
        else:
            self.real_trvs[entity_id].forget_held_reports()
            # The take-back asks for control again, so a TRV held back is
            # tried once more whether or not it has reported since.
            self.real_trvs[entity_id].initialization_held_back_on = ()
        self._refresh_temperature_range()
        await check_critical_entities(self)
        publish_kernel_verdict(self)
        self.async_write_ha_state()
        if released or self.startup_running or self.devices_released:
            return
        # The cycles the take-back starts answer the take-back, the one that
        # sets up a TRV that arrived meanwhile included.
        if origin is not None:
            self.command_contexts.note_origin(origin)
        await self._initialize_arrived_trvs()
        await self._external_temperature_keepalive()
        request_control_cycle(self, origin=origin)

    def _restored_released_trvs(self) -> set[str]:
        """Return the TRVs the saved state names as released one by one.

        Read with the saved state, before the startup that would otherwise
        initialise them and write to them. A TRV no longer configured for
        this thermostat drops out.
        """
        if self._saved_state is None:
            return set()
        saved = self._saved_state.attributes.get(ATTR_STATE_RELEASED_TRVS)
        if not isinstance(saved, list):
            return set()
        configured = {trv["trv"] for trv in self.all_trvs}
        return {
            entity_id
            for entity_id in saved
            if isinstance(entity_id, str) and entity_id in configured
        }

    async def run_valve_maintenance_service(self) -> None:
        """Entity service: run valve maintenance immediately (ignores schedule).

        Raises
        ------
        ServiceValidationError
            when a run is already in progress, no valve of this thermostat
            has valve maintenance enabled, the devices are released, or every
            valve with valve maintenance enabled is released on its own
        HomeAssistantError
            when the run fails
        """
        if self.in_maintenance:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="valve_maintenance_running",
                translation_placeholders={"device_name": self.device_name},
            )
        if self.devices_released:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="devices_released",
                translation_placeholders={"device_name": self.device_name},
            )
        enabled = collect_maintenance_trvs(self.real_trvs)
        if not enabled:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="valve_maintenance_not_enabled",
                translation_placeholders={"device_name": self.device_name},
            )
        # A released TRV is not exercised. A run that would exercise only
        # released TRVs is refused, as it is for a released room.
        trvs_to_service = [
            entity_id for entity_id in enabled if entity_id not in self.released_trvs
        ]
        if not trvs_to_service:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="trv_released",
                translation_placeholders={
                    "device_name": self.device_name,
                    "entity": ", ".join(enabled),
                },
            )
        # force immediate run
        self.kernel_state = replace(
            self.kernel_state,
            maintenance=maintenance_reschedule(
                self.kernel_state.maintenance, self.clock.now()
            ),
        )
        # The run belongs to the thermostat, not to the service call, so
        # unloading or removing the thermostat stops it, and it puts the TRVs
        # back on the way out. The call waits for it either way; a run the
        # removal stopped ends the call without an error.
        run = self._spawn_owned(
            self._run_valve_maintenance(trvs_to_service),
            name=f"bt_valve_maintenance_{self.device_name}",
        )
        if run is None:
            return
        try:
            await run
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if not run.cancelled() or (
                current is not None and current.cancelling() > 0
            ):
                raise
            _LOGGER.info(
                "better_thermostat %s: valve maintenance stopped with the thermostat",
                self.device_name,
            )
        except Exception as err:
            _LOGGER.exception(
                "better_thermostat %s: valve maintenance failed", self.device_name
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="valve_maintenance_failed",
                translation_placeholders={"device_name": self.device_name},
            ) from err

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature.

        The published range spans both channels, because Home Assistant checks
        the heating and the cooling target against it alike; each target is
        held to its own channel's range afterwards.

        Returns
        -------
        float
                the minimum temperature.
        """
        return min(
            get_heat_temperature_range(self)[0], get_cool_temperature_range(self)[0]
        )

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature.

        Returns
        -------
        float
                the maximum temperature.
        """
        return max(
            get_heat_temperature_range(self)[1], get_cool_temperature_range(self)[1]
        )

    @property
    @override
    def supported_features(self) -> ClimateEntityFeature:
        """Return the list of supported features.

        Returns
        -------
        array
                Supported features.
        """
        if self.cooler_entity_id is not None:
            return (
                ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
                | ClimateEntityFeature.PRESET_MODE
                | ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.TURN_ON
            )
        return (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.TURN_ON
        )

    @property
    @override
    def preset_mode(self) -> str:
        """Return the current preset mode."""
        return self.preset_mgr.mode

    def _advance_preset_region(self) -> None:
        """Advance the kernel's mode region to the preset manager's mode.

        The preset manager holds the preset the entity publishes and the
        control cycle reads; the mode region keeps the kernel's copy, which
        the flight recorder stores with every decision. Every write to the
        preset manager's mode is followed by this call. A boost left for
        another preset, whichever way, is no longer running.
        """
        self.kernel_state = replace(
            self.kernel_state,
            mode=mode_set_preset(self.kernel_state.mode, self.preset_mgr.mode),
            boost=boost_follow_preset(
                self.kernel_state.boost, parse_preset(self.preset_mgr.mode)
            ),
        )

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode (HA async API).

        NOTE:
            Home Assistant calls `async_set_preset_mode` directly when present.
            A coroutine named `set_preset_mode` (without the `async_` prefix)
            would be assumed synchronous and executed via `run_in_executor`,
            raising "set_preset_mode cannot be used with run_in_executor".

        A preset an automation selects while nobody is there is what the room
        returns to, and changes nothing before.
        """
        if keep_preset_for_return(self, preset_mode, call_context(self)):
            return
        _select_preset(
            self,
            preset_mode,
            cause=ChangeCause.PRESET,
            origin=call_context(self),
            by_user=True,
        )

    @callback
    def end_boost_when_over(self) -> None:
        """Return to the preset before the boost once the boost is over.

        The room temperature events and the ladder tick ask this, and so does
        the startup before its first control cycle: a boost whose end passed
        while the thermostat was down writes its target to no device. The end
        is the thermostat's own change: it answers no call, and it leaves a
        room that is off switched off. A preset that is no longer offered
        gives way to ``PRESET_NONE``. While nobody is there, a boost that
        interrupted the absence gives way to the lowered room.

        A report a control cycle holds back can be the user's word at a TRV,
        which outranks the end, so the boost runs on until the cycle has read
        it. The cycle asks this again right after.
        """
        running = self.kernel_state.boost
        if self.startup_running or running is None:
            return
        now = self.clock.utcnow()
        room_temperature = _measured_room_temperature(self)
        target_temperature = compared_heat_target(self)
        boost = boost_observe(
            boost_cap_start(running, now), room_temperature, target_temperature
        )
        if boost != running:
            self.kernel_state = replace(self.kernel_state, boost=boost)
            self.async_write_ha_state()
        if not boost_is_over(
            boost,
            now=now,
            duration_minutes=self.boost_duration_minutes,
            room_temperature=room_temperature,
            target_temperature=target_temperature,
        ) or any(trv.report_unread for trv in self.real_trvs.values()):
            return
        _LOGGER.debug(
            "better_thermostat %s: the boost is over, returning to preset %s",
            self.device_name,
            boost.preset_before,
        )
        if lower_after_boost(self):
            return
        _select_preset(
            self,
            (
                str(boost.preset_before)
                if boost.preset_before in self.preset_mgr.available_modes
                else PRESET_NONE
            ),
            cause=ChangeCause.BOOST_ENDED,
            origin=None,
            by_user=False,
        )

    @callback
    def select_own_preset(self, preset_mode: str, cause: ChangeCause) -> None:
        """Select a preset on the thermostat's own account, for ``cause``."""
        _select_preset(self, preset_mode, cause=cause, origin=None, by_user=False)

    @callback
    def reapply_preset(self, cause: ChangeCause, origin: Context | None) -> None:
        """Apply the selected preset again after what it stands for changed."""
        _select_preset(
            self, self.preset_mgr.mode, cause=cause, origin=origin, by_user=False
        )

    def save_own_targets(self, heat: float | None, cool: float | None) -> None:
        """Save the targets a switch to ``PRESET_NONE`` brings back."""
        self.preset_mgr.saved_temperature = heat
        self._preset_cool_temperature = cool

    def ordered_targets(
        self, heat: float | None, cool: float | None, *, cool_leads: bool
    ) -> tuple[float | None, float | None]:
        """Return a pair of targets with the cooling one above the heating one.

        Of a pair that is not in order the heating target yields when
        ``cool_leads``, and the cooling target otherwise. The one that yields
        stays in its range, also where that leaves the two on one value.
        """
        if heat is None or cool is None or cool > heat:
            return heat, cool
        if cool_leads:
            below = cool - normalize_step(self.bt_target_temperature_step)
            return max(below, get_heat_temperature_range(self)[0]), cool
        return heat, _cool_target_above(
            heat, self.bt_target_temperature_step, get_cool_temperature_bounds(self)[1]
        )

    def targets_of_preset(self, preset_mode: str) -> tuple[float | None, float | None]:
        """Return the heating and the cooling target a preset would apply.

        ``PRESET_NONE`` stands for the user's own targets, which are saved
        while a preset replaces them. A target that is not known, and the
        cooling target of a room without a cooler, is ``None``.
        """
        if preset_mode == PRESET_NONE:
            heat = self.preset_mgr.saved_temperature
            cool = self._preset_cool_temperature
        else:
            heat = self.preset_mgr.get_temperature(preset_mode)
            cool = self._preset_cool_temperatures.get(preset_mode)
        applied = None if heat is None else self._applied_target(heat)
        if cool is None or self.cooler_entity_id is None:
            return applied, None
        heating = self.heat_target_temperature if applied is None else applied
        return applied, self._preset_cool_target(cool, heating)

    # The synchronous half of the ClimateEntity preset API. Home Assistant core
    # calls `async_set_preset_mode`, so this entry point serves callers outside
    # core and hands the work to the async method.
    @override
    def set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode (HA sync API).

        Schedules :meth:`async_set_preset_mode` on the event loop and returns
        without waiting for it, so the state update propagates asynchronously.
        """
        if self.hass is None:
            return
        # Schedule without waiting; state updates will propagate asynchronously.
        self._spawn_owned(
            self.async_set_preset_mode(preset_mode),
            name=f"bt_set_preset_{self.device_name}",
        )

    @property
    @override
    def preset_modes(self) -> list[str]:
        """Return the available preset modes."""
        return self.preset_mgr.available_modes

    async def reset_pid_learnings_service(
        self,
        apply_pid_defaults: bool = False,
        defaults_kp: float | None = None,
        defaults_ki: float | None = None,
        defaults_kd: float | None = None,
    ) -> None:
        """Entity service: reset learned PID state for this entity.

        Clears every PIDState entry of this entity (all TRVs) and schedules
        a save. With ``apply_pid_defaults`` it then sets the given gains, or
        the PIDParams defaults, as the gains set by hand on every TRV.

        Raises
        ------
        HomeAssistantError
            when startup has not loaded the learned state yet, or the reset
            fails
        """
        state_mgr = self.state_mgr
        if not self.state_loaded:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pid_state_not_ready",
                translation_placeholders={"device_name": self.device_name},
            )
        try:
            prefix = f"{self._unique_id}:"
            count = state_mgr.reset_pid_states(prefix)
            _LOGGER.info(
                "better_thermostat %s: reset %d PID learning state entries (prefix=%s)",
                self.device_name,
                count,
                prefix,
            )
            seeded = 0
            if apply_pid_defaults:
                defaults = PIDParams()
                kp = float(defaults_kp) if defaults_kp is not None else defaults.kp
                ki = float(defaults_ki) if defaults_ki is not None else defaults.ki
                kd = float(defaults_kd) if defaults_kd is not None else defaults.kd
                for entity_id in self.real_trvs:
                    key = build_pid_loop_key(self, entity_id)
                    pid_state = state_mgr.get_pid(key)
                    pid_state.pid_kp = kp
                    pid_state.pid_ki = ki
                    pid_state.pid_kd = kd
                    pid_state.auto_tune = False
                    state_mgr.set_pid(key, pid_state)
                    seeded += 1
                _LOGGER.info(
                    "better_thermostat %s: applied PID defaults (kp=%.3f ki=%.3f kd=%.3f) to %d TRV(s)",
                    self.device_name,
                    kp,
                    ki,
                    kd,
                    seeded,
                )
            self.schedule_save_state()
            announce_learned_state(self.hass, self._unique_id)
            if seeded:
                # Kick the control loop so the new gains are used promptly
                request_control_cycle(self, origin=call_context(self))
        except Exception as err:
            _LOGGER.exception(
                "better_thermostat %s: resetting the PID learnings failed",
                self.device_name,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pid_reset_failed",
                translation_placeholders={"device_name": self.device_name},
            ) from err

    async def reset_sleep_learnings_service(self) -> None:
        """Entity service: forget what past nights taught about the resting valve.

        Raises
        ------
        HomeAssistantError
            when startup has not loaded the learned state yet
        """
        if not self.state_loaded:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pid_state_not_ready",
                translation_placeholders={"device_name": self.device_name},
            )
        self.state_mgr.forget_rest_lessons()
        self.schedule_save_state()
        announce_learned_state(self.hass, self._unique_id)

    async def _async_update_ema_periodic(self, now: datetime | None = None) -> None:
        """Periodically update the EMA filter to ensure it converges even if sensor is silent."""
        # Skip if startup is still running to avoid race conditions or confusing logs
        if self.startup_running:
            return

        _LOGGER.debug(
            "better_thermostat %s: _async_update_ema_periodic triggered",
            self.device_name,
        )

        last_raw = self.room_temperature
        try:
            _LOGGER.debug(
                "better_thermostat %s: updating EMA with last_raw=%s",
                self.device_name,
                last_raw,
            )

            published_before = self._minute_tick_attributes()

            # Calculate slope from EMA change
            old_ema = self.room_temperature_ema
            old_ts = self._slope_periodic_last_ts
            now_ts = self.clock.monotonic()

            new_ema = _update_room_temperature_ema(self, float(last_raw))

            if old_ema is not None and old_ts is not None:
                elapsed_minutes = (now_ts - old_ts) / 60.0
                if elapsed_minutes > 0.1:  # Avoid division by zero or tiny steps
                    delta_kelvin = new_ema - old_ema
                    slope = delta_kelvin / elapsed_minutes
                    self.temperature_slope = slope
                    _LOGGER.debug(
                        "better_thermostat %s: periodic slope calc: old_ema=%.3f new_ema=%.3f dt=%.2fmin -> slope=%.4f K/min",
                        self.device_name,
                        old_ema,
                        new_ema,
                        elapsed_minutes,
                        slope,
                    )

            self._slope_periodic_last_ts = now_ts

            _LOGGER.debug(
                "better_thermostat %s: periodic EMA result=%.3f",
                self.device_name,
                new_ema,
            )
            # The EMA sensors read the filter from this entity and update
            # on its state changes, so a write is what publishes the tick.
            # A tick that moves no published value writes nothing.
            if self._minute_tick_attributes() != published_before:
                self.async_write_ha_state()
        except Exception as e:
            _LOGGER.error(
                "better_thermostat %s: error in _async_update_ema_periodic: %s",
                self.device_name,
                e,
                exc_info=True,
            )

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep regulating under the new entity_id.

        The control loop, the learned state and the listeners on the devices
        and sensors are keyed on the config entry and on the devices' ids.
        Only what follows the thermostat's own state has to change over, and
        it does so before the first state is published under the new id.
        """
        super().async_entity_id_changed(old_entity_id)
        announce_thermostat_renamed(self.hass, self._unique_id)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        # Terminate the startup retry loop so an entity whose dependencies
        # never became available does not keep polling after unload.
        self.kernel_state = replace(
            self.kernel_state, lifecycle=lifecycle_stop(self.kernel_state.lifecycle)
        )
        # The plateau timer is scheduled on hass, not on the entity, so a
        # pending one outlives the unload and would write the external
        # temperature to TRVs this entity no longer drives. Awaiting the
        # workers below yields to the loop, which is long enough for a due
        # timer to fire, so it goes first.
        if self.plateau_timer_cancel is not None:
            self.plateau_timer_cancel()
            self.plateau_timer_cancel = None
        # A TRV held back for its offset entity watches that entity on hass.
        for trv in self.real_trvs.values():
            if trv.stop_offset_return_watch is not None:
                trv.stop_offset_return_watch()
        # The owned tasks are cancelled before anything is awaited, for the same
        # reason: several of them write to TRVs, and awaiting the workers below
        # hands the loop back long enough for a ready one to take its turn.
        owned_tasks = list(self._owned_tasks)
        self._owned_tasks.clear()
        for owned_task in owned_tasks:
            owned_task.cancel()
        # The write watchdogs and retries the control loop starts run on the
        # task manager and wait for minutes; closing it also stops the workers
        # below from starting new ones while they wind down.
        owned_tasks.extend(self.task_manager.cancel_all())
        # The control, window and door queues are all cancelled before any is
        # awaited. A queue that already ended with an error is logged and does
        # not stop the removal, which still has the other queues to stop and
        # the final save to wait for.
        workers = [
            task
            for task in (self._control_task, self._window_task, self._door_task)
            if task is not None
        ]
        for worker in workers:
            worker.cancel()
        results = await asyncio.gather(*workers, return_exceptions=True)
        for worker, result in zip(workers, results):
            if isinstance(result, Exception):
                _LOGGER.error(
                    "better_thermostat %s: %s had ended with an error",
                    self.device_name,
                    worker.get_name(),
                    exc_info=result,
                )
        if owned_tasks:
            await asyncio.gather(*owned_tasks, return_exceptions=True)
        # The final save started by the on_remove callback finishes before
        # the unload does; removing the entry deletes the stores after the
        # unload, and a write landing later would recreate them. The wait
        # has no timeout of its own: Home Assistant cancels the background
        # task when it starts to stop, which ends the wait.
        await self.wait_for_final_save()
        await self.write_logs.close()
        await super().async_will_remove_from_hass()

    @property
    def state_in_memory(self) -> StateManager | None:
        """Return the state manager that still saves this entity's state.

        ``None`` before the stored state is loaded and once the entity is
        removed, when its final save is under way or done.
        """
        if self.is_removed or not self.state_loaded:
            return None
        return self.state_mgr

    async def wait_for_final_save(self) -> None:
        """Wait for the save the removal started, if one is under way."""
        final_flush = self._final_flush_task
        if final_flush is not None and not final_flush.done():
            await asyncio.wait({final_flush})


if TYPE_CHECKING:
    from . import BetterThermostatConfigEntry
    from .model_fixes.types import ModelFixHost

    def _as_model_fix_host(entity: BetterThermostat) -> ModelFixHost:
        """State that this entity provides the model-fix quirk surface.

        The quirks receive the entity as their ``self`` through the
        dynamically imported quirks module, a path no call site types. This
        conversion is the one place a checker compares the entity against
        ``ModelFixHost``, so a member the protocol declares and the entity
        does not provide is an error here.
        """
        return entity
