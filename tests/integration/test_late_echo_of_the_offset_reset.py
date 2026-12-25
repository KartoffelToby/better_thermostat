"""The offset reset of the startup is echoed only after the offset was read.

The startup writes the head's offset back to zero and reads it right after. A
head behind Zigbee2MQTT echoes the write a moment later, so the offset read is
the one from before the restart, and the head's reading follows later still.
An offset computed from the stale one is off by the whole difference and holds
the valve shut in a cold room.
"""

import contextlib
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    HVACMode,
)
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.calibration import calculate_calibration_local

from .conftest import (
    BT_ENTITY,
    WRITE_BUDGET,
    make_entry,
    set_room_sensor,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import MQTT_OFFSET_TRV, TRV_ID

WIDE_OFFSET_TRV = replace(
    MQTT_OFFSET_TRV,
    name="mqtt_offset_trv_with_a_wide_offset_range",
    offset_range=(-20.0, 20.0, 0.5),
    hvac_mode=HVACMode.OFF,
)
_RAW_READING = MQTT_OFFSET_TRV.current_temperature
_OFFSET_BEFORE_THE_RESTART = 15.0
_GAP_TO_THE_ROOM = 2.0


class _LateHead:
    """A head that applies its offset and echoes writes when it is told to."""

    def __init__(self, fake_trv) -> None:
        self.trv = fake_trv
        self.number = fake_trv.offset_number
        self.echoes = False

    def report_offset(self, value: float) -> None:
        self.number._attr_native_value = value
        self.number.async_write_ha_state()

    def report_reading(self, calibration_offset: float) -> None:
        self.trv._attr_native_current_temperature = _RAW_READING + calibration_offset
        self.trv.async_write_ha_state()

    @contextlib.contextmanager
    def taking_writes(self):
        """Record every offset write and echo it only while ``echoes`` is set."""

        async def take(number, value: float) -> None:
            number.set_value_calls.append(value)
            if self.echoes:
                self.report_offset(value)
                self.report_reading(value)

        with patch.object(type(self.number), "async_set_native_value", take):
            yield


async def _set_room_mode(hass, hvac_mode: HVACMode) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {"entity_id": BT_ENTITY, "hvac_mode": hvac_mode},
        blocking=True,
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize("fake_trv", [WIDE_OFFSET_TRV], indirect=True)
@pytest.mark.parametrize("reading_follows_before_the_heating", [True, False])
async def test_the_late_echo_of_the_offset_reset_is_not_added_to_the_next_offset(
    hass, fake_trv, reading_follows_before_the_heating
):
    """The first offset written once the room heats closes the gap to the room."""
    head = _LateHead(fake_trv)
    head.report_offset(_OFFSET_BEFORE_THE_RESTART)
    head.report_reading(_OFFSET_BEFORE_THE_RESTART)
    set_room_sensor(hass, _RAW_READING + _GAP_TO_THE_ROOM)
    entry = make_entry(fake_trv.profile)
    entry.add_to_hass(hass)
    writes = head.number.set_value_calls
    with patch(WRITE_BUDGET, 0.0), head.taking_writes():
        assert await hass.config_entries.async_setup(entry.entry_id)
        bt = await wait_for_startup(hass, entry)
        await hass.async_block_till_done()
        trv = bt.real_trvs[TRV_ID]
        assert bt.hvac_mode == HVACMode.OFF
        assert writes == [0.0]
        assert trv.last_calibration == _OFFSET_BEFORE_THE_RESTART

        head.report_offset(0.0)
        await hass.async_block_till_done()
        head.echoes = True
        writes.clear()
        if reading_follows_before_the_heating:
            head.report_reading(0.0)
            await hass.async_block_till_done()
        await _set_room_mode(hass, HVACMode.HEAT)
        if not reading_follows_before_the_heating:
            # The reading held still contains the offset from before.
            assert writes == []
            head.report_reading(0.0)
        assert await wait_for(hass, lambda: bool(writes))
        first_offset = writes[0]
        assert await writes_confirmed(hass, bt)

    assert first_offset == pytest.approx(_GAP_TO_THE_ROOM, abs=0.5)


@pytest.mark.parametrize("fake_trv", [WIDE_OFFSET_TRV], indirect=True)
async def test_a_reading_the_debounce_held_back_keeps_the_time_it_was_reported(
    hass, fake_trv
):
    """A reading from before the echo is not taken for one that followed it."""
    head = _LateHead(fake_trv)
    head.report_offset(_OFFSET_BEFORE_THE_RESTART)
    head.report_reading(_OFFSET_BEFORE_THE_RESTART)
    set_room_sensor(hass, _RAW_READING + _GAP_TO_THE_ROOM)
    entry = make_entry(fake_trv.profile)
    entry.add_to_hass(hass)
    writes = head.number.set_value_calls
    with patch(WRITE_BUDGET, 0.0), head.taking_writes():
        assert await hass.config_entries.async_setup(entry.entry_id)
        bt = await wait_for_startup(hass, entry)
        await hass.async_block_till_done()
        trv = bt.real_trvs[TRV_ID]
        held_back = _OFFSET_BEFORE_THE_RESTART - 0.5
        trv.last_internal_sensor_change = dt_util.now()
        head.report_reading(held_back)
        await hass.async_block_till_done()
        assert trv.internal_reread_pending
        assert trv.internal_temperature_held_back is not None
        _, reported = trv.internal_temperature_held_back

        # The echo comes later than one report spreads over its entities.
        with patch(
            "custom_components.better_thermostat.utils.held_offset.SAME_REPORT_SECONDS",
            0.0,
        ):
            head.report_offset(0.0)
            writes.clear()
            await _set_room_mode(hass, HVACMode.HEAT)
            over = timedelta(seconds=6)
            with patch(
                "custom_components.better_thermostat.events.trv.dt_util.now",
                return_value=dt_util.now() + over,
            ):
                async_fire_time_changed(hass, dt_util.utcnow() + over)
                assert await wait_for(
                    hass, lambda: trv.current_temperature == _RAW_READING + held_back
                )
            await hass.async_block_till_done()
            assert trv.internal_temperature_reported == reported
            assert calculate_calibration_local(bt, TRV_ID) is None
        assert writes == []
