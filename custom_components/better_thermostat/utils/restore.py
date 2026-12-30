"""Pure parsing/clamping helpers for restoring state on startup.

These functions take primitive inputs (raw attribute values, TRV ``State``
objects, bounds) and return parsed/clamped values.  They are free of any
``BetterThermostat`` entity dependency so they can be unit-tested in isolation;
``climate.py`` keeps the thin orchestration that reads ``async_get_last_state``
and assigns the results to entity attributes.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
import logging
import math
from statistics import mean

from homeassistant.components.climate.const import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
)
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.core import State

from ..core.fsm.boost import RunningBoost, cap_start
from ..core.snapshot import Preset
from .const import (
    ATTR_STATE_BOOST_PRESET_BEFORE,
    ATTR_STATE_BOOST_STARTED_AT,
    ATTR_STATE_BOOST_WAS_BELOW_TARGET,
    ATTR_STATE_TARGET_OFFSET,
    MAX_HEAT_LOSS,
    MAX_HEATING_POWER,
    MIN_HEAT_LOSS,
    MIN_HEATING_POWER,
)
from .helpers import convert_to_float_celsius, state_temperature_unit
from .stored_values import stored_float
from .thermal_learning import clamp

_LOGGER = logging.getLogger(__name__)


def mean_trv_target(
    states: list[State],
    device_name: str,
    context: str = "restore(target)",
    *,
    system_unit: str,
    target_offset: float = 0.0,
    unshifted: Collection[str] = (),
) -> float | None:
    """Mean of the valid TRV target temperatures, each converted to Celsius.

    A TRV that advertises a temperature range publishes its heating setpoint
    as ``target_temp_low`` and no ``temperature``; that value is its target.
    ``target_offset`` is the offset the setpoints were written with, taken
    off each one so the mean comes back as the target the user selected. A TRV
    in ``unshifted`` was sent no setpoint, so its setpoint carries no offset.

    Returns ``None`` when no TRV exposes a usable target temperature.
    """
    temps: list[float] = []
    for state in states:
        raw = saved_heating_target(state.attributes)
        if raw is None:
            continue
        unit = state_temperature_unit(state.attributes, system_unit)
        celsius = convert_to_float_celsius(
            str(raw), device_name, context, unit_of_measurement=unit
        )
        if celsius is not None:
            temps.append(
                celsius if state.entity_id in unshifted else celsius - target_offset
            )
    return mean(temps) if temps else None


def offset_in_trv_setpoints(
    saved_attributes: Mapping[str, object] | None, current: float
) -> float:
    """Return the target offset the TRV setpoints of a restart carry.

    The offset the thermostat last published is the one its TRVs were written
    with; without a saved state the offset restored so far stands in.
    """
    saved = (
        None
        if saved_attributes is None
        else saved_attributes.get(ATTR_STATE_TARGET_OFFSET)
    )
    if isinstance(saved, bool) or not isinstance(saved, int | float):
        return current
    return float(saved) if math.isfinite(saved) else current


def saved_heating_target(attributes: Mapping[str, object]) -> object:
    """Read the heating target out of the attributes a thermostat published.

    Which key carries it depends on what the entity advertised. Home Assistant
    writes ``temperature`` for an entity that supports a single target, and
    ``target_temp_low`` / ``target_temp_high`` for one that supports a range.
    A thermostat with a cooler configured advertises the range, so its heating
    target is published as ``target_temp_low`` and the state it saves holds no
    ``temperature`` at all.

    Both keys are read by presence rather than by truth, so a target of ``0.0``
    counts as a value.

    Parameters
    ----------
    attributes : Mapping[str, object]
            the attributes of the state the thermostat saved

    Returns
    -------
    object
            the raw saved heating target, or ``None`` when neither key carries
            one
    """
    saved = attributes.get(ATTR_TEMPERATURE)
    if saved is not None:
        return saved
    return attributes.get(ATTR_TARGET_TEMP_LOW)


def saved_cooling_target(attributes: Mapping[str, object]) -> object:
    """Read the cooling target out of the attributes a thermostat published.

    Only an entity advertising a temperature range publishes one, and Home
    Assistant writes it as ``target_temp_high``.

    Parameters
    ----------
    attributes : Mapping[str, object]
            the attributes of the state the thermostat saved

    Returns
    -------
    object
            the raw saved cooling target, or ``None`` when the attributes carry
            no such key
    """
    return attributes.get(ATTR_TARGET_TEMP_HIGH)


def _saved_celsius(
    saved: object, device_name: str, context: str, system_unit: str
) -> float | None:
    """Convert a saved temperature to Celsius, or ``None`` if it is no number.

    A saved value is whatever JSON value the state held; only a string or a
    number can carry a temperature.
    """
    if not isinstance(saved, str | int | float):
        return None
    return convert_to_float_celsius(saved, device_name, context, system_unit)


def restore_cooling_target(
    saved: object, device_name: str, system_unit: str
) -> float | None:
    """Return the saved cooling target in Celsius, or ``None`` if unusable."""
    return _saved_celsius(saved, device_name, "startup()", system_unit)


def restore_reported_minimum(
    saved: object, device_name: str, system_unit: str
) -> float | None:
    """Return the saved minimum that switched the room off in Celsius.

    ``None`` when nothing usable was saved, which is the room being off for
    another reason or on.
    """
    return _saved_celsius(saved, device_name, "startup()", system_unit)


def restore_target_temperature(
    saved: object,
    states: list[State],
    min_temp: float | None,
    max_temp: float | None,
    device_name: str,
    system_unit: str,
    target_offset: float = 0.0,
    unshifted: Collection[str] = (),
) -> float | None:
    """Resolve the restored heating target.

    With a usable numeric *saved* value, clamp it into ``[min_temp, max_temp]``
    (defaults 5.0 / 30.0).  When *saved* is missing or non-numeric, fall back to
    the mean of the TRV targets less the *target_offset* they were written with,
    leaving the TRVs in *unshifted* as they are.  Returns ``None`` only when
    neither source yields a value.
    """
    if saved is None:
        return mean_trv_target(
            states,
            device_name,
            system_unit=system_unit,
            target_offset=target_offset,
            unshifted=unshifted,
        )

    value = _saved_celsius(
        saved, device_name, "restore_target_temperature", system_unit
    )
    if value is None:
        _LOGGER.warning(
            "better_thermostat %s: Saved target temperature %r is not numeric, "
            "falling back to the TRV mean",
            device_name,
            saved,
        )
        return mean_trv_target(
            states,
            device_name,
            system_unit=system_unit,
            target_offset=target_offset,
            unshifted=unshifted,
        )

    low = min_temp if min_temp is not None else 5.0
    high = max_temp if max_temp is not None else 30.0
    if value < low:
        _LOGGER.warning(
            "better_thermostat %s: Saved target temperature %s is lower than "
            "min_temp %s, setting to min_temp",
            device_name,
            value,
            low,
        )
        return low
    if value > high:
        _LOGGER.warning(
            "better_thermostat %s: Saved target temperature %s is higher than "
            "max_temp %s, setting to max_temp",
            device_name,
            value,
            high,
        )
        return high
    return value


def restore_boost(
    attributes: Mapping[str, object], offered_presets: Collection[str], now: datetime
) -> RunningBoost:
    """Return the boost a thermostat that comes back in Boost continues.

    A saved start that is no time with a zone, or lies ahead of ``now``, is
    ignored, and the boost counts from ``now``. A saved preset before the
    boost that is not among ``offered_presets``, or is Boost itself, gives
    way to ``Preset.NONE``.

    Parameters
    ----------
    attributes : Mapping[str, object]
        The attributes of the state the thermostat saved.
    offered_presets : Collection[str]
        The presets the thermostat offers now.
    now : datetime
        The time of the restore.

    Returns
    -------
    RunningBoost
        The boost in progress.
    """
    started_at = _saved_moment(attributes.get(ATTR_STATE_BOOST_STARTED_AT))
    preset = attributes.get(ATTR_STATE_BOOST_PRESET_BEFORE)
    is_usable_preset = (
        isinstance(preset, str) and preset in offered_presets and preset != Preset.BOOST
    )
    saved = RunningBoost(
        started_at=now if started_at is None else started_at,
        preset_before=Preset(preset) if is_usable_preset else Preset.NONE,
        was_below_target=attributes.get(ATTR_STATE_BOOST_WAS_BELOW_TARGET) is True,
    )
    return cap_start(saved, now)


def _saved_moment(saved: object) -> datetime | None:
    """Return a saved ISO time, or ``None`` if it is none or names no zone."""
    if not isinstance(saved, str):
        return None
    try:
        moment = datetime.fromisoformat(saved)
    except ValueError:
        return None
    return None if moment.utcoffset() is None else moment


def clamp_heating_power(raw: object, device_name: str) -> float:
    """Parse and clamp a restored heating-power value to its valid range.

    A missing or non-numeric value falls back to ``0.01`` before clamping.
    """
    try:
        value = 0.01 if raw is None else stored_float(raw)
    except TypeError, ValueError:
        value = 0.01
    if not math.isfinite(value):
        value = 0.01
    bounded = clamp(value, MIN_HEATING_POWER, MAX_HEATING_POWER)
    if bounded != value:
        _LOGGER.info(
            "better_thermostat %s: Restored heating_power %.3f is outside allowed "
            "range [%s, %s]; clamped to %.3f",
            device_name,
            value,
            MIN_HEATING_POWER,
            MAX_HEATING_POWER,
            bounded,
        )
    return bounded


def clamp_heat_loss(raw: object) -> float | None:
    """Parse and clamp a restored heat-loss value, or ``None`` if not numeric."""
    if raw is None:
        return None
    try:
        value = stored_float(raw)
    except TypeError, ValueError:
        return None
    if not math.isfinite(value):
        return None
    return clamp(value, MIN_HEAT_LOSS, MAX_HEAT_LOSS)
