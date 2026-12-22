"""The write logs of a room are kept across restarts, apart from learned state."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.core.recorder import Json
from custom_components.better_thermostat.core.write_log import (
    ENTRIES_PER_CHANNEL,
    TrvWriteLog,
    WriteEvent,
)
from custom_components.better_thermostat.utils.write_log import (
    SAVE_DELAY_SECONDS,
    RoomWriteLogs,
    log_quirk_write,
)

TRV = "climate.trv"
KEY = "better_thermostat_write_log_entry"


def _write(logs: RoomWriteLogs, value: float, entity_id: str = TRV) -> None:
    log = logs.log_of(entity_id)
    log.finish(
        "temperature", log.begin("temperature", value, dt_util.now()), WriteEvent.SENT
    )


def _values(logs: RoomWriteLogs, entity_id: str = TRV) -> list[Json]:
    exported = logs.log_of(entity_id).export()
    if not exported:
        return []
    channel = exported["temperature"]
    assert isinstance(channel, dict)
    entries = channel["entries"]
    assert isinstance(entries, list)
    return [entry["value"] for entry in entries if isinstance(entry, dict)]


async def _loaded(hass, *entity_ids: str) -> RoomWriteLogs:
    logs = RoomWriteLogs()
    for entity_id in entity_ids or (TRV,):
        logs.log_of(entity_id)
    await logs.load(hass, "entry")
    return logs


async def test_a_closed_log_is_read_by_the_next_start(hass, hass_storage):
    logs = await _loaded(hass)
    _write(logs, 21.0)
    await logs.close()
    assert _values(await _loaded(hass)) == [21.0]


async def test_the_run_up_of_a_burst_is_stored(hass, hass_storage):
    logs = await _loaded(hass)
    for value in range(ENTRIES_PER_CHANNEL + 1):
        _write(logs, value)
    await logs.close()
    stored = hass_storage[KEY]["data"][TRV]["temperature"]
    assert [entry["value"] for entry in stored["pushed_out"]] == [0]
    assert "pushed_out" not in repr(logs.export())


async def test_a_running_log_is_saved_without_being_put_off(hass, hass_storage):
    """A TRV written every few minutes still gets its log on disk."""
    logs = await _loaded(hass)
    _write(logs, 21.0)
    half = timedelta(seconds=SAVE_DELAY_SECONDS / 2 + 1)
    with patch.object(
        Store, "async_delay_save", autospec=True, side_effect=Store.async_delay_save
    ) as asked:
        _write(logs, 22.0)
    asked.assert_not_called()
    async_fire_time_changed(hass, dt_util.utcnow() + 2 * half)
    await hass.async_block_till_done()
    assert KEY in hass_storage
    _write(logs, 23.0)
    await logs.close()
    assert _values(await _loaded(hass)) == [21.0, 22.0, 23.0]


async def test_a_log_nothing_was_written_to_is_not_saved(hass, hass_storage):
    await (await _loaded(hass)).close()
    assert KEY not in hass_storage


async def test_closing_waits_for_a_save_on_its_way_to_the_disk(hass, hass_storage):
    """Nothing lands after the unload, so a removed file stays removed."""
    logs = await _loaded(hass)
    _write(logs, 21.0)
    on_disk = asyncio.Event()
    write_data = Store._async_write_data

    async def _slow(store, data):
        if "data_func" in data:
            data["data"] = data.pop("data_func")()
        await on_disk.wait()
        await write_data(store, data)

    with patch.object(Store, "_async_write_data", autospec=True, side_effect=_slow):
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=SAVE_DELAY_SECONDS + 1)
        )
        await asyncio.sleep(0.01)
        closing = hass.async_create_task(logs.close())
        await asyncio.sleep(0.01)
        assert not closing.done()
        on_disk.set()
        await closing
    await RoomWriteLogs.async_remove_store(hass, "entry")
    await hass.async_block_till_done()
    assert KEY not in hass_storage


async def test_writes_before_the_load_are_saved_too(hass, hass_storage):
    logs = RoomWriteLogs()
    _write(logs, 21.0)
    await logs.load(hass, "entry")
    await logs.close()
    assert _values(await _loaded(hass)) == [21.0]


async def test_a_log_closed_while_it_loads_leaves_the_store_alone(hass, hass_storage):
    logs = await _loaded(hass)
    _write(logs, 21.0)
    await logs.close()
    late = RoomWriteLogs()
    late.log_of(TRV)
    await late.close()
    await late.load(hass, "entry")
    _write(late, 5.0)
    await late.close()
    assert _values(await _loaded(hass)) == [21.0]


async def test_the_log_of_a_trv_taken_out_of_the_room_is_dropped(hass, hass_storage):
    logs = await _loaded(hass, TRV, "climate.gone")
    _write(logs, 21.0)
    _write(logs, 5.0, "climate.gone")
    await logs.close()
    assert set((await _loaded(hass)).export()) == {TRV}


async def test_the_log_follows_a_renamed_trv(hass, hass_storage):
    logs = await _loaded(hass)
    _write(logs, 21.0)
    logs.move(TRV, "climate.renamed")
    logs.move("climate.unknown", "climate.other")
    await logs.close()
    assert _values(await _loaded(hass, "climate.renamed"), "climate.renamed") == [21.0]


@pytest.mark.parametrize(
    "error", [HomeAssistantError("newer"), KeyError("data"), TypeError("a list")]
)
async def test_an_unreadable_store_starts_the_log_empty(hass, hass_storage, error):
    with patch.object(Store, "async_load", side_effect=error):
        logs = await _loaded(hass)
    _write(logs, 21.0)
    assert _values(logs) == [21.0]
    await logs.close()


async def test_a_removed_entry_takes_its_log_along(hass, hass_storage):
    logs = await _loaded(hass)
    _write(logs, 21.0)
    await logs.close()
    await RoomWriteLogs.async_remove_store(hass, "entry")
    assert KEY not in hass_storage


class TestQuirkWrites:
    @staticmethod
    async def _answer(answer: bool) -> bool:
        return answer

    @staticmethod
    async def _raise(error: BaseException) -> bool:
        raise error

    @staticmethod
    async def _never() -> bool:
        await asyncio.Event().wait()
        return True

    async def test_a_quirk_that_wrote_gets_an_entry(self):
        log = TrvWriteLog()
        assert await log_quirk_write(log, "offset", 1.0, self._answer(True)) is True
        assert log.last_written("offset") == 1.0

    async def test_a_quirk_that_left_the_write_to_the_adapter_gets_none(self):
        log = TrvWriteLog()
        assert await log_quirk_write(log, "offset", 1.0, self._answer(False)) is False
        assert log.export() == {}

    @pytest.mark.parametrize(
        ("error", "event"),
        [(OSError("host 10.0.0.1"), "failed"), (asyncio.CancelledError(), "cancelled")],
    )
    async def test_a_write_that_ends_early_is_logged_and_passed_on(self, error, event):
        log = TrvWriteLog()
        with pytest.raises(type(error)):
            await log_quirk_write(log, "offset", 1.0, self._raise(error))
        assert f"'event': '{event}'" in repr(log.export())
        assert "10.0.0.1" not in repr(log.export())

    async def test_a_write_past_its_deadline_failed(self):
        """A device that does not answer is told apart from a write BT dropped."""
        log = TrvWriteLog()
        with pytest.raises(TimeoutError):
            await log_quirk_write(
                log, "offset", 1.0, self._never(), deadline_seconds=0.0
            )
        assert "'event': 'failed'" in repr(log.export())
        assert "'error': 'TimeoutError'" in repr(log.export())
