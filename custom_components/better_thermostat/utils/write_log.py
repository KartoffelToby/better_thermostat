"""Keep the write logs of a room's TRVs across restarts.

The logs live in a store of their own, apart from the learned state: they
are evidence for a bug report, and losing them costs nothing the thermostat
needs. A store that cannot be read therefore starts the logs empty.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
import logging
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..core.recorder import Json
from ..core.write_log import LoggedChannel, LoggedValue, TrvWriteLog, WriteEvent
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION: Final = 1

# A crash loses at most this much of the log; a normal stop and an unload
# write what is left.
SAVE_DELAY_SECONDS: Final = 300.0


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Json]]:
    return Store(hass, _STORE_VERSION, f"{DOMAIN}_write_log_{entry_id}")


class RoomWriteLogs:
    """The write logs of one room's TRVs, keyed by entity id, and their store."""

    def __init__(self) -> None:
        """Start without a log and without a store."""
        self._logs: dict[str, TrvWriteLog] = {}
        self._store: Store[dict[str, Json]] | None = None
        self._unsaved = False
        self._save_scheduled = False
        self._handed_over = False
        self._closed = False

    def log_of(self, entity_id: str) -> TrvWriteLog:
        """Return the log of one TRV, which starts empty."""
        return self._logs.setdefault(entity_id, TrvWriteLog(self._schedule_save))

    async def load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Read the stored logs of the TRVs known by now, and save from now on.

        The log of a TRV the room no longer has is dropped.
        """
        store = _store(hass, entry_id)
        try:
            stored: Json = await store.async_load()
        except (
            HomeAssistantError,
            KeyError,
            NotImplementedError,
            OSError,
            TypeError,
        ) as err:
            _LOGGER.warning(
                "better_thermostat [%s]: the write log could not be read and "
                "starts empty: %s",
                entry_id,
                err,
            )
            stored = None
        if self._closed:
            return
        if isinstance(stored, dict):
            for entity_id, log in self._logs.items():
                log.restore(stored.get(entity_id))
        self._store = store
        if self._unsaved:
            self._schedule_save()

    @callback
    def move(self, old_entity_id: str, new_entity_id: str) -> None:
        """Hand the log of a TRV over to the entity id it is given."""
        log = self._logs.pop(old_entity_id, None)
        if log is not None:
            self._logs[new_entity_id] = log
            self._schedule_save()

    def export(self) -> dict[str, Json]:
        """Return every log as JSON-ready values, keyed by entity id."""
        return {entity_id: log.export() for entity_id, log in self._logs.items()}

    @callback
    def _schedule_save(self) -> None:
        self._unsaved = True
        # A save already due takes this change along. Asking again would move
        # it back, and a TRV written every few minutes would never be saved.
        if self._store is None or self._closed or self._save_scheduled:
            return
        self._save_scheduled = True
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY_SECONDS)

    def _data_to_save(self) -> dict[str, Json]:
        self._save_scheduled = False
        self._unsaved = False
        self._handed_over = True
        return self.export()

    async def close(self) -> None:
        """Save what is left and write nothing afterwards.

        A delayed save can still be on its way to the disk. The store orders
        its saves, so one more waits for it, and a removal or a new start
        that follows finds the file as it stays.
        """
        self._closed = True
        if self._store is not None and (self._unsaved or self._handed_over):
            await self._store.async_save(self._data_to_save())

    @staticmethod
    async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
        """Delete the stored logs of a removed config entry."""
        await _store(hass, entry_id).async_remove()


async def log_quirk_write(
    log: TrvWriteLog,
    channel: LoggedChannel,
    value: LoggedValue,
    write: Awaitable[bool],
    *,
    deadline_seconds: float | None = None,
    declined_is_failure: bool = False,
) -> bool:
    """Await a model quirk's own write and log it under ``channel``.

    A quirk that answers ``False`` wrote nothing, or leaves the write to the
    adapter, which logs it itself; neither gets an entry.

    Parameters
    ----------
    log : TrvWriteLog
        The write log of the TRV.
    channel : LoggedChannel
        The channel the write belongs to.
    value : LoggedValue
        The value the quirk was asked to write.
    write : Awaitable[bool]
        The quirk's write.
    deadline_seconds : float | None
        Seconds after which the write is cancelled and raises
        ``TimeoutError``; None leaves it unbounded.
    declined_is_failure : bool
        Whether ``False`` means the device did not take the value, for a
        write no adapter takes over.

    Returns
    -------
    bool
        What the quirk answered.
    """
    entry = log.begin(channel, value, dt_util.now())
    entry.attempts = 1
    try:
        async with asyncio.timeout(deadline_seconds):
            wrote = await write
    except Exception as err:
        log.finish(channel, entry, WriteEvent.FAILED, error=type(err).__name__)
        raise
    except BaseException:
        log.finish(channel, entry, WriteEvent.CANCELLED)
        raise
    if wrote is False and declined_is_failure:
        log.finish(channel, entry, WriteEvent.FAILED)
    elif wrote is False:
        log.discard(channel, entry)
    else:
        log.finish(channel, entry, WriteEvent.SENT)
    return wrote
