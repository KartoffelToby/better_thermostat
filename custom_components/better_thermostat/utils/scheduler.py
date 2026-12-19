"""Scheduling facade for the control loop.

All places that want a control cycle — event handlers, the reconciler,
the watchdog, service calls — go through :func:`request_control_cycle`
instead of touching the control queue directly. The queue holds at most
one pending cycle and a cycle builds its snapshot when it starts, so
requests coalesce: a pending request already covers any state change
that arrives before the cycle runs.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import Context

    from ..climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)


def request_control_cycle(
    self: BetterThermostat,
    *,
    replace_pending: bool = False,
    origin: Context | None = None,
) -> None:
    """Request one control cycle, coalescing with any pending request.

    Never blocks the caller. With ``replace_pending`` a stale pending
    item is dropped first (window transitions jump the line).

    Parameters
    ----------
    self :
        BetterThermostat entity instance that owns the control queue.
    replace_pending : bool
        Whether to drop any pending request before enqueueing this one.
    origin : Context | None
        The context of the call or report the cycle answers; the cycle's
        writes carry a context derived from it.
    """
    if origin is not None:
        self.command_contexts.note_origin(origin)
    queue = self.control_queue_task
    if replace_pending:
        empty_queue(queue)
    elif not queue.empty():
        # A cycle is already pending; it will see the new state. The
        # facade enforces the single-pending-cycle contract here rather
        # than relying on the queue's capacity.
        _LOGGER.debug(
            "better_thermostat %s: control cycle already pending, coalescing",
            self.device_name,
        )
        return
    # The queue is empty here, checked above or just drained, so the put
    # cannot overflow it.
    queue.put_nowait(self)


def empty_queue(q: asyncio.Queue[BetterThermostat]) -> None:
    """Empty out a queue of pending items.

    Consumes all pending items from the queue and marks them as done.

    Parameters
    ----------
    q : asyncio.Queue
        The queue whose pending items are consumed and marked done.
    """
    for _ in range(q.qsize()):
        q.get_nowait()
        q.task_done()
