"""The thermostat learns when somebody returns, once the user wants that."""

from datetime import datetime, timedelta
import logging

from homeassistant.helpers.json import json_dumps
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.core.expected_return import AbsenceSample
from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import DOMAIN
from .presence_room import ANNA, MOTION, presence_room

LEFT_AT = datetime(2026, 3, 2, 8, 0)


async def _switch(hass, room, position):
    await hass.services.async_call(
        "switch",
        f"turn_{position}",
        {"entity_id": room.entity("switch", "learn_return_times")},
        blocking=True,
    )
    await room.settle()


async def _absence(room, *, day: int, hours: float) -> None:
    """Leave on the given day of March at eight and stay away for ``hours``."""
    left = (LEFT_AT + timedelta(days=day)).replace(
        tzinfo=dt_util.get_default_time_zone()
    )
    room.set_time(left)
    await room.leave()
    room.set_time(left + timedelta(hours=hours))
    await room.come_home()


async def _learned_room(hass, **options):
    room = await presence_room(hass, **options)
    await _switch(hass, room, "on")
    for week in range(3):
        await _absence(room, day=7 * week, hours=9)
    return room


async def test_the_expected_return_shows_during_an_absence(hass):
    room = await _learned_room(hass)
    assert room.state_of("sensor", "expected_return") == "unknown"
    left = datetime(2026, 3, 23, 8, 30, tzinfo=dt_util.get_default_time_zone())
    room.set_time(left)

    await room.leave()

    shown = dt_util.parse_datetime(room.state_of("sensor", "expected_return"))
    assert shown == left.replace(hour=17, minute=0)
    await room.come_home()
    assert room.state_of("sensor", "expected_return") == "unknown"


async def test_nothing_is_recorded_until_the_user_wants_it(hass, hass_storage):
    room = await presence_room(hass)
    assert room.state_of("switch", "learn_return_times") == "off"

    for week in range(4):
        await _absence(room, day=7 * week, hours=9)
    await room.leave()

    assert room.bt.absence.samples == ()
    assert room.state_of("sensor", "expected_return") == "unknown"
    await room.restart()
    stored = hass_storage[f"{DOMAIN}_{room.entry.entry_id}_state"]["data"]
    assert stored["presence"]["samples"] == []


async def test_switched_off_the_thermostat_expects_nobody_and_forgets_nothing(hass):
    room = await _learned_room(hass)
    await _switch(hass, room, "off")
    await _absence(room, day=21, hours=9)
    room.set_time(room.clock.now() + timedelta(days=6, hours=15))
    await room.leave()
    assert room.state_of("sensor", "expected_return") == "unknown"
    assert len(room.bt.absence.samples) == 3

    await _switch(hass, room, "on")

    assert room.state_of("sensor", "expected_return") != "unknown"


@pytest.mark.parametrize("position", ["on", "off"])
async def test_the_switch_keeps_its_position(hass, position):
    room = await presence_room(hass)
    await _switch(hass, room, "on")
    await _switch(hass, room, position)

    await room.restart()

    assert room.state_of("switch", "learn_return_times") == position


async def test_the_samples_survive_a_restart(hass):
    room = await _learned_room(hass)
    room.set_time(datetime(2026, 3, 23, 8, 0, tzinfo=dt_util.get_default_time_zone()))
    await room.leave()
    expected = room.state_of("sensor", "expected_return")

    await room.restart(minutes_down=30)

    assert room.bt.absence.samples == tuple(
        AbsenceSample(LEFT_AT + timedelta(days=7 * week), 540) for week in range(3)
    )
    assert room.state_of("sensor", "expected_return") == expected


async def test_a_return_during_the_downtime_is_no_sample(hass):
    """Nobody saw when it was."""
    room = await _learned_room(hass)
    await room.leave()

    await room.restart(
        minutes_down=300, before_start=lambda: hass.states.async_set(ANNA, "home")
    )

    assert room.phase == "present"
    assert len(room.bt.absence.samples) == 3


async def test_a_malformed_store_is_ignored(hass, hass_storage):
    room = await _learned_room(hass)

    def _damage():
        store = hass_storage[f"{DOMAIN}_{room.entry.entry_id}_state"]["data"]
        good = store["presence"]["samples"][0]
        store["presence"]["samples"] = [
            good,
            None,
            "monday",
            {"began_at": good["began_at"]},
            good | {"began_at": "monday"},
            good | {"began_at": "2026-03-02T08:00:00+00:00"},
            good | {"minutes": "long"},
            good | {"minutes": None},
            good | {"minutes": -5},
            good | {"minutes": 1e9},
        ]

    await room.restart(before_start=_damage)

    assert room.bt.absence.samples == (AbsenceSample(LEFT_AT, 540),)


async def test_the_entities_of_learning_come_with_a_source(hass):
    with_source = await presence_room(hass, persons=(), sensors=(MOTION,))

    assert with_source.entity("switch", "learn_return_times") is not None
    assert with_source.entity("sensor", "expected_return") is not None


async def test_no_source_means_no_learning(hass):
    room = await presence_room(hass, persons=())

    assert room.entity("switch", "learn_return_times") is None
    assert room.entity("sensor", "expected_return") is None


def _traces_of(sample: AbsenceSample) -> tuple[str, ...]:
    """Return what a text holds in which ``sample`` is written out."""
    return sample.began_at.strftime("%Y-%m-%d"), f"{sample.minutes}"


async def test_no_learned_sample_leaves_the_store(hass, hass_storage, caplog):
    """The download counts the past absences and tells nothing else of them.

    The clock never shows the days of the samples, and no other number is as
    long as they were. So each trace of one, in any part of the download, the
    attributes or the log, comes from a sample.
    """
    caplog.set_level(logging.DEBUG, logger="custom_components.better_thermostat")
    room = await _learned_room(hass)
    samples = tuple(
        AbsenceSample(LEFT_AT - timedelta(days=7 * week), 543.21 + week)
        for week in (3, 2, 1)
    )
    room.bt.absence.samples = samples
    room.set_time(datetime(2026, 3, 2, 8, 0, tzinfo=dt_util.get_default_time_zone()))
    caplog.clear()
    await room.leave()
    assert room.state_of("sensor", "expected_return") != "unknown"
    await room.let_pass(minutes=20)

    download = await async_get_config_entry_diagnostics(hass, room.entry)
    published = {
        "download": json_dumps(download),
        "attributes": json_dumps(
            {state.entity_id: state.attributes for state in hass.states.async_all()}
        ),
        "log": " ".join(record.getMessage() for record in caplog.records),
    }
    await room.restart()
    published["store"] = json_dumps(
        hass_storage[f"{DOMAIN}_{room.entry.entry_id}_state"]["data"]
    )

    assert download["learned_absences"] == 3
    assert {
        name
        for name, text in published.items()
        for sample in samples
        for trace in _traces_of(sample)
        if trace in text
    } == {"store"}
