"""Where a change of the room's target temperature came from.

The thermostat keeps the latest change of its heating or cooling target
together with what caused it and who stood behind that cause, and publishes
both. A target that moves "by itself" then names its source: a call on the
thermostat, a preset, a turn at a device, a device's new range.

The values of both enums are a public contract: the diagnostic sensor
publishes them as its state and attributes, and automations compare
against them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class TargetChangeCause(StrEnum):
    """What moved the room's target temperature."""

    # A ``climate.set_temperature`` call on the thermostat.
    SET_TEMPERATURE = "set_temperature"
    # A preset was selected, or left.
    PRESET = "preset"
    # The temperature of the active preset was changed through its number.
    PRESET_TEMPERATURE = "preset_temperature"
    # A heating device reported a new setpoint and the room took it over.
    TRV = "trv"
    # The cooler reported a new setpoint and the room took it over.
    COOLER = "cooler"
    # The target was moved into the range the devices allow.
    RANGE = "range"
    # Any other path; the thermostat moved the target on its own.
    OTHER = "other"


class TargetChangeActor(StrEnum):
    """Who stood behind the cause of a target change."""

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
) -> TargetChangeActor:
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
    TargetChangeActor
        The user if the context names one, else an automation if it names a
        parent, else the device for a report and a bare service call
        otherwise.
    """
    if user_id is not None:
        return TargetChangeActor.USER
    if parent_id is not None:
        return TargetChangeActor.AUTOMATION
    if device_report:
        return TargetChangeActor.DEVICE
    return TargetChangeActor.SERVICE


@dataclass(frozen=True, slots=True)
class TargetChange:
    """One change of the room's heating or cooling target.

    Attributes
    ----------
    cause : TargetChangeCause
        What moved the target.
    actor : TargetChangeActor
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

    cause: TargetChangeCause
    actor: TargetChangeActor
    changed_at: datetime
    heat_before: float
    heat_after: float
    cool_before: float | None
    cool_after: float | None
    entity_id: str | None = None
    user_id: str | None = None
    context_id: str | None = None
