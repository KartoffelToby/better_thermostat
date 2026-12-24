"""A night setback of the boiler is no fault, so it never stands under Repairs.

Better Thermostat learns the hours, and the sensor "Heat supply" shows them.
An earlier version raised the repair issue ``night_setback_detected`` for
them, which Home Assistant keeps in its issue registry across restarts and
updates, also when the user ignored it. The setup of the entry deletes it.

As in ``test_night_setback_reporting.py``, the test sets the local wall clock
and the room-level no-heat anomaly; the region, the store, the repairs and the
sensor run as in production.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.core import decide as decide_module
from custom_components.better_thermostat.utils.helpers import entry_issue_id
from custom_components.better_thermostat.utils.scheduler import request_control_cycle

from .conftest import (
    DOMAIN,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV
from .test_night_setback_reporting import BERLIN, _forced_anomaly_step, _WallClock


def _at(day: int, hour: int, minute: int) -> datetime:
    """Return a local time on the ``day``-th of the last four days.

    The reloaded thermostat runs its first cycle on the real clock, so the
    nights lie in the last days: a window confirmed in the future, or more
    than 7 days before that cycle, is not kept.
    """
    first_day = dt_util.now().astimezone(BERLIN).date() - timedelta(days=4)
    return datetime.combine(
        first_day + timedelta(days=day - 1), time(hour, minute), tzinfo=BERLIN
    )


def _issues(hass: HomeAssistant) -> set[str]:
    """Return the ids of Better Thermostat's issues, inactive ones included."""
    return {
        issue_id for domain, issue_id in ir.async_get(hass).issues if domain == DOMAIN
    }


@dataclass
class ReloadableRoom:
    """A thermostat entry the test can reload, with a wall clock and heat supply."""

    hass: HomeAssistant
    entry_id: str
    clock: _WallClock
    supply_missing: list[bool]

    async def at(self, moment: datetime, *, supply_missing: bool) -> None:
        """Run one control cycle of the loaded thermostat at the local ``moment``."""
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        assert entry is not None
        bt = await wait_for_startup(self.hass, entry)
        bt.clock = self.clock
        self.clock.moment = moment
        self.supply_missing[0] = supply_missing
        request_control_cycle(bt)

        def _ran() -> bool:
            snapshot = bt.flight_recorder.export()[-1]["snapshot"]
            return isinstance(snapshot, dict) and snapshot.get("now") == (
                moment.isoformat()
            )

        assert await wait_for(self.hass, _ran)
        await self.hass.async_block_till_done()

    async def night(self, start: datetime, end: datetime) -> None:
        """Let the heat supply miss from ``start`` to ``end``."""
        await self.at(start, supply_missing=True)
        await self.at(end, supply_missing=False)

    def hours(self) -> tuple[object, object]:
        """Return the learned hours the sensor "Heat supply" shows."""
        state = next(
            state
            for state in self.hass.states.async_all("sensor")
            if state.entity_id.endswith("heat_supply")
        )
        return state.attributes.get("setback_start"), state.attributes.get(
            "setback_end"
        )


@pytest.fixture
async def room(hass: HomeAssistant, fake_trv) -> AsyncIterator[ReloadableRoom]:
    supply_missing = [False]
    with patch.object(
        decide_module,
        "anomaly_step",
        new=_forced_anomaly_step(supply_missing, decide_module.anomaly_step),
    ):
        set_room_sensor(hass, 19.0)
        entry = make_entry(fake_trv.profile)
        await setup_entry(hass, entry)
        room = ReloadableRoom(
            hass, entry.entry_id, _WallClock(_at(1, 0, 0)), supply_missing
        )
        await room.at(_at(1, 0, 0), supply_missing=False)
        yield room


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
async def test_a_night_setback_is_learned_and_kept_without_a_repair_issue(
    room: ReloadableRoom,
):
    """Learned, confirmed, widened and read back after a reload: Repairs stays empty."""
    await room.night(_at(1, 4, 2), _at(1, 6, 32))
    await room.night(_at(2, 2, 55), _at(2, 6, 10))
    assert room.hours() == ("02:55", "06:32")
    assert _issues(room.hass) == set()

    await room.night(_at(3, 3, 0), _at(3, 6, 10))
    assert room.hours() == ("02:55", "06:32")
    assert _issues(room.hass) == set()

    await room.night(_at(4, 2, 17), _at(4, 6, 10))
    assert room.hours() == ("02:17", "06:32")
    assert _issues(room.hass) == set()

    assert await room.hass.config_entries.async_reload(room.entry_id)
    await room.hass.async_block_till_done()
    await room.at(_at(4, 12, 0), supply_missing=False)

    assert room.hours() == ("02:17", "06:32")
    assert _issues(room.hass) == set()


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
@pytest.mark.parametrize(
    "dismissed_version", [None, "2026.12.3"], ids=["open", "ignored"]
)
async def test_setup_deletes_the_issue_an_earlier_version_left_behind(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_trv,
    dismissed_version: str | None,
):
    """The issue registry reads the stored issue at the start, before the entry sets up."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(fake_trv.profile)
    leftover = entry_issue_id(entry.entry_id, "night_setback_detected")
    of_another_entry = entry_issue_id("another_entry", "heating_supply_failure")
    hass_storage[ir.STORAGE_KEY] = {
        "version": ir.STORAGE_VERSION_MAJOR,
        "minor_version": ir.STORAGE_VERSION_MINOR,
        "key": ir.STORAGE_KEY,
        "data": {
            "issues": [
                {
                    "config_entry_id": None,
                    "config_subentry_id": None,
                    "created": "2026-12-19T06:10:00+00:00",
                    "dismissed_version": dismissed_version,
                    "domain": DOMAIN,
                    "is_persistent": False,
                    "issue_id": issue_id,
                }
                for issue_id in (leftover, of_another_entry)
            ]
        },
    }
    await ir.async_load(hass)
    assert _issues(hass) == {leftover, of_another_entry}

    await setup_entry(hass, entry)

    assert _issues(hass) == {of_another_entry}
