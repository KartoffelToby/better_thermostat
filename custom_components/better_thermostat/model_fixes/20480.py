"""Quirks for the IKEA LILJEBAGGE (E2497) radiator thermostat under Matter.

Home Assistant's Matter integration registers a device with its Matter
product id as the model id, and the LILJEBAGGE reports 20480. A product id is
unique only among one vendor's devices, so another vendor's Matter device
with the same product id is driven by this module as well.

The LILJEBAGGE publishes a local temperature calibration entity but, on
firmware 1.1.6, applies no offset written to it: neither the temperature it
reports nor its valve follows the offset. An offset calibration computes
every correction on top of the last one and so runs the offset to the end
of its range, so the quirk declares the offset ignored. Better Thermostat
then neither offers the offset calibration for this device nor writes an
offset to it.

That leaves the setpoint as the only way in, and firmware 1.1.6 makes every
setpoint change expensive. The head runs a PID controller on its own sensor
once a minute. Each new setpoint resets it: the valve is capped at 40 %, the
minimum opening drops to 0 % and the gains are scaled from the gap between
setpoint and reading. The cap rises by 2 points a minute only while the
reading stalls below the setpoint, so a full opening takes 30 minutes from
the last change. A calibration that moves the setpoint every cycle keeps the
head in that start for good, and the radiator heats slowly. A setpoint the
head reaches has a cost of its own: the firmware then keeps the valve at
20 % or more, also above the setpoint, and the room overheats.

Between those two states the head's integral term winds every setpoint
above its reading up to the cap within minutes, and closes the valve at any
setpoint below it. An intermediate setpoint therefore only delays the
opening, it does not size it. So the quirk writes two setpoints only:

* the highest setpoint the head publishes while the calibration asks for
  heat, that is, while the setpoint it computed lies above the head's
  reading. The gap is then at its 10 K maximum, the gains are at their
  highest, the head never reaches the setpoint, and the setpoint stays the
  same for the whole heating phase, so the cap can rise to 100 %;
* the lowest setpoint the head publishes while the calibration asks for
  none. That resets the minimum opening and closes the valve.

Whether heat is wanted stays the calibration mode's decision, so every mode
keeps its own timing: the default cascade by the room's distance to the
target, the controllers by the opening they ask for. The test reads the
calibrated setpoint against the head's reading, so the head's
self-heating compensation, which lowers that reading by up to 2.3 K, shifts
both sides alike and does not flip the answer.

A state is held for :data:`MIN_STATE_HOLD_SECONDS` before the quirk switches
back, so a demand that flickers around zero does not run the motor from end
to end every cycle. A room at or above its target closes the valve at once,
so the hold never heats past the target. Only a state the head was sent is
held: a cycle that computes a setpoint and sends none, as one in OFF or one
the write budget holds back, holds nothing, and neither does a state sent
before the TRV was last released or taken back.

Firmware 1.1.12 applies the offset, but only from -2.5 to 2.5 °C: a value
beyond that is taken into the entity and changes the reported temperature no
further (discussion #3103). So the quirk declares the offset ignored on older
firmware only, and declares the range the device applies.

Everything else stays as the default quirks have it.
"""

from __future__ import annotations

import logging
from time import monotonic
from typing import Final

from awesomeversion import AwesomeVersion, AwesomeVersionException
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.better_thermostat.model_fixes.default import (
    fix_local_calibration,
    initial_tweak,
    override_set_hvac_mode,
    override_set_temperature,
)
from custom_components.better_thermostat.model_fixes.types import (
    IgnoredOffsetQuirk,
    InitialTweakQuirk,
    ModelFixHost,
    ModelFixTrv,
    ModelQuirks,
    OffsetRangeQuirk,
    RegistryHost,
)
from custom_components.better_thermostat.utils.helpers import regulation_target

_LOGGER = logging.getLogger(__name__)

MIN_STATE_HOLD_SECONDS: Final = 600.0
"""Seconds the heating or closing setpoint is held before the quirk switches back."""

__all__ = [
    "MAX_CALIBRATION_OFFSET",
    "MIN_CALIBRATION_OFFSET",
    "MIN_STATE_HOLD_SECONDS",
    "calibration_offset_ignored",
    "fix_local_calibration",
    "fix_target_temperature_calibration",
    "initial_tweak",
    "override_set_hvac_mode",
    "override_set_temperature",
]

# First firmware that applies the offset, as the device reports it in its
# Matter Basic Information cluster. Home Assistant's Matter integration
# stores that string as the software version of the device.
_FIRST_FIRMWARE_APPLYING_OFFSET: Final = "1.1.12"

MIN_CALIBRATION_OFFSET: Final = -2.5
MAX_CALIBRATION_OFFSET: Final = 2.5


