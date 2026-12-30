"""A boost keeps its end, and the preset it returns to, over a restart."""

from dataclasses import replace
from datetime import datetime, timedelta
import logging

from homeassistant.components.climate import HVACMode
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import mock_restore_cache

from .boost_room import (
    BOOST_TARGET,
    ECO_TARGET,
    TimeMachine,
    boost_entry,
    boost_room,
    select_preset,
    shown,
)
from .conftest import (
    BT_ENTITY,
    DOMAIN,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV, VALVE_TRV


async def _boost_over_eco(hass, *, minutes=60, room_celsius=18.0):
    bt, device, entry = await boost_room(
        hass, minutes=minutes, room_celsius=room_celsius
    )
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert await writes_confirmed(hass, bt)
    return device, entry, time_machine


async def test_a_restart_changes_neither_the_end_nor_the_preset(hass):
    """Half an hour into an hour of boost, a restart leaves half an hour."""
    _, entry, time_machine = await _boost_over_eco(hass)
    ends_at = hass.states.get(BT_ENTITY).attributes["boost_ends_at"]
    await time_machine.let_pass(minutes=20)

    await time_machine.restart(entry, minutes_down=10)

    assert shown(hass) == ("boost", BOOST_TARGET)
    assert hass.states.get(BT_ENTITY).attributes["boost_ends_at"] == ends_at
    await time_machine.let_pass(minutes=29)
    assert shown(hass) == ("boost", BOOST_TARGET)
    await time_machine.let_pass(minutes=1)
    assert shown(hass) == ("eco", ECO_TARGET)


async def test_a_room_that_warmed_up_during_the_restart_ends_the_boost(hass):
    """The room was below the target before the restart, so 24 °C is reached."""
    _, entry, time_machine = await _boost_over_eco(hass)
    await time_machine.let_pass(minutes=5)
    set_room_sensor(hass, 24.2)

    await time_machine.restart(entry, minutes_down=5)

    assert shown(hass) == ("eco", ECO_TARGET)


async def test_a_boost_without_a_duration_stays_over_the_restart(hass):
    """With a duration of 0 only the user ends the boost."""
    _, entry, time_machine = await _boost_over_eco(hass, minutes=0)

    await time_machine.restart(entry, minutes_down=600)
    await time_machine.let_pass(minutes=600)

    assert shown(hass) == ("boost", BOOST_TARGET)


def _saved_boost(mode=HVACMode.HEAT, **attributes) -> State:
    """Return the state a thermostat in Boost left behind.

    Home Assistant writes the attributes of a climate entity in the names
    below; 20.5 is the target the user had before the boost.
    """
    return State(
        BT_ENTITY,
        mode,
        {
            "temperature": BOOST_TARGET,
            "preset_mode": "boost",
            "current_temperature": 18.0,
            "preset_temperature": 20.5,
        }
        | attributes,
    )


async def _restored(hass, saved: State, devices=GENERIC_HEAT_TRV):
    """Start a thermostat with 60 minutes of boost from the ``saved`` state."""
    mock_restore_cache(hass, (saved,))
    (device,) = await build_devices(hass, devices)
    set_room_sensor(hass, 18.0)
    entry = boost_entry(devices)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return bt, device


@pytest.mark.parametrize("profile", [GENERIC_HEAT_TRV, VALVE_TRV], ids=lambda p: p.name)
async def test_a_boost_that_ended_during_the_downtime_is_over(hass, profile):
    """The room comes back in the preset before the boost, and so do its TRVs."""
    hour_and_a_half_ago = dt_util.utcnow() - timedelta(minutes=90)

    bt, device = await _restored(
        hass,
        _saved_boost(
            boost_started_at=hour_and_a_half_ago.isoformat(), boost_preset_before="away"
        ),
        profile,
    )

    assert shown(hass)[0] == "away"
    assert [
        call
        for call in device.set_temperature_calls
        if not isinstance(call, float) or call > 20.0
    ] == []
    if device.valve_number is not None:
        assert all(value == 0 for value in device.valve_number.set_value_calls)
    change = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{bt.unique_id}_mode_change"
    )
    assert change is not None
    assert hass.states.get(change).state == "boost_ended"


async def test_a_boost_saved_by_an_earlier_version_counts_from_the_startup(hass):
    """Without a saved start the hour begins anew, and none is the way back."""
    bt, _ = await _restored(hass, _saved_boost())
    time_machine = TimeMachine(hass, bt)

    await time_machine.let_pass(minutes=58)
    assert shown(hass) == ("boost", BOOST_TARGET)
    await time_machine.let_pass(minutes=3)

    assert shown(hass) == ("none", 20.5)


@pytest.mark.parametrize(
    "saved_start",
    ["2999-01-01T00:00:00+00:00", "yesterday", "2026-01-01T00:00:00", 17, None],
    ids=["future", "text", "no_time_zone", "number", "none"],
)
@pytest.mark.parametrize("saved_preset", ["comfort", "boost", "nonsense", 3], ids=str)
async def test_unusable_saved_values_are_ignored(
    hass, caplog, saved_start, saved_preset
):
    """The boost counts from the startup and returns to none, without an error."""
    with caplog.at_level(logging.WARNING, logger="custom_components.better_thermostat"):
        caplog.clear()
        before = dt_util.utcnow()
        await _restored(
            hass,
            _saved_boost(
                boost_started_at=saved_start,
                boost_preset_before=saved_preset,
                boost_was_below_target="maybe",
            ),
        )
        attributes = hass.states.get(BT_ENTITY).attributes
        assert attributes["preset_mode"] == "boost"
        assert attributes["boost_preset_before"] == "none"
        ends_at = datetime.fromisoformat(attributes["boost_ends_at"])
        assert before <= ends_at - timedelta(minutes=60) <= dt_util.utcnow()
        assert [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.ERROR
        ] == []


async def test_the_end_after_a_restart_leaves_an_off_room_off(hass):
    """A room restored in Boost and off at the head's minimum is not switched on.

    A preset the user selects heats such a room again, because the setpoint is
    the only word a head without an off mode has. The end of a boost is not
    the user's word.
    """
    head = replace(
        GENERIC_HEAT_TRV,
        name="head_without_off",
        hvac_modes=(HVACMode.HEAT,),
        target_temperature=5.0,
    )
    bt, device = await _restored(
        hass,
        _saved_boost(
            HVACMode.OFF,
            boost_started_at=dt_util.utcnow().isoformat(),
            boost_preset_before="eco",
            off_from_reported_minimum=5.0,
        ),
        head,
    )
    assert bt.off_from_reported_minimum == 5.0
    time_machine = TimeMachine(hass, bt)

    await time_machine.let_pass(minutes=61)

    assert shown(hass)[0] == "eco"
    assert bt.bt_hvac_mode == HVACMode.OFF
    assert device.native_target_temperature == 5.0
