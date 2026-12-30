"""The end of a boost is paced and judged like any change of BT's own.

A user who changes the target expects the TRV to follow soon, so that write
skips the long interval of a HomematicIP TRV. Nobody waits for the end of a
boost, and it does not spend that exemption.
"""

from unittest.mock import patch

from homeassistant.core import Context
import pytest

from custom_components.better_thermostat.utils.controlling import (
    HOMEMATICIP_MIN_WRITE_INTERVAL_S,
    SUPERSEDED_SETPOINT_ECHO_SECONDS,
)

from .boost_room import (
    TimeMachine,
    boost_entry,
    boost_room,
    select_preset,
    setpoint_of,
    shown,
)
from .conftest import (
    WRITE_BUDGET,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV


async def test_only_the_users_selection_counts_as_the_users(hass):
    """The moment of the last user change stays the press on Boost."""
    bt, device, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    pressed_at = time_machine.clock.monotonic()
    assert bt.last_user_change_monotonic == pressed_at
    boosted = setpoint_of(device)

    await time_machine.let_pass(minutes=61)

    assert shown(hass)[0] == "eco"
    assert bt.last_user_change_monotonic == pressed_at
    assert await wait_for(hass, lambda: setpoint_of(device) < boosted)


@pytest.mark.parametrize("left_by", ["end", "user"])
async def test_a_homematicip_trv_waits_out_its_interval_after_the_end(hass, left_by):
    """Five minutes of boost end inside the interval of ten, which stands.

    The TRV gets the target once the interval is over. A user who leaves the
    boost at the same moment has the TRV follow at once.
    """
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 18.0)
    entry = boost_entry(minutes=5 if left_by == "end" else 60)
    entry.data["thermostat"][0]["advanced"]["homematicip"] = True
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    time_machine = TimeMachine(hass, bt)
    await time_machine.let_pass(minutes=20)
    await select_preset(hass, "boost")
    assert await writes_confirmed(hass, bt)
    boosted = setpoint_of(device)

    await time_machine.let_pass(minutes=5)
    if left_by == "user":
        await select_preset(hass, "none")
        assert await writes_confirmed(hass, bt)
    assert shown(hass)[0] == "none"
    assert (setpoint_of(device) == boosted) == (left_by == "end")

    await time_machine.let_pass(minutes=HOMEMATICIP_MIN_WRITE_INTERVAL_S / 60)
    assert await wait_for(hass, lambda: setpoint_of(device) < boosted)
    assert shown(hass)[0] == "none"


@pytest.mark.parametrize("left_by", ["end", "user"])
@pytest.mark.parametrize(
    ("late_by_seconds", "is_a_turn"),
    [
        (2, False),
        (SUPERSEDED_SETPOINT_ECHO_SECONDS - 2, False),
        (SUPERSEDED_SETPOINT_ECHO_SECONDS + 2, True),
    ],
)
async def test_a_late_report_of_the_boost_is_judged_alike(
    hass, left_by, late_by_seconds, is_a_turn
):
    """A TRV repeats the boost setpoint after the boost was left.

    Within the echo window that is the TRV being late, and after it a turn,
    whoever left the boost.
    """
    bt, device, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert await writes_confirmed(hass, bt)
    boosted = setpoint_of(device)
    if left_by == "end":
        await time_machine.let_pass(minutes=61)
    else:
        await time_machine.let_pass(minutes=30)
        await select_preset(hass, "eco")
    assert await writes_confirmed(hass, bt)
    assert shown(hass)[0] == "eco"

    time_machine.clock.advance(late_by_seconds)
    with patch(WRITE_BUDGET, 0.0):
        device._attr_native_target_temperature = boosted
        device.async_set_context(Context())
        device.async_write_ha_state()
        await hass.async_block_till_done()
        assert await writes_confirmed(hass, bt)

    assert shown(hass)[0] == ("none" if is_a_turn else "eco")
