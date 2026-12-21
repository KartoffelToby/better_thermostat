"""Quirks for the Shelly TRV (Gen1, SHTRV-01).

Home Assistant's Shelly integration has no mode of its own for this TRV. It
reports the TRV as off whenever the setpoint sits at the minimum of 4 °C,
and switching the TRV off writes that minimum. A setpoint Better Thermostat
writes at the minimum to close the valve therefore reads back as the TRV
being switched off, and Better Thermostat would adopt that as the user
turning the room off. The TRV also takes a setpoint of 4.5 °C as 4 °C and
reads back as off, so the lowest setpoint written is 1 °C above the minimum:
the TRV holds 5 °C, stays on and still closes the valve.

Everything else stays as the default quirks have it.
"""

from __future__ import annotations

from custom_components.better_thermostat.model_fixes.default import (
    fix_local_calibration,
    fix_target_temperature_calibration,
    initial_tweak,
    override_set_hvac_mode,
    override_set_temperature,
)
from custom_components.better_thermostat.model_fixes.types import (
    InitialTweakQuirk,
    LowestSetpointQuirk,
    ModelFixHost,
    ModelQuirks,
)

# How far above its minimum the TRV holds a setpoint instead of falling back to
# the minimum, in Kelvin. Firmware 20240619-130912/v2.2.4 reports 4.0 °C and off
# for a setpoint of 4.5 °C, and holds 5.0 °C.
_LOWEST_HELD_MARGIN_KELVIN = 1.0

__all__ = [
    "fix_local_calibration",
    "fix_target_temperature_calibration",
    "initial_tweak",
    "lowest_setpoint",
    "override_set_hvac_mode",
    "override_set_temperature",
]


def lowest_setpoint(self: ModelFixHost, entity_id: str, min_temp: float) -> float:
    """Return the lowest setpoint that does not read back as off.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    entity_id : str
        Entity id of the TRV
    min_temp : float
        Minimum setpoint the TRV publishes, in Celsius

    Returns
    -------
    float
        1 °C above ``min_temp``
    """
    return min_temp + _LOWEST_HELD_MARGIN_KELVIN


class _Surface:
    """Quirk surface of the module, bound below to each Protocol it implements."""

    fix_local_calibration = staticmethod(fix_local_calibration)
    fix_target_temperature_calibration = staticmethod(
        fix_target_temperature_calibration
    )
    override_set_hvac_mode = staticmethod(override_set_hvac_mode)
    override_set_temperature = staticmethod(override_set_temperature)
    initial_tweak = staticmethod(initial_tweak)
    lowest_setpoint = staticmethod(lowest_setpoint)


_MODEL_QUIRKS: ModelQuirks = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
_LOWEST_SETPOINT_QUIRK: LowestSetpointQuirk = _Surface()
