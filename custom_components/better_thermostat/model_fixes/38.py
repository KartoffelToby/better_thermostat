"""Quirks for the Tink Basics radiator thermostat under Matter.

Home Assistant's Matter integration registers a device with its Matter
product id as the model id, and the Tink Basics TRV reports 38. A product id
is unique only among one vendor's devices, and a number this small is
likely to be taken by other vendors' Matter devices too, so the quirk reads
the manufacturer off the device registry and answers only for Tink's
vendor name.

The Tink TRV publishes a local temperature calibration entity, but on
firmware 1.4.0 the temperature it reports never carries the offset, and its
valve takes a negative offset as if it were positive: every negative offset
closes the valve. An offset calibration computes every correction on top of
the last one and so runs the offset to the end of its range, so for a Tink
device the quirk declares the offset ignored. Better Thermostat then neither
offers the offset calibration for it nor writes an offset to it; the target
temperature calibration works as on any device, and the default
initialisation resets an offset left on the device to 0.

Everything else stays as the default quirks have it.
"""

from __future__ import annotations

from typing import Final

from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.better_thermostat.model_fixes.default import (
    fix_local_calibration,
    fix_target_temperature_calibration,
    initial_tweak,
    override_set_hvac_mode,
    override_set_temperature,
)
from custom_components.better_thermostat.model_fixes.types import (
    IgnoredOffsetQuirk,
    InitialTweakQuirk,
    ModelQuirks,
    RegistryHost,
)

__all__ = [
    "calibration_offset_ignored",
    "fix_local_calibration",
    "fix_target_temperature_calibration",
    "initial_tweak",
    "override_set_hvac_mode",
    "override_set_temperature",
]

# Vendor names the Tink TRV reports in its Matter Basic Information cluster,
# which Home Assistant's Matter integration stores as the manufacturer.
_TINK_MANUFACTURERS: Final = frozenset({"Tink GmbH"})


def calibration_offset_ignored(self: RegistryHost, entity_id: str) -> bool:
    """Report whether the TRV is a Tink device, which ignores its offset.

    The manufacturer is read off the device the TRV's entity belongs to. An
    entity without a device, or another vendor's device with product id 38,
    is driven like any other device.

    Parameters
    ----------
    self : RegistryHost
        Caller providing Home Assistant access.
    entity_id : str
        Entity id of the TRV.

    Returns
    -------
    bool
        True when the device registry names Tink as the manufacturer.
    """
    entry = er.async_get(self.hass).async_get(entity_id)
    if entry is None or entry.device_id is None:
        return False
    device = dr.async_get(self.hass).async_get(entry.device_id)
    return (
        isinstance(device, dr.DeviceEntry)
        and device.manufacturer in _TINK_MANUFACTURERS
    )


class _Surface:
    """Quirk surface of the module, bound below to each Protocol it implements."""

    fix_local_calibration = staticmethod(fix_local_calibration)
    fix_target_temperature_calibration = staticmethod(
        fix_target_temperature_calibration
    )
    override_set_hvac_mode = staticmethod(override_set_hvac_mode)
    override_set_temperature = staticmethod(override_set_temperature)
    initial_tweak = staticmethod(initial_tweak)
    calibration_offset_ignored = staticmethod(calibration_offset_ignored)


_MODEL_QUIRKS: ModelQuirks = _Surface()
_IGNORED_OFFSET_QUIRK: IgnoredOffsetQuirk = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