def calibration_offset_ignored(self: RegistryHost, entity_id: str) -> bool:
    """Report whether the LILJEBAGGE runs a firmware that ignores its offset.

    The firmware is read off the device the TRV's entity belongs to. While it
    cannot be read, the offset counts as ignored: an offset written to a
    device that ignores it runs away, and the target temperature calibration
    works on every firmware.

    Parameters
    ----------
    self : RegistryHost
        Caller providing Home Assistant access.
    entity_id : str
        Entity id of the TRV.

    Returns
    -------
    bool
        False when the device registry names firmware 1.1.12 or newer, True
        for an older firmware and for one that cannot be read.
    """
    entry = er.async_get(self.hass).async_get(entity_id)
    if entry is None or entry.device_id is None:
        return True
    device = dr.async_get(self.hass).async_get(entry.device_id)
    if not isinstance(device, dr.DeviceEntry) or not device.sw_version:
        return True
    try:
        return AwesomeVersion(device.sw_version) < _FIRST_FIRMWARE_APPLYING_OFFSET
    except AwesomeVersionException:
        return True


def _room_reached_target(self: ModelFixHost) -> bool:
    """Whether the room is at or above the target Better Thermostat heats to."""
    room = self.room_temperature
    return room is not None and room >= regulation_target(self)


def _held_state(trv: ModelFixTrv, lowest: float) -> bool | None:
    """Return the state a hold keeps the head in, or None when no hold is in force.

    A hold is in force for the state the quirk last chose only while the head
    holds it: a setpoint went out after the state was chosen, the last one
    sent lies on that state's side of the middle of the head's range, and the
    TRV has been neither released nor taken back since. A state chosen in a
    cycle that sent no setpoint never reached the head, and one from before a
    handover says nothing about the head now.
    """
    heating = trv.extra.get("_liljebagge_heating")
    if (
        not isinstance(heating, bool)
        or trv.extra.get("_liljebagge_handovers") != trv.handovers
        or trv.extra.get("_liljebagge_write_id", trv.last_setpoint_write_id)
        >= trv.last_setpoint_write_id
    ):
        return None
    sent = trv.commanded_setpoint
    middle = (lowest + trv.max_temp) / 2
    return heating if sent is not None and (sent > middle) == heating else None


def _heating_state(
    self: ModelFixHost, entity_id: str, heat_wanted: bool, lowest: float
) -> bool:
    """Return whether the head heats this cycle, and record a switch.

    Parameters
    ----------
    self : ModelFixHost
        Better Thermostat host providing the room state and the TRV record.
    entity_id : str
        Entity id of the TRV.
    heat_wanted : bool
        Whether the calibration asks for heat this cycle.
    lowest : float
        Lowest setpoint the head publishes, in Celsius.

    Returns
    -------
    bool
        True for the heating setpoint, False for the closing one.
    """
    trv = self.real_trvs[entity_id]
    scratchpad = trv.extra
    now = monotonic()
    heating = _held_state(trv, lowest)
    if heating is None or heating == heat_wanted:
        if heating is None:
            scratchpad["_liljebagge_switched_at"] = now
            scratchpad["_liljebagge_handovers"] = trv.handovers
            scratchpad["_liljebagge_write_id"] = trv.last_setpoint_write_id
        scratchpad["_liljebagge_heating"] = heat_wanted
        return heat_wanted

    held_for = now - scratchpad.get("_liljebagge_switched_at", now)
    closing_a_warm_room = heating and _room_reached_target(self)
    if held_for < MIN_STATE_HOLD_SECONDS and not closing_a_warm_room:
        _LOGGER.debug(
            "better_thermostat %s: %s - LILJEBAGGE holds its %s setpoint for "
            "another %.0f s",
            self.device_name,
            entity_id,
            "heating" if heating else "closing",
            MIN_STATE_HOLD_SECONDS - held_for,
        )
        return heating

    scratchpad["_liljebagge_heating"] = heat_wanted
    scratchpad["_liljebagge_switched_at"] = now
    scratchpad["_liljebagge_write_id"] = trv.last_setpoint_write_id
    return heat_wanted


def fix_target_temperature_calibration(
    self: ModelFixHost, entity_id: str, temperature: float
) -> float:
    """Turn the calibrated setpoint into the head's heating or closing setpoint.

    Parameters
    ----------
    self : ModelFixHost
        Better Thermostat host providing the room state and the TRV record.
    entity_id : str
        Entity id of the TRV.
    temperature : float
        Setpoint the calibration computed, in Celsius.

    Returns
    -------
    float
        The highest setpoint the head publishes while heat is wanted, its
        lowest otherwise. ``temperature`` unchanged while the head reports
        no reading or publishes no minimum.
    """
    trv = self.real_trvs[entity_id]
    reading = trv.current_temperature
    lowest = trv.min_temp
    if reading is None or lowest is None:
        return temperature

    heating = _heating_state(self, entity_id, temperature > reading, lowest)
    setpoint = trv.max_temp if heating else lowest
    if setpoint != temperature:
        _LOGGER.debug(
            "better_thermostat %s: %s - LILJEBAGGE setpoint model fix: %s to %s",
            self.device_name,
            entity_id,
            temperature,
            setpoint,
        )
    return setpoint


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
    MIN_CALIBRATION_OFFSET = MIN_CALIBRATION_OFFSET
    MAX_CALIBRATION_OFFSET = MAX_CALIBRATION_OFFSET


_MODEL_QUIRKS: ModelQuirks = _Surface()
_IGNORED_OFFSET_QUIRK: IgnoredOffsetQuirk = _Surface()
_INITIAL_TWEAK_QUIRK: InitialTweakQuirk = _Surface()
_OFFSET_RANGE_QUIRK: OffsetRangeQuirk = _Surface()
