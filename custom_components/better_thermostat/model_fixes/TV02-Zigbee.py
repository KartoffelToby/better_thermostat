"""Quirks for TV02-Zigbee thermostats."""

from __future__ import annotations

import logging

from homeassistant.components.climate.const import HVACMode
from homeassistant.exceptions import HomeAssistantError

from custom_components.better_thermostat.model_fixes.model_quirks import (
    get_model_quirks_name,
)
from custom_components.better_thermostat.model_fixes.types import (
    ModelFixHost,
    ModelQuirks,
)
from custom_components.better_thermostat.utils.helpers import (
    celsius_to_system_temperature,
    device_released,
)

_LOGGER = logging.getLogger(__name__)


def _drives_tv02(self: ModelFixHost, entity_id: str) -> bool:
    """Answer whether the TRV is a TV02-Zigbee or one of its white labels.

    Parameters
    ----------
    self : ModelFixHost
        Host providing the per-TRV records
    entity_id : str
        Entity ID of the TRV

    Returns
    -------
    bool
        True when the TRV's model resolves onto this module.
    """
    return get_model_quirks_name(self.real_trvs[entity_id].model) == "TV02-Zigbee"


def fix_local_calibration(
    self: ModelFixHost, entity_id: str, calibration_offset: float
) -> float:
    """Return local calibration offset unchanged for TRV02 devices."""
    return calibration_offset


def fix_target_temperature_calibration(
    self: ModelFixHost, entity_id: str, temperature: float
) -> float:
    """Return target temperature unchanged for TRV02 devices."""
    return temperature


async def _select_manual_preset(self: ModelFixHost, entity_id: str) -> None:
    """Take the TRV off its internal schedule.

    A device that refuses the preset keeps running its own schedule and
    overwrites whatever Better Thermostat sends it, so the refusal is
    logged. It does not decide the command the caller asked for: that one
    still has to reach the device, and it is written either way.

    Parameters
    ----------
    self : ModelFixHost
        Host providing Home Assistant access and the per-TRV records
    entity_id : str
        Entity ID of the TRV to take off its schedule
    """
    # The preset follows or precedes the command it belongs to, and it is
    # not sent once the device is the user's.
    if device_released(self, entity_id):
        return
    try:
        await self.hass.services.async_call(
            "climate",
            "set_preset_mode",
            {"entity_id": entity_id, "preset_mode": "manual"},
            blocking=True,
            context=self.context,
        )
    except (HomeAssistantError, OSError) as ex:
        _LOGGER.warning(
            "better_thermostat %s: TV02-Zigbee manual preset for %s failed, "
            "the device stays on its own schedule: %s",
            self.device_name,
            entity_id,
            ex,
        )


async def override_set_hvac_mode(
    self: ModelFixHost, entity_id: str, hvac_mode: str
) -> bool:
    """Enable device quirks while setting HVAC mode.

    Parameters
    ----------
    self : ModelFixHost
        Better Thermostat host providing device state and HA access.
    entity_id : str
        Entity id of the TRV.
    hvac_mode : str
        HVAC mode to be set.

    Returns
    -------
    bool
        True once the mode write went out, so the caller does not need the
        generic adapter fallback. False when the device refused it: the
        adapter write then carries the mode instead, with its own retry
        handling.
    """
    try:
        await self.hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {"entity_id": entity_id, "hvac_mode": hvac_mode},
            blocking=True,
            context=self.context,
        )
    except (HomeAssistantError, OSError) as ex:
        _LOGGER.warning(
            "better_thermostat %s: TV02-Zigbee mode write for %s failed: %s",
            self.device_name,
            entity_id,
            ex,
        )
        return False
    if _drives_tv02(self, entity_id) and hvac_mode != HVACMode.OFF:
        _LOGGER.debug(
            "better_thermostat %s: TRV %s device quirk hvac trv02-zigbee active",
            self.device_name,
            entity_id,
        )
        await _select_manual_preset(self, entity_id)
    return True


async def override_set_temperature(
    self: ModelFixHost, entity_id: str, temperature: float
) -> bool:
    """Enable device quirks while setting temperature.

    Switches the TRV to the manual preset before the setpoint write so
    the device does not revert to its internal schedule.

    Parameters
    ----------
    self : ModelFixHost
        Better Thermostat host providing device state and HA access.
    entity_id : str
        Entity id of the TRV.
    temperature : float
        Temperature to be set, in Celsius (converted to the system unit
        before the write).

    Returns
    -------
    bool
        True once the setpoint write went out, so the caller does not need
        the generic adapter fallback, and also when the device was
        released during the preset write, which leaves the setpoint unsent.
        False when the device refused it: the adapter write then carries the
        setpoint instead, with its own step rounding and retry handling.
    """
    if _drives_tv02(self, entity_id):
        _LOGGER.debug(
            "better_thermostat %s: TRV %s device quirk trv02-zigbee active",
            self.device_name,
            entity_id,
        )
        await _select_manual_preset(self, entity_id)
        if device_released(self, entity_id):
            self.real_trvs[entity_id].write_log.nothing_sent("temperature")
            return True

    try:
        await self.hass.services.async_call(
            "climate",
            "set_temperature",
            {
                "entity_id": entity_id,
                "temperature": celsius_to_system_temperature(self.hass, temperature),
            },
            blocking=True,
            context=self.context,
        )
    except (HomeAssistantError, OSError) as ex:
        _LOGGER.warning(
            "better_thermostat %s: TV02-Zigbee setpoint write for %s failed: %s",
            self.device_name,
            entity_id,
            ex,
        )
        return False
    return True


class _Surface:
    """Quirk surface of the module, bound below to each Protocol it implements."""

    fix_local_calibration = staticmethod(fix_local_calibration)
    fix_target_temperature_calibration = staticmethod(
        fix_target_temperature_calibration
    )
    override_set_hvac_mode = staticmethod(override_set_hvac_mode)
    override_set_temperature = staticmethod(override_set_temperature)


_MODEL_QUIRKS: ModelQuirks = _Surface()
