"""Contexts Better Thermostat's writes carry.

Home Assistant tells who caused a state change by the context it carries:
a user's call carries the user's id, an automation's call names the context
that triggered it as its parent. Each control cycle writes to the devices
under a context of its own. A cycle requested on behalf of a call or a
device report names the call's or the report's context as the parent of
its own, so the logbook and the history trace a write back to its cause. A cycle nothing
asked for, such as a periodic tick, writes under a fresh context, and so does
a write made between cycles.

A device that confirms a write reports under the context of that write for
a few seconds, so a report under one of the contexts kept here is a copy of
one of BT's own writes.
"""

from __future__ import annotations

from collections import deque
import time

from homeassistant.core import Context
from homeassistant.helpers.entity import CONTEXT_RECENT_TIME_SECONDS, Entity

# How many of its own contexts BT recognises. A device reports under the
# context of a write only for a few seconds after it, so the contexts of the
# last few cycles are all that a report can carry.
OWN_CONTEXT_MEMORY = 32


def derive_context(origin: Context | None) -> Context:
    """Return a fresh context caused by ``origin``, or an unrelated one.

    The new context names ``origin`` as its parent but carries no user: a
    write under a user's id would be checked against that user's rights,
    and a service Home Assistant reserves for administrators would refuse
    a write a household member's change caused. The parent leads the
    logbook back to the user all the same.

    Parameters
    ----------
    origin : Context | None
        The context of the call or report the new context answers.

    Returns
    -------
    Context
        A new context naming ``origin`` as its parent; with no origin, a
        context without one.
    """
    if origin is None:
        return Context()
    return Context(parent_id=origin.id)


def call_context(entity: Entity) -> Context | None:
    """Return the context of the call the entity is answering, if recent.

    Home Assistant hands an entity the context of each service call made on
    it and treats that context as the cause of what the entity does for a
    few seconds afterwards; this reads it under the same rule.
    """
    context = getattr(entity, "_context", None)
    set_at = getattr(entity, "_context_set", None)
    if not isinstance(context, Context) or not isinstance(set_at, float):
        return None
    if time.time() - set_at > CONTEXT_RECENT_TIME_SECONDS:
        return None
    return context


def pass_call_context(source: Entity, target: Entity) -> None:
    """Hand the call ``source`` is answering on to ``target``.

    An entity of BT's that acts through the thermostat makes the call it
    answers the cause of what the thermostat does with it.
    """
    context = call_context(source)
    if context is not None:
        target.async_set_context(context)


# The leading characters of a ULID, which encode its creation time in
# milliseconds; Home Assistant gives every context such an id.
_ULID_TIME_CHARS = 10


def _created_at(context: Context) -> str:
    """Return the part of a context id that orders contexts by creation time."""
    return context.id[:_ULID_TIME_CHARS]


class CommandContexts:
    """The contexts of BT's own writes, and the cause of the next cycle."""

    def __init__(self) -> None:
        """Start with no cause pending and no context of BT's own."""
        self._pending_origin: Context | None = None
        self._own_ids: deque[str] = deque(maxlen=OWN_CONTEXT_MEMORY)

    def note_origin(self, origin: Context | None) -> None:
        """Name what the next cycle answers; the newest cause wins.

        Requests coalesce into one cycle, so the cycle answers the newest of
        the calls and reports that asked for it. Newest is the moment a cause
        was created, which the leading time part of a Home Assistant context
        id carries to the millisecond: a retry or a follow-up that names an
        older cause leaves a newer one in place, and of two causes from the
        same millisecond the one noted last wins. A request without a cause
        leaves the pending one alone.
        """
        if not isinstance(origin, Context):
            return
        pending = self._pending_origin
        if pending is None or _created_at(origin) >= _created_at(pending):
            self._pending_origin = origin

    def open(self) -> Context:
        """Return the context for the cycle that starts now, and keep it.

        The context is derived from the pending cause, which it consumes.
        """
        context = derive_context(self._pending_origin)
        self._pending_origin = None
        self._own_ids.append(context.id)
        return context

    def open_unrelated(self) -> Context:
        """Return a context of BT's own that answers no cause, and keep it.

        A pending cause stays pending for the next cycle.
        """
        context = Context()
        self._own_ids.append(context.id)
        return context

    def __contains__(self, context: object) -> bool:
        """Return whether ``context`` is one BT wrote under."""
        return isinstance(context, Context) and context.id in self._own_ids
