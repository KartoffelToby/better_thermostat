"""Only the room sensor can say that a boosted room is warm.

Without it the thermostat goes by the internal temperature of a TRV, which
sits on a hot radiator during a boost.
"""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import State
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import mock_restore_cache

from custom_components.better_thermostat.core.fsm.control_mode import ControlMode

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
    CRITICAL_GRACE,
    DEGRADED_GRACE,
    HUMIDITY_ID,
    OUTDOOR_ID,
    SENSOR_ID,
    WINDOW_ID,
    WRITE_BUDGET,
    build_devices,
    set_room_humidity,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV

HOT_TRV = 28.0


def _was_below_target(hass) -> bool:
    return hass.states.get(BT_ENTITY).attributes["boost_was_below_target"]


async def _restored_without_sensor(hass, *, trv_celsius, was_below_target):
    """Come back five minutes into a boost over eco, with the sensor missing."""
    mock_restore_cache(
        hass,
        (
            State(
                BT_ENTITY,
                "heat",
                {
                    "temperature": BOOST_TARGET,
                    "preset_mode": "boost",
                    "preset_temperature": 20.5,
                    "boost_started_at": (
                        dt_util.utcnow() - timedelta(minutes=5)
                    ).isoformat(),
                    "boost_preset_before": "eco",
                    "boost_was_below_target": was_below_target,
                },
            ),
        ),
    )
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    device._attr_native_current_temperature = trv_celsius
    device.async_write_ha_state()
    hass.states.async_set(SENSOR_ID, "unavailable")
    entry = boost_entry(minutes=60)
    with patch(CRITICAL_GRACE, timedelta(0)), patch(DEGRADED_GRACE, timedelta(0)):
        await setup_entry(hass, entry)
        bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    assert bt.kernel_state.control_mode.mode == ControlMode.SENSOR_FALLBACK
    assert bt.room_temperature == trv_celsius
    return bt


async def test_a_hot_trv_ends_no_boost_at_the_start(hass):
    """The boost goes on without the sensor and ends on time."""
    bt = await _restored_without_sensor(
        hass, trv_celsius=HOT_TRV, was_below_target=True
    )
    assert shown(hass) == ("boost", BOOST_TARGET)
    time_machine = TimeMachine(hass, bt)

    await time_machine.let_pass(minutes=50)
    assert shown(hass) == ("boost", BOOST_TARGET)

    await time_machine.let_pass(minutes=6)
    assert shown(hass) == ("eco", ECO_TARGET)


async def test_a_cold_trv_does_not_say_the_room_was_cold(hass):
    """A TRV below the target proves nothing about the room, selected or ticked."""
    bt = await _restored_without_sensor(hass, trv_celsius=19.0, was_below_target=False)
    time_machine = TimeMachine(hass, bt)
    await time_machine.let_pass(minutes=1)
    assert _was_below_target(hass) is False

    await select_preset(hass, "boost")

    assert _was_below_target(hass) is False


async def test_the_returning_sensor_ends_the_boost_again(hass):
    """Once the room is controlled on its sensor again, its warmth counts."""
    bt = await _restored_without_sensor(
        hass, trv_celsius=HOT_TRV, was_below_target=True
    )
    time_machine = TimeMachine(hass, bt)
    with patch(WRITE_BUDGET, 0.0):
        set_room_sensor(hass, 24.5)
        assert await wait_for(hass, lambda: bt.room_temperature == 24.5)

    for _ in range(8):
        await time_machine.let_pass(minutes=1)

    assert bt.kernel_state.control_mode.mode == ControlMode.OPTIMAL
    assert shown(hass) == ("eco", ECO_TARGET)


async def test_a_sensor_that_drops_out_ends_no_boost(hass):
    """The last reading grows old: a lower target does not make it warm."""
    bt, device, _ = await boost_room(hass, room_celsius=22.0, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    hass.states.async_set(SENSOR_ID, "unavailable")
    device._attr_native_current_temperature = HOT_TRV
    device.async_write_ha_state()
    for _ in range(4):
        await time_machine.let_pass(minutes=1)
    assert bt.kernel_state.control_mode.mode == ControlMode.SENSOR_FALLBACK

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bt_test_boost", "value": 21.0},
        blocking=True,
    )
    await time_machine.let_pass(minutes=1)
    assert shown(hass) == ("boost", 21.0)

    await time_machine.let_pass(minutes=60)
    assert shown(hass) == ("eco", ECO_TARGET)


@pytest.mark.parametrize("missing", [WINDOW_ID, HUMIDITY_ID, OUTDOOR_ID])
async def test_another_missing_sensor_leaves_the_warm_end_alone(hass, missing):
    """Degraded mode for want of another sensor does not concern the room's warmth."""
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 20.0)
    hass.states.async_set(WINDOW_ID, "off")
    set_room_humidity(hass, 50)
    hass.states.async_set(OUTDOOR_ID, "1.0", {"unit_of_measurement": "°C"})
    entry = boost_entry(
        minutes=600, with_window=True, with_humidity=True, with_outdoor_sensor=True
    )
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    hass.states.async_set(missing, "unavailable")
    for _ in range(4):
        await time_machine.let_pass(minutes=1)
    assert bt.degraded_mode

    bt.last_external_sensor_change -= timedelta(hours=1)
    set_room_sensor(hass, 24.0)

    assert await wait_for(hass, lambda: shown(hass) == ("eco", ECO_TARGET))
