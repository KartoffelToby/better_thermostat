"""An absence, and what it returns to, survive a restart."""

from dataclasses import replace
import logging

from homeassistant.components.climate import HVACMode
from homeassistant.core import State
import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from .conftest import (
    BT_ENTITY,
    DOMAIN,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, SEPARATE_COOLER
from .presence_room import (
    ANNA,
    AWAY_TARGET,
    BEN,
    COMFORT_TARGET,
    ECO_TARGET,
    MOTION,
    Room,
    automation_call,
    presence_entry,
    presence_room,
)


@pytest.mark.parametrize("preset", ["comfort", "none"])
async def test_the_return_brings_the_setting_from_before_the_restart(hass, preset):
    room = await presence_room(hass)
    await room.call("set_temperature", temperature=20.5)
    await room.select(preset)
    before = room.shown
    await room.leave()

    await room.restart(minutes_down=30)
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")
    await room.let_pass(minutes=30)
    assert room.shown == ("away", AWAY_TARGET)

    await room.come_home()
    assert (room.shown, room.phase) == (before, "present")


async def test_the_targets_of_a_room_with_a_cooler_come_back(hass):
    room = await presence_room(
        hass, SEPARATE_COOLER, profiles=(SEPARATE_COOLER.trv, SEPARATE_COOLER.cooler)
    )
    await room.call("set_temperature", target_temp_low=14.0, target_temp_high=29.0)
    await room.leave()

    await room.restart()
    assert room.shown_range == ("away", 14.0, 29.0)

    await room.come_home()
    assert room.shown_range == ("none", 14.0, 29.0)


async def test_what_a_schedule_selected_meanwhile_survives(hass):
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave()
    await room.select("comfort", automation_call())

    await room.restart()
    await room.come_home()

    assert room.shown == ("comfort", COMFORT_TARGET)


@pytest.mark.parametrize("state", ["unknown", "unavailable", None])
async def test_a_person_nobody_has_heard_of_yet_changes_nothing(hass, state):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()

    def _forget():
        if state is None:
            hass.states.async_remove(ANNA)
        else:
            hass.states.async_set(ANNA, state)

    room.device.set_temperature_calls.clear()
    await room.restart(before_start=_forget)
    await room.let_pass(minutes=30)

    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")
    assert [c for c in room.device.set_temperature_calls if c != AWAY_TARGET] == []
    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_a_person_at_home_does_not_return_by_the_restart(hass):
    """Somebody is home, the room is empty, and the tracker is slow to start."""
    room = await presence_room(hass, persons=(ANNA,), sensors=(MOTION,))
    await room.select("comfort")
    await room.report(MOTION, "off")
    await room.let_pass(minutes=30)
    assert room.phase == "away"

    await room.restart(before_start=lambda: hass.states.async_set(ANNA, "unknown"))
    await room.report(ANNA, "home")

    assert room.phase == "away"


async def test_a_return_during_the_downtime_ends_the_absence_first(hass):
    """No TRV hears of the Away target after the restart."""
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()
    assert await wait_for(hass, lambda: room.setpoint == AWAY_TARGET)

    def _come_home():
        hass.states.async_set(ANNA, "home")
        room.device.set_temperature_calls.clear()

    await room.restart(minutes_down=60, before_start=_come_home)

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")
    assert set(room.device.set_temperature_calls) == {COMFORT_TARGET}
    assert room.state_of("sensor", "mode_change") == "return"


async def test_a_users_setting_still_holds(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()
    await room.select("eco")

    await room.restart()
    assert (room.shown, room.phase) == (("eco", ECO_TARGET), "away")
    await room.let_pass(minutes=30)
    await room.select("comfort", automation_call())
    assert room.shown == ("eco", ECO_TARGET)

    await room.come_home()
    assert room.shown == ("eco", ECO_TARGET)


async def test_a_delay_that_runs_goes_on(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave(minutes=6)

    await room.restart()
    await room.let_pass(minutes=3)
    assert room.phase == "present"
    await room.let_pass(minutes=1)

    assert room.phase == "away"


async def test_a_faster_automations_away_is_still_no_setting(hass):
    room = await presence_room(hass)
    await room.select("eco")
    await room.leave(minutes=5)
    await room.select("away", automation_call())

    await room.restart()
    await room.let_pass(minutes=5)
    assert room.phase == "away"
    await room.come_home()

    assert room.shown == ("eco", ECO_TARGET)


async def _save_options(hass, room, **changes):
    options = {**(room.entry.options or room.entry.data), **changes}
    options = {key: value for key, value in options.items() if value is not None}
    hass.config_entries.async_update_entry(room.entry, data={}, options=options)
    await hass.async_block_till_done()
    room.bt = await wait_for_startup(hass, room.entry)


async def test_taking_the_sources_out_brings_the_setting_back(hass):
    room = await presence_room(hass)
    await room.select("comfort")
    await room.leave()

    await _save_options(hass, room, persons=None)
    assert room.shown == ("comfort", COMFORT_TARGET)
    assert room.entity("sensor", "presence") is None

    await _save_options(hass, room, persons=[ANNA])
    assert room.shown == ("comfort", COMFORT_TARGET)


async def test_taking_one_absent_person_out_ends_the_absence_of_nobody(hass):
    room = await presence_room(hass, persons=(ANNA, BEN))
    await room.select("comfort")
    await room.report(ANNA, "not_home")
    await room.leave(BEN)

    await _save_options(hass, room, persons=[BEN])

    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")


async def test_a_trv_without_an_off_mode_stays_off_over_the_restart(hass):
    head = replace(
        GENERIC_HEAT_TRV, name="head_without_off", hvac_modes=(HVACMode.HEAT,)
    )
    room = await presence_room(hass, head, advanced={"no_off_system_mode": True})
    await room.select("comfort")
    await room.turn(5.0)
    assert room.bt.bt_hvac_mode == HVACMode.OFF
    await room.leave()

    await room.restart(before_start=lambda: hass.states.async_set(ANNA, "home"))

    assert room.phase == "present"
    assert (room.bt.bt_hvac_mode, room.setpoint) == (HVACMode.OFF, 5.0)


_ABSENCE = {
    "phase": "away",
    "held": False,
    "return_preset": "comfort",
    "replaced_preset": None,
}
_RUNNING = {
    "absence_ran": True,
    "started_at": "2026-01-05T08:00:00+00:00",
    "persons_gone_since": "2026-01-05T08:00:00+00:00",
    "room_empty_since": None,
    "person_returned_at": None,
    "answers": {ANNA: False},
}


async def _started_from(hass, hass_storage, *, extra, stored, person, preset="away"):
    """Start a thermostat from what a previous run left behind."""
    entry = presence_entry()
    saved = State(
        BT_ENTITY,
        HVACMode.HEAT,
        {
            "temperature": 16.0,
            "preset_mode": preset,
            "preset_temperature": 20.5,
            "current_temperature": 18.0,
        },
    )
    mock_restore_cache_with_extra_data(hass, ((saved, extra),))
    if stored is not None:
        key = f"{DOMAIN}_{entry.entry_id}_state"
        hass_storage[key] = {
            "version": 1,
            "minor_version": 1,
            "key": key,
            "data": {"version": 1, "presence": stored},
        }
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 18.0)
    hass.states.async_set(ANNA, person)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    room = Room(hass, bt, device, entry)
    await room.settle()
    return room


async def test_the_shape_of_the_saved_absence_is_read_back(hass, hass_storage):
    """The malformed values below differ from this one in one place each."""
    room = await _started_from(
        hass,
        hass_storage,
        extra={"absence": _ABSENCE},
        stored=_RUNNING,
        person="not_home",
    )
    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "away")
    await room.come_home()
    assert room.shown == ("comfort", COMFORT_TARGET)


@pytest.mark.parametrize(
    "absence",
    [
        {},
        _ABSENCE | {"phase": "elsewhere"},
        _ABSENCE | {"phase": 3},
        _ABSENCE | {"held": "maybe"},
        _ABSENCE | {"return_preset": "boost"},
        _ABSENCE | {"return_preset": "nonsense"},
        _ABSENCE | {"return_preset": ["comfort"]},
        _ABSENCE | {"replaced_preset": 7},
        "away",
        None,
    ],
    ids=str,
)
@pytest.mark.parametrize(
    "stored",
    [
        _RUNNING,
        _RUNNING | {"answers": [ANNA]},
        _RUNNING | {"answers": {ANNA: "gone"}},
        _RUNNING | {"started_at": "yesterday", "persons_gone_since": 12},
        _RUNNING | {"started_at": "2999-01-01T00:00:00+00:00"},
        _RUNNING | {"started_at": "2026-01-05T08:00:00"},
        "absent",
    ],
    ids=str,
)
async def test_malformed_values_hold_no_room_in_away(
    hass, hass_storage, caplog, absence, stored
):
    """Somebody is home, whatever the previous run saved."""
    with caplog.at_level(logging.ERROR):
        room = await _started_from(
            hass, hass_storage, extra={"absence": absence}, stored=stored, person="home"
        )

        if stored != "absent" or absence not in ({}, "away", None):
            assert room.shown[0] != "away"
        assert room.phase == "present"
        assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_a_lost_store_leaves_the_setting_to_return_to(hass, hass_storage):
    room = await _started_from(
        hass, hass_storage, extra={"absence": _ABSENCE}, stored=None, person="home"
    )

    assert (room.shown, room.phase) == (("comfort", COMFORT_TARGET), "present")


async def test_an_away_from_a_version_without_presence_is_the_users(hass, hass_storage):
    room = await _started_from(hass, hass_storage, extra={}, stored=None, person="home")

    assert (room.shown, room.phase) == (("away", AWAY_TARGET), "present")
