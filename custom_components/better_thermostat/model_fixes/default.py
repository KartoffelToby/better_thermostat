"""Default model quirks passthrough for unknown devices.

These helpers implement safe no-op defaults for devices that do not
require specific quirks.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.components.lock import LockState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er

from custom_components.better_thermostat.model_fixes.types import (
    DEFAULT_VALVE_MAINTENANCE_INTERVAL_HOURS,
    IgnoredOffsetQuirk,
    InitialTweakQuirk,
    MaintenanceIntervalQuirk,
    ModelFixHost,
    ModelQuirks,
    OffsetResetNotSentError,
    RegistryHost,
    UnknownStateQuirk,
)

from ..adapters.base import offset_scale, offset_to_published
from ..utils.advanced_flags import as_bool
from ..utils.const import CONF_CHILD_LOCK, CalibrationMode, CalibrationOutput
from ..utils.helpers import (
    calibration_output_writes_offset,
    configured_calibration_mode,
    defers_to_bound_sensor,
    device_released,
    find_child_lock_entity,
    find_device_entity,
    is_sibling_entry,
    remote_sensing_entity,
    state_is_live,
)

if TYPE_CHECKING:
    from datetime import datetime

    from homeassistant.core import State

_LOGGER = logging.getLogger(__name__)

VALVE_MAINTENANCE_INTERVAL_HOURS = DEFAULT_VALVE_MAINTENANCE_INTERVAL_HOURS


def trv_state_unknown_as_available(self: ModelFixHost, entity_id: str) -> bool:
    """Answer whether the TRV is operating while its state reads ``unknown``.

    Parameters
    ----------
    self : ModelFixHost
        Host providing Home Assistant access and the per-TRV records.
        Unused by the default policy.
    entity_id : str
        Entity ID of the TRV being judged. Unused by the default policy.

    Returns
    -------
    bool
        False: an entity that says nothing about its device leaves the
        device unaccounted for.
    """
    return False


def calibration_offset_ignored(self: RegistryHost, entity_id: str) -> bool:
    """Answer whether the TRV ignores the calibration offset written to it.

    Parameters
    ----------
    self : RegistryHost
        Caller providing Home Assistant access. Unused by the default policy.
    entity_id : str
        Entity ID of the TRV. Unused by the default policy.

    Returns
    -------
    bool
        False: a device publishing an offset entity applies the offset.
    """
    return False


def fix_local_calibration(
    self: ModelFixHost, entity_id: str, calibration_offset: float
) -> float:
    """Return the given local calibration offset unchanged."""
    return calibration_offset


def fix_target_temperature_calibration(
    self: ModelFixHost, entity_id: str, temperature: float
) -> float:
    """Return the given target temperature unchanged."""
    return temperature


async def override_set_hvac_mode(
    self: ModelFixHost, entity_id: str, hvac_mode: str
) -> bool:
    """Do not override HVAC mode by default."""
    return False


async def override_set_temperature(
    self: ModelFixHost, entity_id: str, temperature: float
) -> bool:
    """Do not override set temperature by default."""
    return False


def _adopted_offset_number(
    entity_registry: er.EntityRegistry, adopted: str | None, device_id: str
) -> str | None:
    """Return the offset entity the adapter adopted, if a reset can write it.

    The adapter's discovery matches the offset entity by its translation key
    as well as by its ids, so it finds an offset that carries no
    calibration keyword in any id, as Home Assistant's Matter integration
    publishes it. The reset writes through ``number.set_value``, so only an
    enabled number entity of the TRV's own device qualifies.

    Parameters
    ----------
    entity_registry : er.EntityRegistry
        The registry to look the adopted entity up in.
    adopted : str | None
        Entity id of the offset entity the adapter adopted; None when it
        adopted none.
    device_id : str
        The TRV's device.

    Returns
    -------
    str | None
        The adopted entity id, or None when it is no enabled number entity
        of the device.
    """
    if adopted is None:
        return None
    entry = entity_registry.async_get(adopted)
    if entry is None or entry.domain != "number":
        return None
    return adopted if is_sibling_entry(entry, device_id) else None


async def _reset_offset(
    self: ModelFixHost, cal_entity: str, cal_state: State | None
) -> bool:
    """Write 0 to the TRV's offset entity; a device failure is logged.

    Parameters
    ----------
    self : ModelFixHost
        The thermostat.
    cal_entity : str
        The offset entity.
    cal_state : State | None
        Its current state, which carries the scale the value is published in.

    Returns
    -------
    bool
        Whether the device took the write.
    """
    try:
        _LOGGER.debug(
            "better_thermostat %s: Resetting local calibration for %s to 0",
            self.device_name,
            cal_entity,
        )
        zero = offset_to_published(offset_scale(cal_state), 0.0)
        await self.hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": cal_entity, "value": zero},
            blocking=True,
            context=self.context,
        )
    except Exception as e:  # noqa: BLE001 - a device failure arrives as any exception type
        _LOGGER.warning(
            "better_thermostat %s: Failed to reset calibration for %s: %s",
            self.device_name,
            cal_entity,
            e,
        )
        return False
    return True


def _remote_sensing_read(
    self: ModelFixHost, entity_id: str
) -> tuple[str, datetime | None] | None:
    """Return a TRV's remote-sensing sensor and when its state last updated.

    Parameters
    ----------
    self : ModelFixHost
        The thermostat.
    entity_id : str
        The TRV.

    Returns
    -------
    tuple[str, datetime | None] | None
        The sensor and the last update of its state, None for a sensor
        without a state. None for a TRV without such a sensor.
    """
    sensor = remote_sensing_entity(self.hass, entity_id)
    if sensor is None:
        return None
    state = self.hass.states.get(sensor)
    return sensor, None if state is None else state.last_updated


async def initial_tweak(self: ModelFixHost, entity_id: str) -> None:
    """Run initial tweaks for the device.

    Each tweak is a write of its own. The device can be released while an
    earlier one is under way, and the tweaks after it are not sent then.

    Raises
    ------
    OffsetResetNotSentError
        When the offset reset is not taken and the offset counts, raised
        after the other tweaks have run. The reset is not taken while the
        offset entity is unavailable or carries no state, or when the
        device refuses the write. The offset counts on a TRV that is
        calibrated through it or ignores it, as long as the device is
        still controlled and regulates on its own sensor.
    """
    entity_registry = er.async_get(self.hass)
    reg_entity = entity_registry.async_get(entity_id)

    if reg_entity is not None and reg_entity.device_id is not None:
        device_id = reg_entity.device_id

        def find_entity(domains: list[str], keywords: list[str]) -> str | None:
            return find_device_entity(
                entity_registry, device_id, domains, keywords, owner=reg_entity
            )

        # 1. Local calibration -> 0, unless the TRV regulates on a remote
        # sensor bound to it: that offset is the user's, for the TRV's own
        # sensor it falls back to. The entity the offset writes go to is the
        # one reset where Better Thermostat writes offsets, and on a TRV whose
        # quirk says it ignores its offset. On any other TRV the adopted
        # offset is the user's correction of the TRV's own sensor. Without an
        # entity to reset from there, a number of the TRV's device whose ids
        # name a calibration is.
        trv = self.real_trvs[entity_id]
        offset_is_written = (
            calibration_output_writes_offset(trv.calibration)
            and configured_calibration_mode(trv.advanced)
            is not CalibrationMode.NO_CALIBRATION
        )
        adopted_offset = (
            _adopted_offset_number(
                entity_registry, trv.local_temperature_calibration_entity, device_id
            )
            if offset_is_written or trv.calibration_offset_ignored
            else None
        )
        cal_entity = adopted_offset or find_entity(
            ["number"],
            ["local_temperature_calibration", "local_calibration", "calibration"],
        )
        cal_state = self.hass.states.get(cal_entity) if cal_entity else None
        # Home Assistant drops a call to an unavailable entity, and to one
        # that carries no state because it has not loaded, so such a reset
        # is not sent, and a device can refuse one that is. Where the
        # offset counts, the tweaks after it still run and the reset is sent
        # again, and raised if it fails again, once they have: on a TRV
        # calibrated through its offset, and on one whose quirk says it
        # ignores the offset, whose valve still takes a stale one. Any other
        # TRV is driven without regard to its offset.
        offset_counts = (
            calibration_output_writes_offset(trv.calibration)
            or trv.calibration_offset_ignored
        )
        # Hybrid can still calibrate by the target temperature when the
        # adopted offset entity is not live, so an unsent reset must not
        # hold the TRV out of control. Offset calibration and a TRV that
        # ignores its offset still wait for the entity.
        if (
            trv.calibration is CalibrationOutput.HYBRID
            and not trv.calibration_offset_ignored
            and cal_entity
            and not state_is_live(cal_state)
        ):
            _LOGGER.info(
                "better_thermostat %s: calibration offset %s of %s is not "
                "live; hybrid calibration uses the target temperature for "
                "this TRV",
                self.device_name,
                cal_entity,
                entity_id,
            )
            offset_counts = False
        unsent_offset_reset: str | None = None
        if cal_entity and defers_to_bound_sensor(self.hass, entity_id):
            _LOGGER.info(
                "better_thermostat %s: %s regulates on a remote sensor, its "
                "calibration offset %s is left as set",
                self.device_name,
                entity_id,
                cal_entity,
            )
        elif cal_entity and offset_counts and cal_state is None:
            unsent_offset_reset = cal_entity
        elif (
            cal_entity
            and cal_state is not None
            and cal_state.state == STATE_UNAVAILABLE
        ):
            if offset_counts:
                unsent_offset_reset = cal_entity
            else:
                _LOGGER.debug(
                    "better_thermostat %s: calibration offset %s of %s is "
                    "unavailable and not used to calibrate it; its reset is "
                    "skipped",
                    self.device_name,
                    cal_entity,
                    entity_id,
                )
        elif (
            cal_entity
            and not await _reset_offset(self, cal_entity, cal_state)
            and offset_counts
        ):
            unsent_offset_reset = cal_entity

        # 2. Child lock sync setting
        if device_released(self, entity_id):
            return
        stored_child_lock = self.real_trvs[entity_id].advanced.get(CONF_CHILD_LOCK)
        if stored_child_lock is not None:
            child_lock_setting = as_bool(stored_child_lock)
            cl_entity = find_child_lock_entity(entity_registry, device_id)
            if cl_entity:
                target_state = STATE_ON if child_lock_setting else STATE_OFF
                domain = cl_entity.split(".")[0]

                try:
                    if domain == "switch":
                        cur = self.hass.states.get(cl_entity)
                        if cur and cur.state != target_state:
                            _LOGGER.debug(
                                "better_thermostat %s: Setting child lock (switch) for %s to %s",
                                self.device_name,
                                cl_entity,
                                target_state,
                            )
                            service = "turn_on" if child_lock_setting else "turn_off"
                            await self.hass.services.async_call(
                                "switch",
                                service,
                                {"entity_id": cl_entity},
                                blocking=True,
                                context=self.context,
                            )
                    elif domain == "lock":
                        target_lock = (
                            LockState.LOCKED
                            if child_lock_setting
                            else LockState.UNLOCKED
                        )
                        cur = self.hass.states.get(cl_entity)
                        if cur and cur.state != target_lock.value:
                            _LOGGER.debug(
                                "better_thermostat %s: Setting child lock (lock) for %s to %s",
                                self.device_name,
                                cl_entity,
                                target_lock,
                            )
                            service = "lock" if child_lock_setting else "unlock"
                            await self.hass.services.async_call(
                                "lock",
                                service,
                                {"entity_id": cl_entity},
                                blocking=True,
                                context=self.context,
                            )
                except Exception as e:  # noqa: BLE001 - a device failure arrives as any exception type
                    _LOGGER.warning(
                        "better_thermostat %s: Failed to set child lock for %s: %s",
                        self.device_name,
                        cl_entity,
                        e,
                    )

        # 3. Away / Window detection -> Off
        if device_released(self, entity_id):
            return
        # The TRV's own window detection gives way to a window or door sensor
        # Better Thermostat watches. Without one it is the only detection the
        # room has, and it stays as the user set it.
        win_entity = (
            find_entity(
                ["switch"],
                ["window_detection", "window_open", "window open", "open_window"],
            )
            if self.window_sensor_entity_id is not None
            or self.door_sensor_entity_id is not None
            else None
        )
        if win_entity:
            try:
                cur = self.hass.states.get(win_entity)
                if cur and cur.state != STATE_OFF:
                    _LOGGER.debug(
                        "better_thermostat %s: Disabling window detection for %s",
                        self.device_name,
                        win_entity,
                    )
                    await self.hass.services.async_call(
                        "switch",
                        "turn_off",
                        {"entity_id": win_entity},
                        blocking=True,
                        context=self.context,
                    )
            except Exception as e:  # noqa: BLE001 - a device failure arrives as any exception type
                _LOGGER.warning(
                    "better_thermostat %s: Failed to disable window detection for %s: %s",
                    self.device_name,
                    win_entity,
                    e,
                )

        # Away mode -> Off
        if device_released(self, entity_id):
            return
        # Disable the away mode on the device if available
        away_entity = find_entity(
            ["switch"], ["away_mode", "away mode", "holiday_mode", "holiday"]
        )
        if away_entity:
            try:
                cur = self.hass.states.get(away_entity)
                if cur and cur.state != STATE_OFF:
                    _LOGGER.debug(
                        "better_thermostat %s: Disabling away mode for %s",
                        self.device_name,
                        away_entity,
                    )
                    await self.hass.services.async_call(
                        "switch",
                        "turn_off",
                        {"entity_id": away_entity},
                        blocking=True,
                        context=self.context,
                    )
            except Exception as e:  # noqa: BLE001 - a device failure arrives as any exception type
                _LOGGER.warning(
                    "better_thermostat %s: Failed to disable away mode for %s: %s",
                    self.device_name,
                    away_entity,
                    e,
                )

        if unsent_offset_reset is not None:
            # A device released in the meantime is the user's, and a remote
            # sensor bound in the meantime owns the offset, so either leaves
            # it, whether its entity is back or not. Otherwise the offset
            # entity may have come back, or the device may take the write by
            # now; the reset is sent again, and raised while the entity is
            # still unavailable or the device refuses the write.
            if device_released(self, entity_id):
                return
            if defers_to_bound_sensor(self.hass, entity_id):
                return
            # The sensor as the check above read it. It can change while
            # the reset is on its way, which the caller then counts as a
            # change since this attempt.
            remote_sensing_read = _remote_sensing_read(self, entity_id)
            cal_state = self.hass.states.get(unsent_offset_reset)
            if cal_state is None or cal_state.state == STATE_UNAVAILABLE:
                raise OffsetResetNotSentError(
                    unsent_offset_reset,
                    None if cal_state is None else cal_state.last_updated,
                    remote_sensing_read,
                )
            if not await _reset_offset(self, unsent_offset_reset, cal_state):
                trv = self.real_trvs[entity_id]
                if (
                    trv.calibration is CalibrationOutput.HYBRID
                    and not trv.calibration_offset_ignored
                ):
                    _LOGGER.info(
                        "better_thermostat %s: calibration offset %s of %s "
                        "refused the startup reset; hybrid calibration uses "
                        "the target temperature for this TRV",
                        self.device_name,
                        unsent_offset_reset,
                        entity_id,
                    )
                    return
                raise OffsetResetNotSentError(
                    unsent_offset_reset, cal_state.last_updated, remote_sensing_read
                )


class _Surface:
    """Quirk surface of the module, bound below to each Protocol it implements."""

    fix_local_calibration = staticmethod(fix_local_calibration)
    fix_target_temperature_calibration = staticmethod(
        fix_target_temperature_calibration
    )
    override_set_hvac_mode = staticmethod(override_set_hvac_mode)
    override_set_temperature = staticmethod(override_set_temperature)
    VALVE_MAINTENANCE_INTERVAL_HOURS = VALVE_MAINTENANCE_INTERVAL_HOURS
    initial_tweak = staticmethod(initial_tweak)
    trv_state_unknown_as_available = staticmethod(trv_state_unknown_as_available)
    calibration_offset_ignored = staticmethod(calibration_offset_ignored)


_MODEL_QUIRKS: ModelQuirks = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
_MAINTENANCE_INTERVAL_QUIRK: MaintenanceIntervalQuirk = _Surface()
_UNKNOWN_STATE_QUIRK: UnknownStateQuirk = _Surface()
_IGNORED_OFFSET_QUIRK: IgnoredOffsetQuirk = _Surface()
