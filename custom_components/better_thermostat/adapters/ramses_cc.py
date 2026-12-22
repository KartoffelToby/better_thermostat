"""RAMSES RF adapter for Honeywell Evohome heating zones."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import math
from typing import NamedTuple

from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from ..utils.const import DOMAIN
from ..utils.helpers import state_is_live
from ..utils.retry import WriteWithheldError
from .base import AdapterCapabilities, DeviceChannels
from .generic import (
    get_calibration_offset,
    get_calibration_offset_step,
    get_max_calibration_offset,
    get_min_calibration_offset,
    init,
)
from .types import AdapterHost, AdapterProbeHost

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

CAPABILITIES = AdapterCapabilities(offset_write=False, valve_write=False)


class ZoneBounds(NamedTuple):
    """The OFF threshold and valid heating range for a RAMSES heating zone."""

    off_heat: float
    min_heat: float
    max_heat: float


def is_heating_zone(state: State) -> bool:
    """Whether a RAMSES RF climate state belongs to a heating zone.

    Only a zone publishes its index; the controller and ventilation entities
    carry none. RAMSES RF up to 0.59.3 names the attribute ``zone_idx``, current
    releases name it ``zone_index``.
    """
    return any(
        state.attributes.get(key) is not None for key in ("zone_index", "zone_idx")
    )


def zone_mode_off_setpoint(state: State) -> float | None:
    """Return the setpoint a zone's mode holds at its OFF threshold, or None.

    RAMSES RF reports a zone off while the setpoint of its mode is at or below
    ``config.min_temp``. The target temperature can already show a newer
    setpoint while the mode still holds the old one, so only the mode tells
    whether a write has taken the zone out of OFF.
    """
    mode = state.attributes.get("mode")
    config = state.attributes.get("config")
    if not isinstance(mode, Mapping) or not isinstance(config, Mapping):
        return None
    setpoint = mode.get("setpoint")
    min_temp = config.get("min_temp")
    if (
        isinstance(setpoint, bool)
        or not isinstance(setpoint, (int, float))
        or isinstance(min_temp, bool)
        or not isinstance(min_temp, (int, float))
    ):
        return None
    return float(setpoint) if setpoint <= min_temp else None


def resolve_zone_bounds(hass: HomeAssistant, entity_id: str) -> ZoneBounds:
    """Resolve heating bounds."""
    state = hass.states.get(entity_id)
    if state is None:
        raise WriteWithheldError(f"{entity_id}: RAMSES RF zone state is not ready")

    # Zone entities may become available before their configuration (000A) is received.
    # Config is required to determine the HVAC OFF threshold.
    config = state.attributes.get("config")
    if not isinstance(config, Mapping) or any(
        config.get(key) is None for key in ("min_temp", "max_temp")
    ):
        raise WriteWithheldError(f"{entity_id}: RAMSES RF zone config is not ready")

    # Prefer controller-reported setpoint bounds, falling back to config.
    bounds = state.attributes.get("setpoint_bounds")
    if bounds is not None and not isinstance(bounds, Mapping):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ramses_invalid_zone_bounds",
            translation_placeholders={"entity": entity_id},
        )

    bounds = bounds or {}

    try:
        off_heat = float(config["min_temp"])
        min_heat = float(bounds.get("min_temp", off_heat))
        max_heat = float(bounds.get("max_temp", config["max_temp"]))
        step = float(state.attributes.get("target_temp_step", 0.5))
    except (TypeError, ValueError, OverflowError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ramses_invalid_zone_bounds",
            translation_placeholders={"entity": entity_id},
        ) from err

    if (
        not all(math.isfinite(v) for v in (off_heat, min_heat, max_heat, step))
        or off_heat >= max_heat
        or min_heat >= max_heat
        or step <= 0
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ramses_invalid_zone_bounds",
            translation_placeholders={"entity": entity_id},
        )

    # setpoint <= config.min_temp makes RAMSES report HVAC OFF.
    # Never use that threshold (or anything below it) for heating.
    min_effective_heat = max(min_heat, off_heat + step)
    if min_effective_heat <= off_heat or min_effective_heat > max_heat:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ramses_invalid_zone_bounds",
            translation_placeholders={"entity": entity_id},
        )

    return ZoneBounds(off_heat, min_effective_heat, max_heat)


def validate_zone(hass: HomeAssistant, entity_id: str) -> ZoneBounds:
    """Check zone identity, limits, and write-service readiness."""
    entry = er.async_get(hass).async_get(entity_id)
    state = hass.states.get(entity_id)
    if (
        entry is None
        or entry.platform != "ramses_cc"
        or state is None
        or state.domain != "climate"
        or not is_heating_zone(state)
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ramses_invalid_zone",
            translation_placeholders={"entity": entity_id},
        )

    bounds = resolve_zone_bounds(hass, entity_id)
    if not hass.services.has_service("ramses_cc", "set_zone_mode"):
        raise WriteWithheldError(f"{entity_id}: RAMSES RF set_zone_mode is not ready")
    return bounds


async def get_info(self: AdapterProbeHost, entity_id: str) -> DeviceChannels:
    """Get info from TRV."""
    return DeviceChannels(offset_write=False, valve_write=False)


async def set_zone_override(
    self: AdapterHost, entity_id: str, hvac_mode: str, temperature: float | None
) -> None:
    """Set zone temperature and handle HVAC states.

    The default behavior of RAMSES is to set the target temperature to 25
    degrees Celsius when the 'heat' HVAC mode is selected. That leads to the
    conflict between Better Thermostat and RAMSES. While the first one is
    trying to set the desired temperature, RAMSES keeps switching it to
    the default

    The workaround is to use the 'set_zone_mode' action provided by RAMSES,
    which allows setting permament overrides for the zone.
    """

    state = self.hass.states.get(entity_id)
    if not state_is_live(state):
        raise WriteWithheldError(f"{entity_id} is unavailable")

    bounds = validate_zone(self.hass, entity_id)

    if hvac_mode == "off":
        # Only explicit OFF requests are allowed at config.min_temp.
        temperature = bounds.off_heat
    elif hvac_mode == "heat":
        if temperature is None or not math.isfinite(temperature):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ramses_invalid_setpoint",
                translation_placeholders={
                    "entity": entity_id,
                    "temperature": str(temperature),
                },
            )

        if temperature < bounds.min_heat or temperature > bounds.max_heat:
            raise WriteWithheldError(
                f"{entity_id}: RAMSES RF heating bounds changed before write"
            )
    else:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ramses_unsupported_hvac_mode",
            translation_placeholders={"entity": entity_id, "mode": hvac_mode},
        )
    _LOGGER.debug(
        "RAMSES %s: HVAC mode '%s' with permanent override %.1f°C",
        entity_id,
        hvac_mode,
        temperature,
    )

    await self.hass.services.async_call(
        "ramses_cc",
        "set_zone_mode",
        {"entity_id": entity_id, "mode": "permanent_override", "setpoint": temperature},
        blocking=True,
        context=self.context,
    )


async def set_hvac_mode(self: AdapterHost, entity_id: str, hvac_mode: str) -> None:
    """Control heating without RAMSES RF's default 25°C."""

    # Temperature is applied by set_temperature().
    if hvac_mode == "heat":
        self.real_trvs[entity_id].write_log.nothing_sent("hvac_mode")
        return

    await set_zone_override(self, entity_id, hvac_mode, None)


async def set_temperature(
    self: AdapterHost, entity_id: str, temperature: float
) -> None:
    """Apply calculated setpoint as permanent override."""

    await set_zone_override(self, entity_id, "heat", temperature)


async def set_valve(self: AdapterHost, entity_id: str, valve: float) -> None:
    """Evohome zones expose no writable valve state."""


async def set_calibration_offset(
    self: AdapterHost, entity_id: str, calibration_offset: float
) -> bool:
    """Evohome zones expose no writable calibration offset."""
    return False
