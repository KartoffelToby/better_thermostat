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
    answers the cause of what the thermostat does with it. When ``source``
    answers no call, ``target`` answers none either: the call ``target``
    itself answered a moment ago did not cause what ``source`` asks of it,
    so it is dropped the way Home Assistant drops a call that is no longer
    recent.
    """
    context = call_context(source)
    if context is not None:
        target.async_set_context(context)
    elif call_context(target) is not None:
        target._context = None
        target._context_set = None


# The leading characters of a ULID, which encode its creation time in
# milliseconds; Home Assistant gives every context such an id.
_ULID_TIME_CHARS = 10


def _created_at(context: Context) -> str:
    """Return the part of a context id that orders contexts by creation time."""
    return context.id[:_ULID_TIME_CHARS]


def newer_cause(pending: Context | None, named: Context | None) -> Context | None:
    """Return the newer of the cause already ``pending`` and the one now ``named``.

    Newer is the moment a cause was created, which the leading time part of
    a Home Assistant context id carries to the millisecond. Of two causes
    from the same millisecond the one named now wins. Naming no cause leaves
    the pending one.
    """
    if named is None:
        return pending
    if pending is None or _created_at(named) >= _created_at(pending):
        return named
    return pending


class CommandContexts:
    """The contexts of BT's own writes, and the cause of the next cycle."""

    def __init__(self) -> None:
        """Start with no cause pending and no context of BT's own."""
        self._pending_origin: Context | None = None
        self._answered: Context | None = None
        self._own_ids: deque[str] = deque(maxlen=OWN_CONTEXT_MEMORY)

    def note_origin(self, origin: Context | None) -> None:
        """Name what the next cycle answers; the newest cause wins.

        Requests coalesce into one cycle, so the cycle answers the newest of
        the calls and reports that asked for it (:func:`newer_cause`): a
        retry or a follow-up that names an older cause leaves a newer one in
        place. A request without a cause leaves the pending one alone.

        A context BT wrote under is no cause of its own: a device answering
        a write reports under it for a few seconds. It stands for the cause
        it answered (:meth:`cause_of`), and for none when it answered none.
        """
        if not isinstance(origin, Context):
            return
        if origin in self:
            origin = self.cause_of(origin)
            if origin is None:
                return
        self._pending_origin = newer_cause(self._pending_origin, origin)

    def open(self) -> Context:
        """Return the context for the cycle that starts now, and keep it.

        The context is derived from the pending cause, which it consumes
        and keeps as the cause the cycle answers.
        """
        self._answered = self._pending_origin
        context = derive_context(self._answered)
        self._pending_origin = None
        self._own_ids.append(context.id)
        return context

    def open_unrelated(self) -> Context:
        """Return a context of BT's own that answers no cause, and keep it.

        A pending cause stays pending for the next cycle.
        """
        self._answered = None
        context = Context()
        self._own_ids.append(context.id)
        return context

    def cause_of(self, context: Context | None) -> Context | None:
        """Return the cause a write under ``context`` answers, if it answers one.

        A cycle that has to run again, because the write budget deferred a
        write or a device refused one, hands this cause to its retry. The
        retry's context then names the cause as its parent, as the cycle's
        own context does. Home Assistant's logbook reads the user behind a
        write from that parent alone, so a retry that named the cycle's
        context instead would no longer lead back to the user.

        The context opened last answers the cause it was derived from, and
        none when nothing asked for it. An earlier context of BT's own
        answers none any more. Any other context is a call's or a report's,
        and so a cause itself.
        """
        if context is None:
            return None
        if context.id not in self._own_ids:
            return context
        return self._answered if context.id == self._own_ids[-1] else None

    def __contains__(self, context: object) -> bool:
        """Return whether ``context`` is one BT wrote under."""
        return isinstance(context, Context) and context.id in self._own_ids
