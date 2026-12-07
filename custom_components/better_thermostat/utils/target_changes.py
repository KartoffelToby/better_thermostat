"""Attribute each change of the room's targets to what caused it.

A path that moves the heating or cooling target declares its cause around
the move with :func:`target_change_cause`. The thermostat compares its
targets with the ones it last attributed whenever such a block ends and
whenever it publishes its state, so a move along a path that declares no
cause is still recorded, as the thermostat's own.

The targets the thermostat publishes first once it has started are where
it starts from, not a change: they become the reference, and nothing before
them is recorded.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from ..core.target_change import (
    TargetChange,
    TargetChangeActor,
    TargetChangeCause,
    actor_of,
)
from .const import EVENT_TARGET_CHANGED, SIGNAL_TARGET_CHANGED
from .helpers import celsius_to_system_temperature

if TYPE_CHECKING:
    from homeassistant.core import Context, HomeAssistant

    from ..climate import BetterThermostat


# How many changes the log keeps for the diagnostics download.
TARGET_CHANGE_HISTORY = 20


@dataclass(frozen=True, slots=True)
class _DeclaredCause:
    """A cause a path declared for the moves it is about to make."""

    cause: TargetChangeCause
    origin: Context | None
    device_report: bool
    entity_id: str | None


class TargetChangeLog:
    """The latest attributed change and the targets it left in place."""

    def __init__(self) -> None:
        """Start with no change, no reference and not tracking."""
        self.latest: TargetChange | None = None
        self.history: deque[TargetChange] = deque(maxlen=TARGET_CHANGE_HISTORY)
        self.latest_origin: Context | None = None
        self.declared: _DeclaredCause | None = None
        self._tracking = False
        self._targets: tuple[float, float | None] | None = None

    @property
    def tracking(self) -> bool:
        """Return whether the log records moves of the targets."""
        return self._tracking

    def start_tracking(self) -> None:
        """Record moves from now on; the next targets seen are the reference."""
        self._tracking = True

    def record(self, heat: float, cool: float | None) -> TargetChange | None:
        """Record a move away from the reference, if the targets made one.

        The first targets the log sees once it tracks become the reference.

        Returns
        -------
        TargetChange | None
            The change recorded, or None if the targets did not move or are
            the first ones seen.
        """
        if self._targets is None or self._targets == (heat, cool):
            self._targets = (heat, cool)
            return None
        heat_before, cool_before = self._targets
        self._targets = (heat, cool)
        declared = self.declared
        if declared is None:
            cause = TargetChangeCause.OTHER
            actor = TargetChangeActor.BETTER_THERMOSTAT
            origin = None
            entity_id = None
        else:
            cause = declared.cause
            origin = declared.origin
            entity_id = declared.entity_id
            actor = (
                TargetChangeActor.BETTER_THERMOSTAT
                if origin is None and not declared.device_report
                else actor_of(
                    user_id=origin.user_id if origin is not None else None,
                    parent_id=origin.parent_id if origin is not None else None,
                    device_report=declared.device_report,
                )
            )
        self.latest = TargetChange(
            cause=cause,
            actor=actor,
            changed_at=dt_util.utcnow(),
            heat_before=heat_before,
            heat_after=heat,
            cool_before=cool_before,
            cool_after=cool,
            entity_id=entity_id,
            user_id=origin.user_id if origin is not None else None,
            context_id=origin.id if origin is not None else None,
        )
        self.history.append(self.latest)
        self.latest_origin = origin
        return self.latest


def attribute_target_change(self: BetterThermostat) -> TargetChange | None:
    """Record a move of the targets under the cause declared right now.

    A recorded move is announced on the bus as ``EVENT_TARGET_CHANGED``,
    under the context of the call or report that caused it, and with
    ``SIGNAL_TARGET_CHANGED``, so what publishes it does not wait for the
    thermostat's state to change.

    Returns
    -------
    TargetChange | None
        The change recorded, if the targets moved.
    """
    log = self.target_changes
    if not log.tracking:
        return None
    change = log.record(self.heat_target_temperature, self.cool_target_temperature)
    if change is not None:
        self.hass.bus.async_fire(
            EVENT_TARGET_CHANGED,
            target_change_event_data(self, change),
            context=log.latest_origin,
        )
        async_dispatcher_send(self.hass, SIGNAL_TARGET_CHANGED.format(self.unique_id))
    return change


@contextmanager
def target_change_cause(
    self: BetterThermostat,
    cause: TargetChangeCause,
    *,
    origin: Context | None = None,
    device_report: bool = False,
    entity_id: str | None = None,
) -> Generator[None]:
    """Attribute the moves made inside the block to ``cause``.

    A move made before the block is recorded on entry, under no cause. A
    block nested in another leaves the outer cause in force: the outer path
    is the one that knows why it reached the inner one, as a preset's number
    knows why it sets the target through ``climate.set_temperature``.

    Parameters
    ----------
    self :
        The thermostat whose targets move.
    cause : TargetChangeCause
        What moves the targets inside the block.
    origin : Context | None
        The context of the call or report behind the cause.
    device_report : bool
        Whether ``origin`` is the context of a device's report.
    entity_id : str | None
        The device whose report causes the move.
    """
    log = self.target_changes
    if log.declared is not None:
        yield
        return
    attribute_target_change(self)
    log.declared = _DeclaredCause(cause, origin, device_report, entity_id)
    try:
        yield
    finally:
        attribute_target_change(self)
        log.declared = None


# The attributes a target change is published with, in the order it lists them.
TARGET_CHANGE_ATTRIBUTES: tuple[str, ...] = (
    "actor",
    "changed_at",
    "heat_target_before",
    "heat_target_after",
    "cool_target_before",
    "cool_target_after",
    "source_entity_id",
    "user_id",
    "context_id",
    "temperature_unit",
)

# The attributes that hold a temperature, in ``temperature_unit``.
TARGET_CHANGE_TEMPERATURES: tuple[str, ...] = (
    "heat_target_before",
    "heat_target_after",
    "cool_target_before",
    "cool_target_after",
)


def target_change_attributes(
    change: TargetChange, hass: HomeAssistant
) -> dict[str, object]:
    """Return the attributes a target change is published with.

    Parameters
    ----------
    change : TargetChange
        The change to publish.
    hass : HomeAssistant
        The instance whose temperature unit the targets are published in.

    Returns
    -------
    dict[str, object]
        The actor, the moment, both targets before and after in the system
        unit and that unit, and, where known, the device, the user and the
        context of the cause.
    """

    def published(temperature: float | None) -> float | None:
        if temperature is None:
            return None
        return celsius_to_system_temperature(hass, temperature)

    return {
        "actor": change.actor.value,
        "changed_at": change.changed_at.isoformat(),
        "heat_target_before": published(change.heat_before),
        "heat_target_after": published(change.heat_after),
        "cool_target_before": published(change.cool_before),
        "cool_target_after": published(change.cool_after),
        "source_entity_id": change.entity_id,
        "user_id": change.user_id,
        "context_id": change.context_id,
        "temperature_unit": str(hass.config.units.temperature_unit),
    }


def target_change_diagnostics(
    change: TargetChange, hass: HomeAssistant
) -> dict[str, object]:
    """Return one change as the diagnostics download lists it.

    The cause and the published attributes, without the user and the
    context, which name nothing a maintainer reading the download can use.
    """
    attributes = target_change_attributes(change, hass)
    attributes.pop("user_id")
    attributes.pop("context_id")
    return {"cause": change.cause.value, **attributes}


def target_change_event_data(
    self: BetterThermostat, change: TargetChange
) -> dict[str, object]:
    """Return the data ``EVENT_TARGET_CHANGED`` carries for ``change``.

    It names the thermostat and the cause, followed by the attributes the
    *Last target change* sensor publishes, which include the unit their
    temperatures are in, so a later look at the event reads them in that
    unit.
    """
    return {
        "entity_id": self.entity_id,
        "cause": change.cause.value,
        **target_change_attributes(change, self.hass),
    }
