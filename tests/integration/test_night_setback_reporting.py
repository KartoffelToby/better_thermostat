"""The learned night setback, as a user of a real Home Assistant sees it.

The thermostat runs in a real Home Assistant with its sensors, repair
issues and logbook. Two things are put in by the test: the local wall clock
of the thermostat, so the nights of room A in ``evidence.md`` pass in test
time, and the room-level no-heat anomaly, whose detection needs hours of a
cold room and is tested at the kernel. Everything between the anomaly and
what the user sees runs as in production: the night setback region, the
repairs, the sensor and the binary sensor.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import override
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core import decide as decide_module
from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.utils.clock import SystemClock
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

BERLIN = ZoneInfo("Europe/Berlin")
SUPPLY_MISSING = FaultSlot(phase=FaultPhase.ACTIVE, since=0.0, active_since=0.0)


def _at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2030, 12, day, hour, minute, tzinfo=BERLIN)


class _WallClock(SystemClock):
    """The system clock, with a local wall clock the test sets."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    @override
    def now(self) -> datetime:
        """Return the wall clock the test set."""
        return self.moment


@dataclass
class Room:
    """A running thermostat whose wall clock and heat supply the test sets."""

    hass: HomeAssistant
    bt: BetterThermostat
    entry_id: str
    clock: _WallClock
    supply_missing: list[bool]
    logbook: list[str] = field(default_factory=list)

    def entity_id(self, domain: str, key: str) -> str:
        return next(
            reg.entity_id
            for reg in er.async_entries_for_config_entry(
                er.async_get(self.hass), self.entry_id
            )
            if reg.domain == domain and reg.translation_key == key
        )

    def state(self, domain: str, key: str):
        state = self.hass.states.get(self.entity_id(domain, key))
        assert state is not None
        return state

    def issue(self, key: str) -> ir.IssueEntry | None:
        issue = ir.async_get(self.hass).async_get_issue(
            DOMAIN, entry_issue_id(self.entry_id, key)
        )
        return issue if issue is not None and issue.active else None

    async def at(self, moment: datetime, *, supply_missing: bool) -> None:
        """Run one control cycle at the local ``moment``."""
        self.clock.moment = moment
        self.supply_missing[0] = supply_missing
        request_control_cycle(self.bt)
        assert await wait_for(
            self.hass, lambda: self._last_cycle_at() == moment.isoformat()
        )
        await self.hass.async_block_till_done()

    def _last_cycle_at(self) -> object:
        snapshot = self.bt.flight_recorder.export()[-1]["snapshot"]
        return snapshot.get("now") if isinstance(snapshot, dict) else None

    async def episode(self, start: datetime, end: datetime) -> None:
        """Let the heat supply miss from ``start`` to ``end``."""
        await self.at(start, supply_missing=True)
        await self.at(end, supply_missing=False)

    def failure_entries(self) -> list[str]:
        return [
            message
            for message in self.logbook
            if "heating supply failure" in message and "resolved" not in message
        ]


def _forced_anomaly_step(
    supply_missing: list[bool], real_step: Callable[..., AnomalyState]
) -> Callable[..., AnomalyState]:
    def step(previous: AnomalyState, *args: object, **kwargs: object) -> AnomalyState:
        stepped = real_step(previous, *args, **kwargs)
        return replace(
            stepped,
            no_heat_delivery=SUPPLY_MISSING if supply_missing[0] else FaultSlot(),
        )

    return step


@pytest.fixture
async def room(hass: HomeAssistant, fake_trv) -> AsyncIterator[Room]:
    """Return a room whose two first nights of room A have not passed yet."""
    supply_missing = [False]
    with patch.object(
        decide_module,
        "anomaly_step",
        new=_forced_anomaly_step(supply_missing, decide_module.anomaly_step),
    ):
        set_room_sensor(hass, 19.0)
        entry = make_entry(fake_trv.profile)
        await setup_entry(hass, entry)
        bt = await wait_for_startup(hass, entry)
        clock = _WallClock(_at(1, 0, 0))
        bt.clock = clock
        room = Room(hass, bt, entry.entry_id, clock, supply_missing)

        def _logged(event: Event) -> None:
            room.logbook.append(str(event.data["message"]))

        hass.bus.async_listen("logbook_entry", _logged)
        await room.at(_at(1, 0, 0), supply_missing=False)
        yield room


