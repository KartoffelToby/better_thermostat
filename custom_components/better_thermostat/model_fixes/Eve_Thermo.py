"""Quirks for the Eve Thermo under HomeKit.

Home Assistant's HomeKit Device integration registers the TRV with the model
name ``Eve Thermo``. On firmware 2.0.1 over Bluetooth its entity can jump to
a current temperature of exactly 40.0 °C from a reading in the twenties and
go back with the next reading, or keep the 40.0 °C for as long as the TRV
sends nothing. Better Thermostat would take that as a hot TRV and raise the
setpoint to its maximum, which opens the valve.

A reading of exactly 40.0 °C is therefore treated as no measurement, and the
last reading before it stays in place. A TRV that does heat up to 40 °C loses
little by that: the readings on either side of 40.0 °C are taken as usual.

The same model name under another integration is left alone, and everything
else stays as the default quirks have it.
"""

from __future__ import annotations

from typing import Final

from custom_components.better_thermostat.model_fixes.default import (
    fix_local_calibration,
    fix_target_temperature_calibration,
    initial_tweak,
    override_set_hvac_mode,
    override_set_temperature,
)
from custom_components.better_thermostat.model_fixes.types import (
    InitialTweakQuirk,
    ModelFixHost,
    ModelQuirks,
    PlausibleTemperatureQuirk,
)

__all__ = [
    "fix_local_calibration",
    "fix_target_temperature_calibration",
    "initial_tweak",
    "is_plausible_trv_temperature",
    "override_set_hvac_mode",
    "override_set_temperature",
]

_HOMEKIT_INTEGRATION: Final = "homekit_controller"

# The reading the entity shows in place of a measurement, in degrees Celsius.
_FALSE_READING_CELSIUS: Final = 40.0

# How far a reading may sit from that value and still be it, in degrees
# Celsius. Home Assistant publishes tenths of a degree Celsius or whole degrees
# Fahrenheit, so 40.0 °C and 104 °F are the only published readings this near;
# the margin takes up the floating-point error of the conversion.
_FALSE_READING_TOLERANCE_KELVIN: Final = 0.05


def is_plausible_trv_temperature(
    self: ModelFixHost, entity_id: str, reading: float
) -> bool:
    """Report whether a current temperature can be a measurement of the Eve.

    Parameters
    ----------
    self : ModelFixHost
        The Better Thermostat instance, supplying the TRV records.
    entity_id : str
        Entity id of the TRV.
    reading : float
        The current temperature the TRV reports, in degrees Celsius.

    Returns
    -------
    bool
        False when the TRV is paired through HomeKit and reports 40.0 °C.
    """
    return (
        self.real_trvs[entity_id].integration != _HOMEKIT_INTEGRATION
        or abs(reading - _FALSE_READING_CELSIUS) >= _FALSE_READING_TOLERANCE_KELVIN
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
    is_plausible_trv_temperature = staticmethod(is_plausible_trv_temperature)


_MODEL_QUIRKS: ModelQuirks = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
_PLAUSIBLE_TEMPERATURE_QUIRK: PlausibleTemperatureQuirk = _Surface()
