"""The standing night setback issue across a reload and a removal of the entry.

A reload after an options change unloads the entry. The user's choice to
ignore ``night_setback_detected`` lives on the issue in Home Assistant's
issue registry, so an unload that deletes the issue loses it, and the next
cycle raises a fresh one. The issue goes only with the thermostat.

As in ``test_night_setback_reporting.py``, the test sets the local wall clock
and the room-level no-heat anomaly; the region, the store and the repairs run
as in production.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta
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


@dataclass
class ReloadableRoom:
    """A thermostat entry the test can reload, with a wall clock and heat supply."""

    hass: HomeAssistant
    entry_id: str
    clock: _WallClock
    supply_missing: list[bool]

    @property
    def issue_id(self) -> str:
        return entry_issue_id(self.entry_id, "night_setback_detected")

    def issue(self) -> ir.IssueEntry | None:
        return ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)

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

    async def learn_the_window(self) -> None:
        """Pass nights 1 and 2 of room A, which learn the window 02:55 to 06:32."""
        for start, end in (
            (_at(1, 4, 2), _at(1, 6, 32)),
            (_at(2, 2, 55), _at(2, 6, 10)),
        ):
            await self.at(start, supply_missing=True)
            await self.at(end, supply_missing=False)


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
async def test_an_ignored_night_setback_issue_stays_ignored_across_a_reload(
    room: ReloadableRoom,
):
    await room.learn_the_window()
    ir.async_ignore_issue(room.hass, DOMAIN, room.issue_id, True)
    ignored = room.issue()
    assert ignored is not None
    assert ignored.dismissed_version is not None

    assert await room.hass.config_entries.async_reload(room.entry_id)
    await room.hass.async_block_till_done()
    await room.at(_at(3, 12, 0), supply_missing=False)

    issue = room.issue()
    assert issue is not None
    assert issue.dismissed_version == ignored.dismissed_version
    assert issue.created == ignored.created
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["start"] == "02:55"


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
async def test_removing_the_thermostat_withdraws_the_night_setback_issue(
    room: ReloadableRoom,
):
    await room.learn_the_window()
    assert room.issue() is not None

    assert (await room.hass.config_entries.async_remove(room.entry_id))[
        "require_restart"
    ] is False
    await room.hass.async_block_till_done()

    assert room.issue() is None