async def _two_nights(room: Room) -> None:
    """Pass nights 1 and 2 of room A, which learn the window 02:55 to 06:32."""
    await room.episode(_at(1, 4, 2), _at(1, 6, 32))
    await room.episode(_at(2, 2, 55), _at(2, 6, 10))


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
async def test_two_nights_learn_the_window_and_raise_the_issue_once(room: Room):
    await room.at(_at(1, 4, 2), supply_missing=True)
    assert room.issue("heating_supply_failure") is not None
    assert len(room.failure_entries()) == 1
    assert room.state("sensor", "heat_supply").state == "failure"
    await room.at(_at(1, 6, 32), supply_missing=False)
    assert room.state("sensor", "heat_supply").state == "normal"
    assert room.issue("night_setback_detected") is None

    await room.episode(_at(2, 2, 55), _at(2, 6, 10))

    issue = room.issue("night_setback_detected")
    assert issue is not None
    assert issue.translation_placeholders == {
        "name": room.bt.device_name,
        "start": "02:55",
        "end": "06:32",
    }
    assert room.state("sensor", "heat_supply").attributes["setback_start"] == "02:55"
    assert room.state("sensor", "heat_supply").attributes["setback_end"] == "06:32"
    created = issue.created

    await room.episode(_at(3, 3, 0), _at(3, 6, 10))

    confirmed = room.issue("night_setback_detected")
    assert confirmed is not None
    assert confirmed.created == created


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
async def test_an_explained_episode_is_reported_as_the_night_setback_only(room: Room):
    await _two_nights(room)
    reported = len(room.failure_entries())

    await room.at(_at(3, 2, 17), supply_missing=True)
    assert room.state("sensor", "heat_supply").state == "failure"
    assert room.issue("heating_supply_failure") is not None

    await room.at(_at(3, 3, 0), supply_missing=True)
    assert room.state("sensor", "heat_supply").state == "night_setback"
    assert room.issue("heating_supply_failure") is None
    assert room.state("binary_sensor", "no_heat_delivery").state == STATE_ON

    await room.at(_at(3, 7, 31), supply_missing=True)
    assert room.state("sensor", "heat_supply").state == "night_setback"
    assert room.issue("heating_supply_failure") is None
    assert len(room.failure_entries()) == reported + 1

    await room.at(_at(3, 7, 33), supply_missing=True)
    assert room.state("sensor", "heat_supply").state == "failure"
    assert room.issue("heating_supply_failure") is not None
    assert len(room.failure_entries()) == reported + 2


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
async def test_an_episode_inside_the_window_raises_no_failure(room: Room):
    await _two_nights(room)
    reported = len(room.failure_entries())

    await room.at(_at(3, 3, 0), supply_missing=True)

    assert room.state("sensor", "heat_supply").state == "night_setback"
    assert room.state("binary_sensor", "no_heat_delivery").state == STATE_ON
    assert room.issue("heating_supply_failure") is None
    assert len(room.failure_entries()) == reported


@pytest.mark.parametrize("fake_trv", [GENERIC_HEAT_TRV], indirect=True)
async def test_the_sensor_stands_with_the_device_and_follows_the_switch(room: Room):
    sensor = er.async_get(room.hass).async_get(room.entity_id("sensor", "heat_supply"))
    assert sensor is not None
    assert sensor.entity_category is None
    assert sensor.disabled_by is None
    await _two_nights(room)
    assert room.issue("night_setback_detected") is not None
    switch = room.entity_id("switch", "anomaly_detection")

    await room.hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch}, blocking=True
    )
    await room.hass.async_block_till_done()

    assert room.state("sensor", "heat_supply").state == STATE_UNAVAILABLE
    assert room.issue("night_setback_detected") is None
    assert not room.bt.state_mgr.night_setback.learned

    await room.hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    await room.at(_at(3, 3, 0), supply_missing=False)

    shown = room.state("sensor", "heat_supply")
    assert shown.state == "normal"
    assert "setback_start" not in shown.attributes
    assert room.issue("night_setback_detected") is None
    assert room.state("binary_sensor", "no_heat_delivery").state == STATE_OFF
