"""A boost ends as soon as the room is warm, long before its time is up."""

from datetime import timedelta
from unittest.mock import patch

from .boost_room import (
    BOOST_TARGET,
    ECO_TARGET,
    TimeMachine,
    boost_room,
    select_preset,
    setpoint_of,
    shown,
)
from .conftest import WRITE_BUDGET, set_room_sensor, wait_for, writes_confirmed


async def _room_reads(hass, bt, celsius: float) -> None:
    """Let the room sensor report ``celsius`` a minute later, without a tick."""
    bt.clock.advance(60)
    # The reading before is an hour old, so this one is no flicker.
    bt.last_external_sensor_change -= timedelta(hours=1)
    with patch(WRITE_BUDGET, 0.0):
        set_room_sensor(hass, celsius)
        assert await wait_for(hass, lambda: bt.room_temperature == celsius)
        assert await writes_confirmed(hass, bt)


async def _boost_over_eco(hass, *, room_celsius=20.5, minutes=600):
    bt, device, entry = await boost_room(
        hass, room_celsius=room_celsius, minutes=minutes
    )
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert await writes_confirmed(hass, bt)
    return bt, device, time_machine


async def test_the_first_warm_reading_ends_the_boost(hass):
    """The reading that reaches the target does it, without waiting for a tick."""
    bt, device, _ = await _boost_over_eco(hass)
    boosted = setpoint_of(device)

    await _room_reads(hass, bt, 23.5)
    assert shown(hass) == ("boost", BOOST_TARGET)

    await _room_reads(hass, bt, 24.0)
    assert shown(hass) == ("eco", ECO_TARGET)
    assert await wait_for(hass, lambda: setpoint_of(device) < boosted)


async def test_a_boost_in_a_warm_room_lasts_its_time(hass):
    """Boost selected at 24.5 °C stays until its duration has passed."""
    bt, _, time_machine = await _boost_over_eco(hass, room_celsius=24.5, minutes=60)

    await time_machine.let_pass(minutes=50)
    assert shown(hass) == ("boost", BOOST_TARGET)
    await _room_reads(hass, bt, 25.0)
    assert shown(hass) == ("boost", BOOST_TARGET)

    await time_machine.let_pass(minutes=11)
    assert shown(hass) == ("eco", ECO_TARGET)


async def test_a_raised_boost_temperature_is_the_one_to_reach(hass):
    """The target the room has to reach follows the number of the preset."""
    bt, _, _ = await _boost_over_eco(hass)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bt_test_boost", "value": 25.0},
        blocking=True,
    )
    assert shown(hass) == ("boost", 25.0)

    await _room_reads(hass, bt, 24.5)
    assert shown(hass) == ("boost", 25.0)

    await _room_reads(hass, bt, 25.0)
    assert shown(hass) == ("eco", ECO_TARGET)


async def test_a_duration_of_zero_holds_the_boost_in_a_warm_room(hass):
    """A user who ends the boosts by hand keeps the warm room."""
    bt, _, time_machine = await _boost_over_eco(hass, minutes=0)

    await _room_reads(hass, bt, 24.5)
    await time_machine.let_pass(minutes=5)

    assert shown(hass) == ("boost", BOOST_TARGET)
