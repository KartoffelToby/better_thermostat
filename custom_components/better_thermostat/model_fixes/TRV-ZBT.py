"""Quirks for the Sonoff TRV-ZBT (TRV Gen2) Zigbee TRV.

The TRV-ZBT regulates on an external temperature once its sensor selector
names one, and reads that temperature from an input nobody else keeps
current. That input and the selector carry the same names as on the TRVZB,
so the TRVZB write is reused to mirror the room temperature into it.

Its valve takes the opening its own controller holds while heating and the
one it holds while idle. Better Thermostat writes its position into both,
so the valve holds that position whichever state the controller is in.
The TRVZB write handles the pair; the close bump the TRVZB motor needs is
left out.

With both openings on one position the TRV's own setpoint has no say in how
far the valve opens. The TRV therefore keeps the room target as its setpoint
while Better Thermostat drives the valve: the display shows the target, and
a turn of the knob starts from it.
"""

from __future__ import annotations

from custom_components.better_thermostat.model_fixes.default import (
    fix_local_calibration,
    initial_tweak,
    override_set_hvac_mode,
    override_set_temperature,
)
from custom_components.better_thermostat.model_fixes.TRVZB import (
    has_valve_channel,
    maybe_set_external_temperature,
    maybe_set_sonoff_valve_percent,
    single_valve_write_readings,
    valve_readings,
)
from custom_components.better_thermostat.model_fixes.types import (
    ExternalTemperatureQuirk,
    InitialTweakQuirk,
    ModelFixHost,
    ModelQuirks,
    SingleValveWriteQuirk,
    ValveChannelQuirk,
    ValveQuirk,
    ValveReadingsQuirk,
)
from custom_components.better_thermostat.utils.helpers import regulation_target

__all__ = [
    "fix_local_calibration",
    "fix_target_temperature_calibration",
    "has_valve_channel",
    "initial_tweak",
    "maybe_set_external_temperature",
    "override_set_hvac_mode",
    "override_set_temperature",
    "override_set_valve",
    "single_valve_write_readings",
    "valve_readings",
]


def fix_target_temperature_calibration(
    self: ModelFixHost, entity_id: str, temperature: float
) -> float:
    """Return the room target while Better Thermostat drives the valve.

    Parameters
    ----------
    self : ModelFixHost
        Host providing the room target and the per-TRV records
    entity_id : str
        Entity ID of the TRV the setpoint is for
    temperature : float
        Setpoint the calibration computed, in degrees Celsius

    Returns
    -------
    float
        The target the calibration regulates to while it commands the valve
        and both openings take the command, ``temperature`` otherwise.
    """
    command = self.real_trvs[entity_id].calibration_balance
    if command is None or not command["apply_valve"]:
        return temperature
    if not has_valve_channel(self, entity_id):
        return temperature
    return regulation_target(self)


async def override_set_valve(self: ModelFixHost, entity_id: str, percent: int) -> bool:
    """Write the valve position into the heating and the idle opening.

    Returns True when the position went out, False to let the adapter
    fallback run.
    """
    return await maybe_set_sonoff_valve_percent(
        self, entity_id, max(0, min(100, percent))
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
    maybe_set_external_temperature = staticmethod(maybe_set_external_temperature)
    override_set_valve = staticmethod(override_set_valve)
    has_valve_channel = staticmethod(has_valve_channel)
    valve_readings = staticmethod(valve_readings)
    single_valve_write_readings = staticmethod(single_valve_write_readings)


_MODEL_QUIRKS: ModelQuirks = _Surface()
_EXTERNAL_TEMPERATURE_QUIRK: ExternalTemperatureQuirk = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
_VALVE_QUIRK: ValveQuirk = _Surface()
_VALVE_CHANNEL_QUIRK: ValveChannelQuirk = _Surface()
_VALVE_READINGS_QUIRK: ValveReadingsQuirk = _Surface()
_SINGLE_VALVE_WRITE_QUIRK: SingleValveWriteQuirk = _Surface()
