"""An Eve Thermo's stand-in temperature does not open its valve.

Under HomeKit the TRV's entity can show exactly 40.0 °C in place of a
measurement. Taken as a reading, it raises the setpoint to the maximum.
"""

from dataclasses import replace
from unittest.mock import patch

from homeassistant.core import Context
import pytest

from .conftest import (
    WRITE_BUDGET,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV

FALSE_READING = 40.0

EVE_THERMO = replace(
    GENERIC_HEAT_TRV,
    name="eve_thermo",
    integration="homekit_controller",
    has_device_registry_entry=True,
    model="Eve Thermo",
    configured_target_temperature_step="0.0",
    calibration_mode="heating_power_calibration",
    current_temperature=25.0,
)
"""An Eve Thermo as the HomeKit Device integration registers it."""


@pytest.fixture(autouse=True)
def _no_write_budget():
    """Let a write follow the previous one without waiting out the budget."""
    with patch(WRITE_BUDGET, 0.0):
        yield


async def _started(hass, profile, room: float = 21.5):
    """Set up a room with one head of ``profile`` and return both."""
    (head,) = await build_devices(hass, profile)
    set_room_sensor(hass, room)
    entry = make_entry(profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return bt, head


async def _report(hass, bt, head, reading: float) -> None:
    """Publish ``reading`` as a report of the head's own, past the debounce."""
    bt.real_trvs[head.entity_id].last_internal_sensor_change = None
    head._attr_native_current_temperature = reading
    head.async_set_context(Context())
    head.async_write_ha_state()
    await hass.async_block_till_done()


async def test_the_stand_in_value_leaves_reading_and_setpoint_alone(hass):
    """The room keeps the last measurement and writes nothing for 40.0 °C."""
    bt, head = await _started(hass, EVE_THERMO)
    trv = bt.real_trvs[head.entity_id]
    held = head.native_target_temperature

    await _report(hass, bt, head, FALSE_READING)

    assert not await wait_for(
        hass, lambda: head.native_target_temperature != held, timeout_seconds=1.0
    ), f"the setpoint moved from {held} to {head.native_target_temperature}"
    assert trv.current_temperature == 25.0


async def test_the_next_measurement_is_taken(hass):
    """The reading that follows the stand-in value counts again."""
    bt, head = await _started(hass, EVE_THERMO)
    trv = bt.real_trvs[head.entity_id]

    await _report(hass, bt, head, FALSE_READING)
    await _report(hass, bt, head, 26.0)

    assert await wait_for(hass, lambda: trv.current_temperature == 26.0)


@pytest.mark.parametrize("reading", [39.5, 40.5])
async def test_a_head_that_is_hot_is_still_read(hass, reading):
    """Only 40.0 °C stands for no measurement, not the readings beside it."""
    bt, head = await _started(hass, EVE_THERMO)
    trv = bt.real_trvs[head.entity_id]

    await _report(hass, bt, head, reading)

    assert await wait_for(hass, lambda: trv.current_temperature == reading)


async def test_the_model_under_another_integration_is_read_as_it_reports(hass):
    """The stand-in value belongs to the HomeKit pairing, not to the model name."""
    bt, head = await _started(hass, replace(EVE_THERMO, integration="mqtt"))
    trv = bt.real_trvs[head.entity_id]

    await _report(hass, bt, head, FALSE_READING)

    assert await wait_for(hass, lambda: trv.current_temperature == FALSE_READING)


async def test_the_stand_in_value_at_startup_is_no_reading(hass):
    """A head that starts out on 40.0 °C gives the room no temperature."""
    bt, head = await _started(
        hass, replace(EVE_THERMO, current_temperature=FALSE_READING)
    )

    assert bt.real_trvs[head.entity_id].current_temperature is None
