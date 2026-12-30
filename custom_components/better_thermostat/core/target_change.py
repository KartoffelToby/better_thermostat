"""Where a change of the room's target, mode or preset came from.

The thermostat keeps the latest change of its heating or cooling target,
and the latest change of its HVAC mode or preset, together with what caused
each and who stood behind that cause, and publishes them. A setting that
moves "by itself" then names its source: a call on the thermostat, a preset,
a turn at a device, a device's new range.

The values of both enums are a public contract: the diagnostic sensor
publishes them as its state and attributes, and automations compare
against them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class ChangeCause(StrEnum):
    """What moved the room's target temperature, mode or preset."""

    # A ``climate.set_temperature`` call on the thermostat.
    SET_TEMPERATURE = "set_temperature"
    # A ``climate.set_hvac_mode``, ``turn_on`` or ``turn_off`` call on the
    # thermostat.
    SET_HVAC_MODE = "set_hvac_mode"
    # A preset was selected, or left.
    PRESET = "preset"
    # Nobody is in the room, and it switched to Away.
    ABSENCE = "absence"
    # Somebody came back, and the room's setting with them.
    RETURN = "return"
    # Somebody is expected back, and the room warms up for it.
    PREHEATING = "preheating"
    # A boost ended by itself, and the preset before it came back.
    BOOST_ENDED = "boost_ended"
    # The temperature of the active preset was changed through its number.
    PRESET_TEMPERATURE = "preset_temperature"
    # A heating device reported a new setpoint or mode and the room took it
    # over.
    TRV = "trv"
    # The cooler reported a new setpoint and the room took it over.
    COOLER = "cooler"
    # The control thermostat reported a new setpoint and the room took it over.
    CONTROL_THERMOSTAT = "control_thermostat"
    # The target was moved into the range the devices allow.
    RANGE = "range"
    # Any other path; the thermostat moved the setting on its own.
    OTHER = "other"


class ChangeActor(StrEnum):
    """Who stood behind the cause of a change."""

    # A user, through the UI or an API token.
    USER = "user"
    # An automation or script, or anything else triggered by another event.
    AUTOMATION = "automation"
    # A call that names neither a user nor a triggering event.
    SERVICE = "service"
    # A device, by its own report: a turn at the device, its own schedule,
    # or its integration.
    DEVICE = "device"
    # Better Thermostat itself.
    BETTER_THERMOSTAT = "better_thermostat"


def actor_of(
    *, user_id: str | None, parent_id: str | None, device_report: bool
) -> ChangeActor:
    """Return who stands behind a call or report with the given context.

    Home Assistant gives a user's call the user's id and an automation's
    call the id of the event that triggered it as parent. A device report
    carries the context of the call made on the device for a few seconds
    after it, so a report under a user's or an automation's context was
    set at the device through Home Assistant, not at the device itself.

    Parameters
    ----------
    user_id : str | None
        The user id of the context.
    parent_id : str | None
        The parent id of the context.
    device_report : bool
        Whether the context is that of a device's report rather than of a
        call on the thermostat.

    Returns
    -------
    ChangeActor
        The user if the context names one, else an automation if it names a
        parent, else the device for a report and a bare service call
        otherwise.
    """
    if user_id is not None:
        return ChangeActor.USER
    if parent_id is not None:
        return ChangeActor.AUTOMATION
    if device_report:
        return ChangeActor.DEVICE
    return ChangeActor.SERVICE


@dataclass(frozen=True, slots=True)
class TargetChange:
    """One change of the room's heating or cooling target.

    Attributes
    ----------
    cause : ChangeCause
        What moved the target.
    actor : ChangeActor
        Who stood behind the cause.
    changed_at : datetime
        When the thermostat took the change over.
    heat_before, heat_after : float
        The heating target before and after the change.
    cool_before, cool_after : float | None
        The cooling target before and after; ``None`` without one.
    entity_id : str | None
        The device whose report caused the change, if a device's did.
    user_id : str | None
        The user behind the change, if Home Assistant names one.
    context_id : str | None
        The id of the context of the call or report that caused it.
    """

    cause: ChangeCause
    actor: ChangeActor
    changed_at: datetime
    heat_before: float
    heat_after: float
    cool_before: float | None
    cool_after: float | None
    entity_id: str | None = None
    user_id: str | None = None
    context_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModeChange:
    """One change of the room's HVAC mode or preset.

    Attributes
    ----------
    cause : ChangeCause
        What moved the mode or the preset.
    actor : ChangeActor
        Who stood behind the cause.
    changed_at : datetime
        When the thermostat took the change over.
    hvac_mode_before, hvac_mode_after : str | None
        The room's HVAC mode before and after the change.
    preset_before, preset_after : str
        The preset before and after the change.
    entity_id : str | None
        The device whose report caused the change, if a device's did.
    user_id : str | None
        The user behind the change, if Home Assistant names one.
    context_id : str | None
        The id of the context of the call or report that caused it.
    """

    cause: ChangeCause
    actor: ChangeActor
    changed_at: datetime
    hvac_mode_before: str | None
    hvac_mode_after: str | None
    preset_before: str
    preset_after: str
    entity_id: str | None = None
    user_id: str | None = None
    context_id: str | None = None
