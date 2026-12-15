"""System clock and waits backed by Home Assistant's timer and state events."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
import contextlib
from datetime import datetime
import time

from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util


class SystemClock:
    """Wall-clock and monotonic time from the running system.

    Shell-side implementation of :class:`~..core.clock.Clock`.
    """

    def monotonic(self) -> float:
        """Return the system monotonic timestamp."""
        return time.monotonic()

    def now(self) -> datetime:
        """Return the current time in Home Assistant's configured timezone."""
        return dt_util.now()

    def utcnow(self) -> datetime:
        """Return the current time in UTC."""
        return dt_util.utcnow()


async def wait_for_ha_timer(hass: HomeAssistant, seconds: float) -> None:
    """Return once Home Assistant's scheduler has run ``seconds`` on.

    The wait runs on Home Assistant's timer, so it follows Home Assistant's
    clock and a test moves it with ``async_fire_time_changed``. Cancelling
    the awaiting task cancels the timer with it. A negative ``seconds`` is
    due at once.
    """
    await wait_for_change(hass, (), seconds)


def _any_state(_state: State | None) -> bool:
    return True


type Subscribe = Callable[[Callable[[], None]], Callable[[], None]]


class HaDeadline:
    """A deadline on Home Assistant's timer that several waits share.

    A watch that waits again on every report keeps one deadline for the
    whole watch, however often the device reports. ``close`` cancels the
    timer once the watch is over.
    """

    def __init__(self, hass: HomeAssistant, seconds: float) -> None:
        """Start the deadline ``seconds`` from now."""
        self._expired: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._cancel_timer = async_call_later(hass, max(seconds, 0.0), self._expire)

    @callback
    def _expire(self, _now: datetime) -> None:
        self._expired.set_result(None)

    @property
    def passed(self) -> bool:
        """Whether the deadline has passed."""
        return self._expired.done()

    def on_expiry(self, action: Callable[[], None]) -> Callable[[], None]:
        """Run ``action`` once the deadline passes; return the unsubscribe."""

        def _run(_future: asyncio.Future[None]) -> None:
            action()

        self._expired.add_done_callback(_run)

        def _unsubscribe() -> None:
            self._expired.remove_done_callback(_run)

        return _unsubscribe

    def close(self) -> None:
        """Cancel the timer behind the deadline."""
        self._cancel_timer()

    def __enter__(self) -> HaDeadline:
        """Return the deadline for the watch the block runs."""
        return self

    def __exit__(self, *_exc_info: object) -> None:
        """Cancel the timer once the watch is over."""
        self.close()


async def wait_for_change(
    hass: HomeAssistant,
    entity_ids: Iterable[str],
    until: float | HaDeadline,
    *,
    accept: Callable[[State | None], bool] = _any_state,
    subscribe: Subscribe | None = None,
) -> bool:
    """Wait for a report of ``entity_ids`` or a notification, up to ``until``.

    Returns True as soon as one of the entities reports a new state that
    ``accept`` takes, or ``subscribe``'s source notifies. Returns False once
    the deadline passes without either: ``until`` seconds on Home
    Assistant's timer, or a deadline the caller shares across its waits. A
    report or notification arriving after the deadline has passed reports
    the deadline. A deadline the wait made for itself ends with the wait; a
    shared one stays armed. Ending one subscription that raises still ends
    the others and that deadline, and the wait raises the error.
    """
    deadline = until if isinstance(until, HaDeadline) else HaDeadline(hass, until)
    outcome: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

    def _resolve_change() -> None:
        if not outcome.done():
            outcome.set_result(not deadline.passed)

    def _resolve_deadline() -> None:
        if not outcome.done():
            outcome.set_result(False)

    @callback
    def _reported(event: Event[EventStateChangedData]) -> None:
        if accept(event.data["new_state"]):
            _resolve_change()

    # Every subscription is ended and the wait's own deadline closed last,
    # whichever of them raises.
    with contextlib.ExitStack() as cleanup:
        if deadline is not until:
            cleanup.callback(deadline.close)
        if deadline.passed:
            return False
        cleanup.callback(deadline.on_expiry(_resolve_deadline))
        watched = list(dict.fromkeys(entity_ids))
        if watched:
            cleanup.callback(async_track_state_change_event(hass, watched, _reported))
        if subscribe is not None:
            cleanup.callback(subscribe(_resolve_change))
        return await outcome
