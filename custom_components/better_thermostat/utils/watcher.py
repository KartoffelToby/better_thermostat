"""Watcher helpers to verify the presence and state of configured entities.

This module contains utility functions to verify entities, check batteries,
and raise Home Assistant issues if an entity is missing or unavailable.

Supports degraded mode operation where optional sensors (window, door,
humidity, outdoor, weather) can be unavailable without blocking thermostat
operation.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
import logging
import math
from typing import TYPE_CHECKING, Final, TypedDict

from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import issue_registry as ir
from homeassistant.util.unit_conversion import TemperatureConverter

from custom_components.better_thermostat.core.fsm.control_mode import (
    LadderParams,
    step as control_mode_step,
    step_ladder as control_mode_step_ladder,
)
from custom_components.better_thermostat.core.offset_limit import (
    CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS,
    OffsetAtLimit,
    advance_offset_at_limit,
    compute_offset_correction,
    is_correction_inside_limit,
    is_correction_past_limit,
    is_offset_stuck_at_limit,
    limit_held_by,
)
from custom_components.better_thermostat.model_fixes.model_quirks import (
    is_plausible_trv_temperature,
    local_calibration_shifts_setpoint,
    trv_state_unknown_as_available,
)
from custom_components.better_thermostat.utils.clock import wait_for_ha_timer
from custom_components.better_thermostat.utils.helpers import (
    async_fire_logbook_entry,
    attr_to_celsius,
    configured_calibration_mode,
    convert_to_float_celsius,
    device_released,
    entry_issue_id,
    is_reasonable_temperature,
)
from custom_components.better_thermostat.utils.scheduler import request_control_cycle

from .const import (
    CONF_CALIBRATION_MODE,
    DOMAIN,
    VALVE_CALIBRATION_MODES,
    CalibrationOutput,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from custom_components.better_thermostat.climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# Window after startup during which a transition into degraded mode is logged
# at DEBUG and does not raise a Home Assistant repair. Slow integrations
# (cloud weather, Ecowitt, etc.) often need several minutes to publish their
# first state.
STARTUP_DEGRADED_GRACE_PERIOD = timedelta(minutes=5)

# Grace window after startup during which a temporarily unavailable TRV does
# not raise a ``missing_entity`` repair issue. Cloud-backed integrations (e.g.
# Tado) can take a while to reconnect after a HA reboot or network outage; the
# startup waiting loop already covers the initial load, but this protects
# against brief post-startup instability before surfacing a repair.
STARTUP_CRITICAL_GRACE_PERIOD = timedelta(minutes=2)

# States considered unavailable
UNAVAILABLE_STATES: Final[frozenset[str | None]] = frozenset(
    {STATE_UNAVAILABLE, None, "missing", "unavail"}
)

# Held apart from the above because a TRV can report ``unknown`` while it is
# reachable and taking commands: the mode it is driven through is not one its
# climate entity describes.
UNKNOWN_STATES: Final[frozenset[str | None]] = frozenset({STATE_UNKNOWN})

# States in which an entity reports nothing usable.
UNAVAILABLE_OR_UNKNOWN_STATES: Final = UNAVAILABLE_STATES | UNKNOWN_STATES

# Seconds a battery entity that had nothing to report is left alone before it
# is read again. Both availability checks run on nearly every event, so
# without the pause an entity that publishes no level would cost a state
# lookup and an entity state write on every one of them.
BATTERY_REREAD_DELAY_SECONDS = 300.0


def is_entity_available(
    hass: HomeAssistant, entity: str | None, state_unknown_as_available: bool = False
) -> bool:
    """Check if an entity is available without side effects.

    Parameters
    ----------
    hass :
        Home Assistant instance
    entity : str
        Entity ID to check
    state_unknown_as_available : bool
        Whether an ``unknown`` state counts as available. Only a model
        whose quirk says so passes True here; by default an entity that
        says nothing leaves its device unaccounted for.

    Returns
    -------
    bool
        True if entity exists and is in a valid state
    """
    if entity is None:
        return False
    entity_states = hass.states.get(entity)
    if entity_states is None:
        return False
    if state_unknown_as_available:
        return entity_states.state not in UNAVAILABLE_STATES
    return entity_states.state not in UNAVAILABLE_OR_UNKNOWN_STATES


def is_trv_available(self: BetterThermostat, entity_id: str) -> bool:
    """Check if a TRV is available, its model's reading of ``unknown`` included.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    entity_id : str
        Entity ID of the TRV to check

    Returns
    -------
    bool
        True if the TRV exists and is in a state it can be driven in
    """
    return is_entity_available(
        self.hass, entity_id, trv_state_unknown_as_available(self, entity_id)
    )


def room_sensor_unit(state: State, system_unit: str) -> str:
    """Return the unit a room sensor state reports its temperature in.

    A sensor states its unit in ``unit_of_measurement``; any other unit
    attribute it carries does not describe its state. A sensor that names
    no unit, or an empty one, reports in the Home Assistant system unit.

    Parameters
    ----------
    state : State
        The state the room sensor publishes
    system_unit : str
        The configured system temperature unit, used as fallback

    Returns
    -------
    str
        The unit of the state's value
    """
    unit = state.attributes.get("unit_of_measurement")
    return unit if isinstance(unit, str) and unit else system_unit


def room_sensor_reading(self: BetterThermostat, state: State | None) -> float | None:
    """Return the room temperature a room sensor state carries.

    An available sensor whose state is no number, or a number outside the
    plausible range, carries no room temperature any more than a missing
    one does: the room cannot be controlled on it. A state that names no
    unit is read in the Home Assistant system unit.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    state : State | None
        The state the room sensor publishes

    Returns
    -------
    float | None
        The room temperature in Celsius, or ``None`` when the state carries
        no plausible one
    """
    if state is None or state.state in UNAVAILABLE_OR_UNKNOWN_STATES:
        return None
    value = convert_to_float_celsius(
        state.state,
        self.device_name,
        "room_sensor_reading()",
        unit_of_measurement=room_sensor_unit(
            state, self.hass.config.units.temperature_unit
        ),
    )
    if not is_reasonable_temperature(value):
        return None
    return value


def reachable_trv_temperature(self: BetterThermostat, entity_id: str) -> float | None:
    """Return a TRV's stored internal temperature while the TRV reports one.

    A stored reading only counts while its TRV is available and its current
    state carries a convertible, plausible internal temperature: a value kept
    from before an outage describes a device that no longer reports, and the
    handler keeps the stored value across a report it cannot use, such as a
    marker value, which the device does not confirm either.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    entity_id : str
        Entity ID of the TRV to read

    Returns
    -------
    float | None
        The internal temperature in °C, or None when the TRV is not tracked,
        not available, holds no finite reading, or reports no usable one
    """
    trv = self.real_trvs.get(entity_id)
    if trv is None:
        return None
    value = trv.current_temperature
    if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    if not is_trv_available(self, entity_id):
        return None
    reported = attr_to_celsius(
        self,
        self.hass.states.get(entity_id),
        "current_temperature",
        None,
        "reachable_trv_temperature()",
    )
    if not is_plausible_trv_temperature(self, entity_id, reported):
        return None
    return float(value)


class BatteryReading(TypedDict):
    """The battery entity of a device and the level it last reported.

    ``battery`` is the battery entity's state as published, and ``None``
    until it has reported a level.
    """

    battery_id: str
    battery: str | None


def get_battery_status(self: BetterThermostat, entity: str) -> None:
    """Read a battery entity for a device and update internal state.

    Uses the provided mapping stored in `self.devices_states`.

    A battery entity that is itself unavailable, or that has not published a
    level yet, has nothing worth storing: the placeholder would take the place
    of a reading. The stored slot is left untouched in that case and the read
    is retried once ``BATTERY_REREAD_DELAY_SECONDS`` have passed.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    entity : str
        Entity ID of the device whose battery entity is read
    """
    info = self.devices_states.get(entity)
    if info is None:
        return
    battery_id = info.get("battery_id")
    if battery_id is None:
        return

    battery_state = self.hass.states.get(battery_id)
    level = None if battery_state is None else battery_state.state
    if level in UNAVAILABLE_OR_UNKNOWN_STATES:
        self._next_battery_read[entity] = (
            self.clock.monotonic() + BATTERY_REREAD_DELAY_SECONDS
        )
        return

    self._next_battery_read.pop(entity, None)
    self.devices_states[entity] = {"battery": level, "battery_id": battery_id}
    self.async_write_ha_state()


def refresh_battery_reading(
    self: BetterThermostat, entity: str, *, recovered: bool
) -> None:
    """Read an available entity's battery, but only when it says something new.

    Both availability checks run on nearly every event, and each read costs
    an entity state write. A pass therefore reads the battery only on the
    first pass after startup, while it is still unpopulated, when the entity
    has just come back from an outage, or when the battery entity reports a
    level other than the stored one. Comparing against that level is an
    in-memory state lookup.

    An unpopulated reading can also mean that the battery entity itself had
    nothing to report, which would otherwise put a read on every pass, so
    those retries wait out ``BATTERY_REREAD_DELAY_SECONDS``.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    entity : str
        Entity ID whose battery reading may need refreshing
    recovered : bool
        True when the entity has just become available again, whose stored
        reading may have gone stale during the outage
    """
    info = self.devices_states.get(entity)
    if info is None or info.get("battery_id") is None:
        # No battery entity is mapped to this one, so there is nothing for
        # get_battery_status to read.
        return

    # Coming back from an outage is the one moment worth reading whatever the
    # earlier passes found, so neither reason to skip applies to it.
    if not recovered:
        retry_at = self._next_battery_read.get(entity)
        if retry_at is not None:
            # A retry is pending because the battery entity had nothing to
            # report. Whatever level is stored is the one from before that,
            # so holding a level is not a reason to skip here — only the
            # wait is, or the reading would stay stale until the next outage.
            if self.clock.monotonic() < retry_at:
                return
        elif info.get("battery") is not None:
            # A stored level stays current only as long as the battery entity
            # agrees with it, and it ages while its device stays available.
            # A battery entity with no level to offer leaves the stored one
            # standing.
            battery_state = self.hass.states.get(info["battery_id"])
            level = None if battery_state is None else battery_state.state
            if level == info["battery"] or level in UNAVAILABLE_OR_UNKNOWN_STATES:
                return

    get_battery_status(self, entity)


def get_optional_sensors(self: BetterThermostat) -> list[str]:
    """Return list of optional sensor entity IDs.

    Optional sensors are those that can be unavailable without
    blocking thermostat operation (degraded mode).

    The contact sensors (window, door) belong here precisely because a
    lost one counts as closed: heating continues, so the outage has no
    other visible symptom and degraded mode is the only thing that
    surfaces it.

    The cooler belongs here too: while it is unavailable the heating
    side keeps running, so the outage has no other visible symptom and
    degraded mode is the only thing that surfaces it.

    Returns
    -------
    list
        List of optional sensor entity IDs
    """
    optional: list[str] = []
    if self.window_sensor_entity_id:
        optional.append(self.window_sensor_entity_id)
    if self.door_sensor_entity_id:
        optional.append(self.door_sensor_entity_id)
    if self.humidity_sensor_entity_id:
        optional.append(self.humidity_sensor_entity_id)
    if self.outdoor_sensor_entity_id:
        optional.append(self.outdoor_sensor_entity_id)
    if self.flow_sensor_entity_id:
        optional.append(self.flow_sensor_entity_id)
    if self.weather_entity_id:
        optional.append(self.weather_entity_id)
    # An actuator rather than a sensor, watched on the same terms because
    # its loss leaves the thermostat running.
    if self.cooler_entity_id:
        optional.append(self.cooler_entity_id)
    return optional


def should_report_unavailable_trvs(
    guard: State | None, now: datetime, grace_seconds: float
) -> bool:
    """Decide whether an unavailable TRV is reported, as the availability guard sees it.

    The guard is an entity that says whether the TRVs are expected to have
    power: ``on`` when they are, ``off`` when the heating system that feeds
    them is switched off. A TRV that is unavailable while it is expected to
    be unpowered is not a fault. One that is still unavailable once the
    guard has been ``on`` for the grace period is.

    Parameters
    ----------
    guard : State | None
        The guard's state, or ``None`` when no guard is configured or the
        configured one does not exist.
    now : datetime
        The current time.
    grace_seconds : float
        How long after the guard turned ``on`` a TRV is given to come back.

    Returns
    -------
    bool
        True when an unavailable TRV is reported. Without a guard, and with a
        guard in any state other than ``on`` or ``off``, it is: a guard that
        says nothing cannot vouch for an outage.
    """
    if guard is None:
        return True
    if guard.state == STATE_OFF:
        return False
    if guard.state != STATE_ON:
        return True
    return now - guard.last_changed >= timedelta(seconds=grace_seconds)


def availability_guard_state(self: BetterThermostat) -> State | None:
    """Return the state of the configured availability guard, if there is one."""
    guard_entity_id = self.availability_guard_entity_id
    if guard_entity_id is None:
        return None
    return self.hass.states.get(guard_entity_id)


def unavailable_trvs_reportable(self: BetterThermostat) -> bool:
    """Return whether an unavailable TRV of this thermostat is reported now."""
    guard = availability_guard_state(self)
    if guard is None:
        return True
    return should_report_unavailable_trvs(
        guard, self.clock.now(), self.availability_guard_grace_seconds
    )


def get_critical_entities(self: BetterThermostat) -> list[str]:
    """Return list of critical entity IDs.

    Critical entities are TRVs - without them the thermostat cannot function.
    The room temperature sensor is semi-critical (can fall back to TRV temperature).

    Returns
    -------
    list
        List of critical entity IDs (TRVs)
    """
    critical: list[str] = []
    if self.real_trvs:
        critical.extend(list(self.real_trvs.keys()))
    return critical


async def check_critical_entities(self: BetterThermostat) -> None:
    """Keep the error list and the repair issues of the TRVs current.

    Every event handler runs it, and none waits on its outcome: an
    unavailable TRV holds back no event, because the control cycle leaves
    unreachable TRVs out and serves the rest of the room. Optional sensors
    are not checked here.

    During a startup grace period (``_critical_grace_until``), unavailable
    TRVs do not raise a Home Assistant repair issue — slow integrations
    (e.g. cloud-backed Tado valves) are given time to come online. The issue
    is created once the grace window elapses if the entity is still missing.

    While the availability guard says the TRVs have no power, or has said
    they have it for less than its grace period, an unavailable TRV is not
    an error: it raises no issue, and one it raised before the guard turned
    off is withdrawn, also during a startup grace period. Should it still be unavailable once the guard has been
    ``on`` for the grace period, it is reported then.

    When an entity becomes available again, any previously raised
    ``missing_entity_*`` issue is cleared automatically (and idempotently,
    so stale issues from a previous run are also removed).

    While the devices are released, an outage is the user's business: no
    TRV is reported, and an issue an earlier outage raised is withdrawn. The
    same holds for a TRV released on its own. The check after the devices
    or the TRV are taken back reports what is still missing.
    """
    critical = get_critical_entities(self)
    in_grace = self.clock.now() < self._critical_grace_until
    reportable = unavailable_trvs_reportable(self)

    for entity in critical:
        if device_released(self, entity):
            if entity in self.devices_errors:
                self.devices_errors.remove(entity)
                self.async_write_ha_state()
            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                entry_issue_id(self._config_entry_id, "missing_entity", entity),
            )
            continue
        if not is_trv_available(self, entity):
            # The guard goes first: the startup grace only defers new
            # reports, and a report made before it was armed again still
            # goes with the guard.
            if not reportable:
                _withdraw_outage_report(self, entity)
            elif in_grace:
                _LOGGER.debug(
                    "better_thermostat %s: Critical entity %s is unavailable "
                    "during startup grace period; deferring repair issue",
                    self.device_name,
                    entity,
                )
            elif entity not in self.devices_errors:
                # Both the log line and the repair announce the outage, so
                # both follow the transition into it. The check runs on every
                # trigger and on every pass of the startup wait loop, and an
                # entity that stays away would otherwise be announced for as
                # long as it is gone.
                _LOGGER.warning(
                    "better_thermostat %s: Critical entity %s is unavailable",
                    self.device_name,
                    entity,
                )
                self.devices_errors.append(entity)
                self.async_write_ha_state()
                ir.async_create_issue(
                    hass=self.hass,
                    domain=DOMAIN,
                    config_entry_id=self._config_entry_id,
                    issue_id=entry_issue_id(
                        self._config_entry_id, "missing_entity", entity
                    ),
                    is_fixable=False,
                    is_persistent=False,
                    learn_more_url="https://better-thermostat.org/faq/missing-entity",
                    severity=ir.IssueSeverity.ERROR,
                    translation_key="missing_entity",
                    translation_placeholders={
                        "entity": entity,
                        "name": self.device_name,
                    },
                )
        else:
            recovered = entity in self.devices_errors
            # Clear error if entity is now available (covers recovery after an
            # outage and stale issues from a previous run).
            if recovered:
                _LOGGER.info(
                    "better_thermostat %s: Critical entity %s is available again",
                    self.device_name,
                    entity,
                )
                self.devices_errors.remove(entity)
                self.async_write_ha_state()
            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                entry_issue_id(self._config_entry_id, "missing_entity", entity),
            )
            refresh_battery_reading(self, entity, recovered=recovered)


def _withdraw_outage_report(self: BetterThermostat, entity: str) -> None:
    """Take back the error and the repair issue of a TRV the guard excuses.

    The guard can turn off after the TRVs have dropped out, so a TRV may
    already have been reported. The report goes with the guard rather than
    with the TRV: the TRV is reported anew if it is still unavailable once
    the guard has been on for its grace period.
    """
    if entity in self.devices_errors:
        _LOGGER.info(
            "better_thermostat %s: Critical entity %s is unavailable while the "
            "availability guard %s does not expect it to be reachable; no longer "
            "reported",
            self.device_name,
            entity,
            self.availability_guard_entity_id,
        )
        self.devices_errors.remove(entity)
        self.async_write_ha_state()
    else:
        _LOGGER.debug(
            "better_thermostat %s: Critical entity %s is unavailable while the "
            "availability guard %s does not expect it to be reachable",
            self.device_name,
            entity,
            self.availability_guard_entity_id,
        )
    ir.async_delete_issue(
        self.hass,
        DOMAIN,
        entry_issue_id(self._config_entry_id, "missing_entity", entity),
    )


def get_device_errors(self: BetterThermostat) -> list[str]:
    """Return the TRVs the thermostat's ``errors`` attribute lists.

    A TRV is listed while it is unavailable and while it does not take the
    setpoint Better Thermostat keeps writing to it, each TRV once.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance

    Returns
    -------
    list[str]
        Entity ids of the TRVs in error, the unavailable ones first
    """
    errors = list(self.devices_errors)
    errors.extend(
        entity_id
        for entity_id, trv in self.real_trvs.items()
        if trv.setpoint_unapplied_reported and entity_id not in errors
    )
    return errors


def _displayed_temperature(self: BetterThermostat, celsius: float) -> str:
    """Return a setpoint in °C as a repair issue shows it, in the system unit."""
    unit = self.hass.config.units.temperature_unit
    value = TemperatureConverter.convert(celsius, UnitOfTemperature.CELSIUS, unit)
    return f"{round(value, 1)} {unit}"


def report_invalid_valve_calibration(self: BetterThermostat, entity_id: str) -> None:
    """Flag a stored controller that cannot drive the device's sole actuator.

    Called before device writes in each control cycle, including the initial
    startup cycle. The entry stays loaded so the ordinary valve path can close
    it and retry failures; changing its options reloads it and removes the issue.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance.
    entity_id : str
        Entity id of the TRV whose stored controller is checked.
    """
    trv = self.real_trvs[entity_id]
    if (
        not trv.uses_valve_only_control
        or configured_calibration_mode(trv.advanced) in VALVE_CALIBRATION_MODES
    ):
        return
    ir.async_create_issue(
        hass=self.hass,
        domain=DOMAIN,
        config_entry_id=self._config_entry_id,
        issue_id=entry_issue_id(
            self._config_entry_id, "invalid_valve_calibration", entity_id
        ),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        learn_more_url="https://better-thermostat.org/working-devices/compatibility",
        translation_key="invalid_valve_calibration",
        translation_placeholders={
            "name": self.device_name,
            "entity": entity_id,
            "mode": str(trv.advanced.get(CONF_CALIBRATION_MODE)),
        },
    )


def report_unapplied_setpoint(
    self: BetterThermostat,
    entity_id: str,
    wanted: float,
    held: float,
    retry_interval_seconds: float,
) -> None:
    """Report a TRV that does not take the setpoint written to it.

    The TRV joins the thermostat's errors and gets a repair issue, once per
    run of writes it did not take; ``clear_unapplied_setpoint`` takes both
    back. Every further report of the run brings the issue's setpoints up to
    date, so it names what the latest cycle wants and the TRV holds. The
    registry leaves an issue whose shown values did not change untouched.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    wanted : float
        The setpoint in °C Better Thermostat writes
    held : float
        The setpoint in °C the TRV reports instead
    retry_interval_seconds : float
        How long Better Thermostat waits before it writes the setpoint again
    """
    trv = self.real_trvs[entity_id]
    first_report = not trv.setpoint_unapplied_reported
    if first_report:
        trv.setpoint_unapplied_reported = True
        _LOGGER.warning(
            "better_thermostat %s: TRV %s did not take the target temperature %s "
            "after %d writes and reports %s; writing it again every %.0f minutes "
            "at most",
            self.device_name,
            entity_id,
            wanted,
            trv.unapplied_setpoint_writes,
            held,
            retry_interval_seconds / 60.0,
        )
    ir.async_create_issue(
        hass=self.hass,
        domain=DOMAIN,
        config_entry_id=self._config_entry_id,
        issue_id=entry_issue_id(
            self._config_entry_id, "setpoint_not_applied", entity_id
        ),
        is_fixable=False,
        is_persistent=False,
        learn_more_url="https://better-thermostat.org/faq/setpoint-not-applied",
        severity=ir.IssueSeverity.WARNING,
        translation_key="setpoint_not_applied",
        translation_placeholders={
            "name": self.device_name,
            "entity": entity_id,
            "wanted": _displayed_temperature(self, wanted),
            "held": _displayed_temperature(self, held),
        },
    )
    if first_report:
        self.async_write_ha_state()


def clear_unapplied_setpoint(self: BetterThermostat, entity_id: str) -> None:
    """End a TRV's run of setpoint writes it did not take.

    Called when the TRV is seen holding what Better Thermostat wants or last
    wrote. A raised report is taken back with the run.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    """
    trv = self.real_trvs[entity_id]
    trv.unapplied_setpoint_writes = 0
    if not trv.setpoint_unapplied_reported:
        return
    trv.setpoint_unapplied_reported = False
    _LOGGER.info(
        "better_thermostat %s: TRV %s holds the target temperature again",
        self.device_name,
        entity_id,
    )
    ir.async_delete_issue(
        self.hass,
        DOMAIN,
        entry_issue_id(self._config_entry_id, "setpoint_not_applied", entity_id),
    )
    self.async_write_ha_state()


def follow_calibration_offset_at_limit(
    self: BetterThermostat,
    entity_id: str,
    calibration_offset: float | None,
    reported_offset: float | None,
    offset_bounds: tuple[float, float],
    room_temperature: float | None,
    run: OffsetAtLimit | None,
) -> None:
    """Follow a TRV's offset at the limit of its range through one control cycle.

    A cycle continues the run when the offset it asks for and the offset the
    TRV reports sit at the same limit of the range, and the correction the
    gap between room and TRV reading asks for does not lie inside the range
    by more than a step; it counts as past when that correction lies past the
    limit by more than a step. A run that has lasted
    ``CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS`` with at least half of its
    cycles past is reported. A cycle that finds either offset off the limit,
    or the correction inside the range, ends the run and takes a raised
    report back. A cycle that lacks one of its inputs
    observes nothing: the run ends, since it has to be unbroken, and a raised
    report stands. The run is kept on the TRV between cycles; the caller takes
    it off at the start of each cycle and hands it in here, so a cycle that
    never gets this far ends it as well.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    calibration_offset : float | None
        The offset in Kelvin the cycle asks for, after the safety hull;
        ``None`` when the cycle follows no offset
    reported_offset : float | None
        The offset in Kelvin the TRV reports; ``None`` when it is unreadable
    offset_bounds : tuple[float, float]
        The lowest and the highest offset in Kelvin the safety hull lets
        through to the TRV
    room_temperature : float | None
        The room temperature in °C the calibration works from; ``None`` when
        there is none
    run : OffsetAtLimit | None
        The run before this cycle, ``None`` when there is none
    """
    trv = self.real_trvs[entity_id]
    if trv.calibration is CalibrationOutput.HYBRID:
        # Hybrid keeps the offset at the limit on purpose and moves the
        # remainder onto the setpoint. The offset-at-limit repair describes
        # a correction that has nowhere left to go.
        clear_calibration_offset_at_limit(self, entity_id)
        return
    trv_reading = trv.current_temperature
    if (
        calibration_offset is None
        or reported_offset is None
        or room_temperature is None
        or trv_reading is None
    ):
        return
    lower, upper = offset_bounds
    step = trv.local_calibration_step
    limit = limit_held_by(calibration_offset, lower, upper, step)
    correction = compute_offset_correction(
        room_temperature,
        trv_reading,
        reported_offset,
        shifts_setpoint=local_calibration_shifts_setpoint(self, entity_id),
    )
    if (
        limit is None
        or limit_held_by(reported_offset, lower, upper, step) != limit
        or is_correction_inside_limit(correction, limit, step)
    ):
        clear_calibration_offset_at_limit(self, entity_id)
        return
    now_monotonic = self.clock.monotonic()
    run = advance_offset_at_limit(
        run,
        limit,
        now_monotonic,
        past=is_correction_past_limit(correction, limit, step),
    )
    trv.calibration_offset_at_limit = run
    if is_offset_stuck_at_limit(run, now_monotonic):
        report_calibration_offset_at_limit(self, entity_id, limit)


def report_calibration_offset_at_limit(
    self: BetterThermostat, entity_id: str, limit: float
) -> None:
    """Report a TRV whose offset has stayed at a limit of its range.

    The TRV gets a repair issue and the log a warning, once per run;
    ``clear_calibration_offset_at_limit`` takes the issue back.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    limit : float
        The limit in Kelvin the offset stays at
    """
    trv = self.real_trvs[entity_id]
    if trv.calibration_offset_at_limit_reported:
        return
    trv.calibration_offset_at_limit_reported = True
    minutes = round(CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS / 60.0)
    _LOGGER.warning(
        "better_thermostat %s: the calibration offset of TRV %s has stayed at "
        "the limit of its range (%s K) for %d minutes; the TRV does not seem to "
        "apply the offset, or its reading is further from the room temperature "
        "than the range reaches. Target Temperature Based calibration does not "
        "depend on the offset",
        self.device_name,
        entity_id,
        limit,
        minutes,
    )
    ir.async_create_issue(
        hass=self.hass,
        domain=DOMAIN,
        config_entry_id=self._config_entry_id,
        issue_id=entry_issue_id(
            self._config_entry_id, "calibration_offset_at_limit", entity_id
        ),
        is_fixable=False,
        is_persistent=False,
        learn_more_url="https://better-thermostat.org/faq/calibration-offset-at-limit",
        severity=ir.IssueSeverity.WARNING,
        translation_key="calibration_offset_at_limit",
        translation_placeholders={
            "name": self.device_name,
            "entity": entity_id,
            "minutes": str(minutes),
        },
    )


def clear_calibration_offset_at_limit(self: BetterThermostat, entity_id: str) -> None:
    """Take back the report of a TRV whose offset stayed at a limit.

    Called when a control cycle finds the offset off the limit. A change of
    the calibration type or mode reloads the entry, and the unload deletes
    every issue the entry raised.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    """
    trv = self.real_trvs[entity_id]
    if not trv.calibration_offset_at_limit_reported:
        return
    trv.calibration_offset_at_limit_reported = False
    _LOGGER.info(
        "better_thermostat %s: the calibration offset of TRV %s has left the "
        "limit of its range",
        self.device_name,
        entity_id,
    )
    ir.async_delete_issue(
        self.hass,
        DOMAIN,
        entry_issue_id(self._config_entry_id, "calibration_offset_at_limit", entity_id),
    )


def follow_hybrid_compensation_at_limit(
    self: BetterThermostat,
    entity_id: str,
    setpoint_limit: float | None,
    run: OffsetAtLimit | None,
) -> None:
    """Follow a hybrid setpoint that the TRV's target range cannot hold.

    Hybrid calibration absorbs an offset past its range by shifting the
    target temperature. A cycle whose shift still lies past the TRV's
    target range continues the run; a cycle whose shift fits ends it and
    takes a raised report back. A run that has lasted
    ``CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS`` is reported. The run is
    kept on the TRV between cycles; the caller takes it off at the start of
    each cycle and hands it in here.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    setpoint_limit : float | None
        The target-temperature bound in °C the setpoint lies past, ``None``
        when this cycle's shift fits in the range or hybrid did not run
    run : OffsetAtLimit | None
        The run before this cycle, ``None`` when there is none
    """
    trv = self.real_trvs[entity_id]
    if setpoint_limit is None:
        clear_hybrid_compensation_at_limit(self, entity_id)
        return
    now_monotonic = self.clock.monotonic()
    run = advance_offset_at_limit(run, setpoint_limit, now_monotonic, past=True)
    trv.hybrid_compensation_at_limit = run
    if is_offset_stuck_at_limit(run, now_monotonic):
        report_hybrid_compensation_at_limit(self, entity_id, setpoint_limit)


def report_hybrid_compensation_at_limit(
    self: BetterThermostat, entity_id: str, setpoint_limit: float
) -> None:
    """Report a TRV whose hybrid shift stays past its target range.

    The TRV gets a repair issue and the log a warning, once per run;
    ``clear_hybrid_compensation_at_limit`` takes the issue back.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    setpoint_limit : float
        The target-temperature bound in °C the setpoint lies past
    """
    trv = self.real_trvs[entity_id]
    if trv.hybrid_compensation_at_limit_reported:
        return
    trv.hybrid_compensation_at_limit_reported = True
    minutes = round(CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS / 60.0)
    _LOGGER.warning(
        "better_thermostat %s: hybrid calibration of TRV %s has needed a target "
        "past the temperatures the thermostat accepts (%s °C) for %d minutes; "
        "the offset is already at its limit and the remaining difference does "
        "not fit in the target range",
        self.device_name,
        entity_id,
        setpoint_limit,
        minutes,
    )
    ir.async_create_issue(
        hass=self.hass,
        domain=DOMAIN,
        issue_id=entry_issue_id(
            self._config_entry_id, "hybrid_compensation_at_limit", entity_id
        ),
        is_fixable=False,
        is_persistent=False,
        learn_more_url="https://better-thermostat.org/faq/hybrid-calibration",
        severity=ir.IssueSeverity.WARNING,
        translation_key="hybrid_compensation_at_limit",
        translation_placeholders={
            "name": self.device_name,
            "entity": entity_id,
            "minutes": str(minutes),
        },
    )


def clear_hybrid_compensation_at_limit(self: BetterThermostat, entity_id: str) -> None:
    """Take back the report of a hybrid shift that no longer exceeds the range.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity id of the TRV
    """
    trv = self.real_trvs[entity_id]
    if not trv.hybrid_compensation_at_limit_reported:
        return
    trv.hybrid_compensation_at_limit_reported = False
    _LOGGER.info(
        "better_thermostat %s: hybrid calibration of TRV %s fits in the target "
        "range again",
        self.device_name,
        entity_id,
    )
    ir.async_delete_issue(
        self.hass,
        DOMAIN,
        entry_issue_id(
            self._config_entry_id, "hybrid_compensation_at_limit", entity_id
        ),
    )


# Default delays for the optional-sensor startup retry loop.
# Short initial interval catches fast local sensors (Zigbee), longer
# intervals give cloud / weather integrations time.  Total ≈ 60 s.
DEFAULT_OPTIONAL_SENSOR_DELAYS: tuple[int, ...] = (3, 5, 10, 15, 25)


async def await_optional_sensors(
    self: BetterThermostat,
    delays: tuple[int, ...] | list[int] = DEFAULT_OPTIONAL_SENSOR_DELAYS,
    _sleep: Callable[[float], Awaitable[None]] | None = None,
) -> list[str]:
    """Wait for optional sensors to become available with increasing delays.

    After a reboot, optional sensors (outdoor, weather, window, door,
    humidity) frequently need a few seconds to initialise.  This helper
    retries with increasing intervals so that
    ``check_and_update_degraded_mode`` is not called while sensors are
    still starting up.

    Parameters
    ----------
    self :
        BetterThermostat instance (must expose ``.hass`` and
        ``.device_name``).
    delays :
        Sequence of sleep durations in seconds between retries.
        Defaults to ``DEFAULT_OPTIONAL_SENSOR_DELAYS`` (3/5/10/15/25 s).
    _sleep :
        Injectable sleep coroutine for testing.  Defaults to
        ``wait_for_ha_timer`` on the thermostat's Home Assistant.

    Returns
    -------
    list[str]
        Entity IDs of optional sensors that are still unavailable after
        all retries have been exhausted (empty if all came online).
    """
    if _sleep is None:
        _sleep = partial(wait_for_ha_timer, self.hass)

    # The window and door listeners are registered after this wait. The room
    # is controlled without the flow sensor just as well, so it holds them up
    # for nothing.
    awaited = [
        eid for eid in get_optional_sensors(self) if eid != self.flow_sensor_entity_id
    ]
    elapsed = 0
    pending: list[str] = []

    for idx, delay in enumerate(delays):
        # The entity may be torn down mid-wait; stop retrying immediately
        # instead of running out the (up to ~60 s) schedule against a
        # being-removed instance.
        if self.is_removed:
            return pending
        pending = [eid for eid in awaited if not is_entity_available(self.hass, eid)]
        if not pending:
            _LOGGER.debug(
                "better_thermostat %s: all optional sensors available (after %d s)",
                self.device_name,
                elapsed,
            )
            return []
        _LOGGER.debug(
            "better_thermostat %s: waiting for optional sensors "
            "(attempt %d/%d, next check in %d s, pending: %s)",
            self.device_name,
            idx + 1,
            len(delays),
            delay,
            ", ".join(pending),
        )
        await _sleep(delay)
        elapsed += delay
        if self.is_removed:
            return pending

    # Final check after the last sleep
    pending = [eid for eid in awaited if not is_entity_available(self.hass, eid)]
    if not pending:
        _LOGGER.debug(
            "better_thermostat %s: all optional sensors available (after %d s)",
            self.device_name,
            elapsed,
        )
    return pending


# Default delays for the critical-entity startup retry loop.  Critical entities
# are TRVs, which on cloud-backed integrations (e.g. Tado) can take noticeably
# longer to initialise than local Zigbee valves, so the schedule is slightly
# longer than the optional-sensor one.  Total ≈ 90 s.
DEFAULT_CRITICAL_ENTITY_DELAYS: tuple[int, ...] = (3, 5, 10, 15, 25, 30)


async def await_critical_entities(
    self: BetterThermostat,
    delays: tuple[int, ...] | list[int] = DEFAULT_CRITICAL_ENTITY_DELAYS,
    _sleep: Callable[[float], Awaitable[None]] | None = None,
) -> list[str]:
    """Wait for critical entities (TRVs) to become available with retry delays.

    After a reboot, the underlying TRVs frequently need a few seconds to
    initialise.  Cloud-backed integrations (e.g. Tado) load even later than
    Home Assistant itself, so a single availability check at startup raises a
    false-positive ``missing_entity`` repair issue before the valve is ready.
    This helper retries with increasing intervals so that
    ``check_critical_entities`` is not called while TRVs are still starting up.

    Parameters
    ----------
    self :
        BetterThermostat instance (must expose ``.hass`` and
        ``.device_name``).
    delays :
        Sequence of sleep durations in seconds between retries.
        Defaults to ``DEFAULT_CRITICAL_ENTITY_DELAYS`` (3/5/10/15/25/30 s).
    _sleep :
        Injectable sleep coroutine for testing.  Defaults to
        ``wait_for_ha_timer`` on the thermostat's Home Assistant.

    Returns
    -------
    list[str]
        Entity IDs of critical entities that are still unavailable after all
        retries have been exhausted (empty if all came online).
    """
    if _sleep is None:
        _sleep = partial(wait_for_ha_timer, self.hass)

    elapsed = 0
    pending: list[str] = []

    for idx, delay in enumerate(delays):
        # The entity may be torn down mid-wait; stop retrying immediately
        # instead of running out the (up to ~90 s) schedule against a
        # being-removed instance.
        if self.is_removed:
            return pending
        pending = [
            eid
            for eid in get_critical_entities(self)
            if not is_trv_available(self, eid)
        ]
        if not pending:
            _LOGGER.debug(
                "better_thermostat %s: all critical entities available (after %d s)",
                self.device_name,
                elapsed,
            )
            return []
        _LOGGER.debug(
            "better_thermostat %s: waiting for critical entities "
            "(attempt %d/%d, next check in %d s, pending: %s)",
            self.device_name,
            idx + 1,
            len(delays),
            delay,
            ", ".join(pending),
        )
        await _sleep(delay)
        elapsed += delay
        if self.is_removed:
            return pending

    # Final check after the last sleep
    pending = [
        eid for eid in get_critical_entities(self) if not is_trv_available(self, eid)
    ]
    if not pending:
        _LOGGER.debug(
            "better_thermostat %s: all critical entities available (after %d s)",
            self.device_name,
            elapsed,
        )
    return pending


async def check_and_update_degraded_mode(
    self: BetterThermostat, room_sensor_state: State | None = None
) -> bool:
    """Check optional sensors and update degraded mode status.

    Advances the control-mode region (whose ``degraded`` the entity
    exposes as the ``degraded_mode`` property) and updates
    self.unavailable_sensors with the unavailable optional sensors.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    room_sensor_state : State | None
        The room sensor state a reading handler is about to apply. The
        handler can wait for its turn until the sensor has reported again,
        and the ladder observes the reading the room gets rather than the
        one after it. Without it, the sensor's current state is observed.

    Returns
    -------
    bool
        True if operating in degraded mode (some optional sensors unavailable)
    """
    optional = get_optional_sensors(self)
    unavailable = []
    # Still the previous pass's list at this point, so it says which sensors
    # are coming back from an outage on this one.
    previously_unavailable = set(self.unavailable_sensors)

    for entity in optional:
        if not is_entity_available(self.hass, entity):
            unavailable.append(entity)
            _LOGGER.debug(
                "better_thermostat %s: Optional sensor %s is unavailable (degraded mode)",
                self.device_name,
                entity,
            )
        else:
            refresh_battery_reading(
                self, entity, recovered=entity in previously_unavailable
            )

    # Check room temperature sensor - special case with TRV fallback
    sensor_entity_id = self.sensor_entity_id
    if room_sensor_state is None:
        room_sensor_state = self.hass.states.get(sensor_entity_id)
    sensor_available = (
        room_sensor_state is not None
        and room_sensor_state.state not in UNAVAILABLE_OR_UNKNOWN_STATES
    )
    if not sensor_available:
        unavailable.append(sensor_entity_id)
        if sensor_entity_id not in previously_unavailable:
            # The fallback lasts as long as the outage does, while this check
            # runs on every trigger, so the warning follows the transition
            # into the outage rather than repeating for its whole length.
            _LOGGER.warning(
                "better_thermostat %s: Room temperature sensor %s unavailable, "
                "falling back to TRV internal temperature",
                self.device_name,
                sensor_entity_id,
            )
    else:
        if sensor_entity_id in previously_unavailable:
            _LOGGER.info(
                "better_thermostat %s: Room temperature sensor %s is available again",
                self.device_name,
                sensor_entity_id,
            )
        refresh_battery_reading(
            self, sensor_entity_id, recovered=sensor_entity_id in previously_unavailable
        )

    # The ladder asks more of the room sensor than availability: a sensor
    # that stays available while reporting implausible values leaves the
    # room without a temperature to control on, the same as a lost one.
    room_sensor_ok = sensor_available and (
        room_sensor_reading(self, room_sensor_state) is not None
    )

    # The control-mode region is the typed record; the entity's
    # degraded_mode property derives from it.
    old_degraded = self.kernel_state.control_mode.degraded
    old_rung = self.kernel_state.control_mode.mode
    self.kernel_state = replace(
        self.kernel_state,
        control_mode=control_mode_step(
            self.kernel_state.control_mode, unavailable, self.clock.monotonic()
        ),
    )
    # A stored reading only counts while its TRV is actually reachable;
    # otherwise a pre-outage value would keep HOLD unreachable forever.
    trv_temperature_ok = any(
        reachable_trv_temperature(self, entity_id) is not None
        for entity_id in self.real_trvs
    )
    self.kernel_state = replace(
        self.kernel_state,
        control_mode=control_mode_step_ladder(
            self.kernel_state.control_mode,
            room_sensor_ok=room_sensor_ok,
            trv_temperature_ok=trv_temperature_ok,
            now=self.clock.monotonic(),
            params=LadderParams(),
        ),
    )
    self.unavailable_sensors = unavailable
    # A committed rung changes the room temperature the control law reads,
    # so the devices are driven from the new source now rather than on the
    # next unrelated trigger. Valve maintenance requests its own cycle when
    # it ends.
    if self.kernel_state.control_mode.mode != old_rung and not self.in_maintenance:
        request_control_cycle(self)
    degraded = self.kernel_state.control_mode.degraded

    in_grace = self.kernel_state.lifecycle.in_grace(self.clock.now())
    has_warned = self._degraded_warning_emitted

    if degraded and not has_warned and not in_grace:
        _LOGGER.warning(
            "better_thermostat %s: Entering degraded mode. Unavailable sensors: %s",
            self.device_name,
            ", ".join(unavailable),
        )
        ir.async_create_issue(
            hass=self.hass,
            domain=DOMAIN,
            config_entry_id=self._config_entry_id,
            issue_id=entry_issue_id(self._config_entry_id, "degraded_mode"),
            is_fixable=False,
            is_persistent=False,
            learn_more_url="https://better-thermostat.org/faq/degraded-mode",
            severity=ir.IssueSeverity.WARNING,
            translation_key="degraded_mode",
            translation_placeholders={
                "name": self.device_name,
                "sensors": ", ".join(unavailable),
            },
        )
        self._degraded_warning_emitted = True

        await async_fire_logbook_entry(
            self,
            "degraded_mode_entered",
            "entered degraded mode because some sensors are unavailable",
        )
    elif degraded and in_grace and not old_degraded:
        _LOGGER.debug(
            "better_thermostat %s: degraded mode during startup grace period "
            "(unavailable: %s); waiting for sensors before warning",
            self.device_name,
            ", ".join(unavailable),
        )
    elif not degraded and has_warned:
        _LOGGER.info(
            "better_thermostat %s: Exiting degraded mode. All sensors available.",
            self.device_name,
        )
        ir.async_delete_issue(
            self.hass, DOMAIN, entry_issue_id(self._config_entry_id, "degraded_mode")
        )
        self._degraded_warning_emitted = False

        await async_fire_logbook_entry(
            self,
            "degraded_mode_resolved",
            "exited degraded mode because all sensors are available",
        )

    self.async_write_ha_state()
    return degraded
