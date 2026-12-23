"""Hybrid calibration: offset first, target shift only for the overflow.

The offset is what local calibration would write, held inside the TRV's
range. The setpoint is the room target shifted by the part of that offset
the range could not hold, so the two together correct the same amount as
the unlimited offset and the shift never counts the offset again. A TRV
with no working offset channel is calibrated by its target temperature.
"""

from __future__ import annotations

import logging
from unittest.mock import patch

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.const import STATE_UNAVAILABLE, UnitOfTemperature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.adapters.base import (
    AdapterCapabilities,
    DeviceChannels,
)
from custom_components.better_thermostat.calibration import (
    calculate_calibration_local,
    calculate_hybrid_calibration,
    hybrid_setpoint_for_held_offset,
    refresh_hybrid_offset_metadata,
)
from custom_components.better_thermostat.config_flow import _build_advanced_fields
from custom_components.better_thermostat.core.hybrid import split_hybrid_compensation
from custom_components.better_thermostat.core.offset_limit import (
    CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS,
)
from custom_components.better_thermostat.events.trv import convert_outbound_states
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.watcher import (
    follow_calibration_offset_at_limit,
    follow_hybrid_compensation_at_limit,
)
from tests.factories import DEFAULT_TRV_ID, make_bt

_DISABLED = (
    "custom_components.better_thermostat.calibration.calibration_entity_disabled"
)
_SHIFTS = (
    "custom_components.better_thermostat.calibration.local_calibration_shifts_setpoint"
)
_WATCHER = "custom_components.better_thermostat.utils.watcher"
_ROOM = 19.5
_TARGET = 21.0
_LOW = -5.0
_HIGH = 5.0
_STEP = 0.5


def _selector_options(fields, key: str) -> list[str]:
    """Return the values a built select field offers."""
    selector = next(fields[marker] for marker in fields if marker == key)
    return list(selector.config["options"])


def _fields(channels: DeviceChannels):
    """Advanced fields for a TRV with ``channels``."""
    return _build_advanced_fields(
        sources=({},),
        default_calibration=CalibrationOutput.LOCAL_BASED,
        homematic=False,
        has_auto=False,
        channels=channels,
        system_unit=UnitOfTemperature.CELSIUS,
    )


def _thermostat(**overrides):
    """A thermostat on external-sensor calibration with a ±5 offset."""
    bt = make_bt(room_temperature=_ROOM, heat_target_temperature=_TARGET)
    bt.hass = bt.hass if getattr(bt, "hass", None) is not None else None
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    trv.advanced = {
        "calibration": CalibrationOutput.HYBRID.value,
        "calibration_mode": CalibrationMode.DEFAULT.value,
    }
    trv.calibration = CalibrationOutput.HYBRID
    trv.local_temperature_calibration_entity = "number.trv_calibration"
    trv.min_local_calibration = _LOW
    trv.max_local_calibration = _HIGH
    trv.local_calibration_step = _STEP
    trv.min_temp = 5.0
    trv.max_temp = 30.0
    trv.last_calibration = 0.0
    trv.calibration_in_reading = 0.0
    trv.current_temperature = 26.0
    trv.hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    for name, value in overrides.items():
        setattr(trv, name, value)
    if "calibration_in_reading" not in overrides:
        trv.calibration_in_reading = trv.last_calibration
    return bt


def _apply(bt, raw_temperature: float, previous: float) -> tuple[float, float]:
    """Run one hybrid cycle as a TRV that has applied ``previous``.

    The head reports its raw reading plus the offset it holds. The returned
    pair is the offset and the setpoint hybrid asks to write next.
    """
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    trv.current_temperature = raw_temperature + previous
    trv.last_calibration = previous
    trv.calibration_in_reading = previous
    with patch(_DISABLED, return_value=False):
        calibration_offset, setpoint = calculate_hybrid_calibration(bt, DEFAULT_TRV_ID)
    assert calibration_offset is not None
    assert setpoint is not None
    return calibration_offset, setpoint


class TestTheSplit:
    """The pure split keeps one correction across the two channels."""

    def test_a_difference_inside_the_range_is_only_an_offset(self):
        """Nothing is left for the setpoint when the offset can hold it."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-2.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            previous_calibration_offset=0.0,
            min_setpoint=5.0,
            max_setpoint=30.0,
        )

        assert split.calibration_offset == pytest.approx(-2.0)
        assert split.setpoint == pytest.approx(_TARGET)
        assert split.residual == pytest.approx(0.0)
        assert split.calibration_offset_limit is None
        assert split.setpoint_limit is None

    def test_a_difference_past_the_negative_limit_shifts_the_target(self):
        """Room 19.5 and a raw 26 with a −5 limit leave −1.5 on the target."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=_ROOM - 26.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            previous_calibration_offset=0.0,
            min_setpoint=5.0,
            max_setpoint=30.0,
        )

        assert split.calibration_offset == pytest.approx(-5.0)
        assert split.residual == pytest.approx(-1.5)
        assert split.setpoint == pytest.approx(_TARGET + 1.5)
        assert split.setpoint_limit is None

    def test_a_difference_past_the_positive_limit_shifts_the_target_down(self):
        """A head that reads too cold raises the offset and lowers the target."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=6.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            previous_calibration_offset=0.0,
            min_setpoint=5.0,
            max_setpoint=30.0,
        )

        assert split.calibration_offset == pytest.approx(5.0)
        assert split.residual == pytest.approx(1.0)
        assert split.setpoint == pytest.approx(_TARGET - 1.0)
        assert split.setpoint_limit is None

    def test_a_shift_past_the_target_range_is_named(self):
        """The warning belongs to a remainder the target range cannot hold."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-20.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            min_setpoint=5.0,
            max_setpoint=30.0,
        )

        assert split.calibration_offset == pytest.approx(-5.0)
        assert split.setpoint == pytest.approx(_TARGET + 15.0)
        assert split.setpoint_limit == pytest.approx(30.0)

    def test_a_room_target_past_the_range_is_not_a_hybrid_overflow(self):
        """No residual means the target itself is past the range, not hybrid."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-2.0,
            heat_target_temperature=35.0,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            min_setpoint=5.0,
            max_setpoint=30.0,
        )

        assert split.residual == pytest.approx(0.0)
        assert split.setpoint_limit is None

    def test_jitter_across_the_limit_does_not_flip_the_offset(self):
        """Once saturated, one step of noise moves the setpoint only."""
        previous = 0.0
        written: list[float] = []
        for unlimited in (-5.2, -4.8, -5.2, -4.8, -5.1):
            split = split_hybrid_compensation(
                unlimited_calibration_offset=unlimited,
                heat_target_temperature=_TARGET,
                min_calibration_offset=_LOW,
                max_calibration_offset=_HIGH,
                calibration_offset_step=_STEP,
                previous_calibration_offset=previous,
            )
            effective = split.calibration_offset + (_TARGET - split.setpoint)
            assert effective == pytest.approx(unlimited)
            written.append(split.calibration_offset)
            previous = split.calibration_offset

        assert written == pytest.approx([-5.0] * len(written))

    def test_jitter_below_the_positive_limit_keeps_the_offset_there(self):
        """The high limit is held the same way as the low one."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=4.8,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            previous_calibration_offset=5.0,
        )

        assert split.calibration_offset == pytest.approx(5.0)
        assert split.setpoint == pytest.approx(_TARGET - (4.8 - 5.0))

    def test_inverted_offset_bounds_are_ordered_before_the_clamp(self):
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-6.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_HIGH,
            max_calibration_offset=_LOW,
            calibration_offset_step=_STEP,
        )

        assert split.calibration_offset == pytest.approx(-5.0)

    def test_reversed_bounds_keep_the_saturated_offset_through_jitter(self):
        """Reversed metadata still holds the limit until the correction leaves it."""
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-4.5,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_HIGH,
            max_calibration_offset=_LOW,
            calibration_offset_step=_STEP,
            previous_calibration_offset=-5.0,
        )

        assert split.calibration_offset == pytest.approx(-5.0)
        assert split.setpoint == pytest.approx(_TARGET - 0.5)

    def test_a_step_that_is_not_a_grid_clamps_to_the_bound_itself(self):
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-6.7,
            heat_target_temperature=_TARGET,
            min_calibration_offset=-5.2,
            max_calibration_offset=5.2,
            calibration_offset_step=float("nan"),
        )

        assert split.calibration_offset == pytest.approx(-5.2)

    def test_an_off_grid_bound_is_written_on_the_step_inside_it(self):
        high = split_hybrid_compensation(
            unlimited_calibration_offset=9.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=-5.2,
            max_calibration_offset=5.2,
            calibration_offset_step=0.5,
        )
        low = split_hybrid_compensation(
            unlimited_calibration_offset=-9.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=-5.2,
            max_calibration_offset=5.2,
            calibration_offset_step=0.5,
        )

        assert high.calibration_offset == pytest.approx(5.0)
        assert low.calibration_offset == pytest.approx(-5.0)

    def test_missing_offset_bounds_leave_the_correction_on_the_offset(self):
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-6.5,
            heat_target_temperature=_TARGET,
            min_calibration_offset=float("nan"),
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
        )

        assert split.calibration_offset == pytest.approx(-6.5)
        assert split.setpoint == pytest.approx(_TARGET)
        assert split.calibration_offset_limit is None

    def test_a_shift_below_the_lowest_target_is_named(self):
        split = split_hybrid_compensation(
            unlimited_calibration_offset=20.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            min_setpoint=10.0,
            max_setpoint=30.0,
        )

        assert split.setpoint == pytest.approx(_TARGET - 15.0)
        assert split.setpoint_limit == pytest.approx(10.0)

    def test_inverted_target_bounds_still_name_the_one_the_shift_passes(self):
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-20.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            min_setpoint=30.0,
            max_setpoint=5.0,
        )

        assert split.setpoint_limit == pytest.approx(30.0)

    def test_a_non_finite_previous_offset_does_not_hold_saturation(self):
        split = split_hybrid_compensation(
            unlimited_calibration_offset=-2.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=_LOW,
            max_calibration_offset=_HIGH,
            calibration_offset_step=_STEP,
            previous_calibration_offset=float("nan"),
        )

        assert split.calibration_offset == pytest.approx(-2.0)
        assert split.calibration_offset_limit is None

    def test_a_range_narrower_than_one_step_keeps_the_offset_inside_it(self):
        """Snapping must not leave a range that holds no step-grid point."""
        high = split_hybrid_compensation(
            unlimited_calibration_offset=1.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=0.2,
            max_calibration_offset=0.4,
            calibration_offset_step=0.5,
        )
        low = split_hybrid_compensation(
            unlimited_calibration_offset=-1.0,
            heat_target_temperature=_TARGET,
            min_calibration_offset=0.2,
            max_calibration_offset=0.4,
            calibration_offset_step=0.5,
        )

        assert 0.2 <= high.calibration_offset <= 0.4
        assert high.residual == pytest.approx(1.0 - high.calibration_offset)
        assert high.setpoint == pytest.approx(_TARGET - high.residual)
        assert 0.2 <= low.calibration_offset <= 0.4
        assert low.residual == pytest.approx(-1.0 - low.calibration_offset)
        assert low.setpoint == pytest.approx(_TARGET - low.residual)


class TestTheCalibration:
    """The calibration path applies the split to a TRV."""

    def test_a_gap_inside_the_range_writes_the_offset_and_the_room_target(self):
        bt = _thermostat(current_temperature=21.5, last_calibration=0.0)
        bt.room_temperature = _ROOM

        calibration_offset, setpoint = _apply(bt, 21.5, 0.0)

        assert calibration_offset == pytest.approx(_ROOM - 21.5)
        assert setpoint == pytest.approx(_TARGET)
        assert bt.real_trvs[DEFAULT_TRV_ID].hybrid_setpoint_limit is None

    def test_a_hot_head_clamps_the_offset_and_raises_the_target(self):
        """Room 19.5, raw 26, limit −5: offset −5 and the target up by 1.5."""
        bt = _thermostat()

        calibration_offset, setpoint = _apply(bt, 26.0, 0.0)

        assert calibration_offset == pytest.approx(-5.0)
        assert setpoint == pytest.approx(_TARGET + 1.5)
        assert bt.real_trvs[DEFAULT_TRV_ID].hybrid_setpoint_limit is None

    def test_a_cold_head_clamps_the_offset_and_lowers_the_target(self):
        bt = _thermostat()
        bt.room_temperature = 24.0

        calibration_offset, setpoint = _apply(bt, 18.0, 0.0)

        assert calibration_offset == pytest.approx(5.0)
        assert setpoint == pytest.approx(_TARGET - 1.0)

    def test_the_next_cycle_does_not_count_the_offset_again(self):
        """After the head applies −5, the same raw reading writes the same pair."""
        bt = _thermostat()
        first_offset, first_setpoint = _apply(bt, 26.0, 0.0)

        second_offset, second_setpoint = _apply(bt, 26.0, first_offset)

        assert second_offset == pytest.approx(first_offset)
        assert second_setpoint == pytest.approx(first_setpoint)
        assert second_offset == pytest.approx(-5.0)
        assert second_setpoint == pytest.approx(_TARGET + 1.5)

    def test_heating_and_cooling_cross_the_limit_without_oscillating(self):
        """The effective correction tracks the raw gap on the way in and out."""
        bt = _thermostat()
        previous = 0.0
        offsets: list[float] = []
        # 24 °C raw is one step inside the −5 limit (gap −4.5), so the
        # offset stays saturated and the setpoint carries that step.
        # 23 °C (gap −3.5) leaves the limit.
        raw_temperatures = (21.0, 23.0, 24.5, 26.0, 27.5, 26.0, 24.0, 23.0, 21.0)
        for raw_temperature in raw_temperatures:
            calibration_offset, setpoint = _apply(bt, raw_temperature, previous)
            gap = _ROOM - raw_temperature
            effective = calibration_offset + (_TARGET - setpoint)
            assert effective == pytest.approx(gap)
            assert _LOW <= calibration_offset <= _HIGH
            offsets.append(calibration_offset)
            previous = calibration_offset

        assert offsets[0] == pytest.approx(_ROOM - 21.0)
        assert offsets[3] == pytest.approx(-5.0)
        assert offsets[4] == pytest.approx(-5.0)
        assert offsets[6] == pytest.approx(-5.0)
        assert offsets[7] == pytest.approx(_ROOM - 23.0)
        assert offsets[-1] == pytest.approx(_ROOM - 21.0)
        assert offsets == pytest.approx(list(reversed(offsets)))

    def test_a_missing_calibration_entity_uses_the_target_temperature(self):
        """No offset channel: the whole gap is a target shift and no offset."""
        bt = _thermostat(local_temperature_calibration_entity=None)
        bt.hass = bt.hass

        payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert "local_temperature_calibration" not in payload
        assert payload["temperature"] == pytest.approx((_TARGET - _ROOM) + 26.0)

    def test_an_ignored_offset_uses_the_target_temperature(self):
        bt = _thermostat(calibration_offset_ignored=True)

        payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert "local_temperature_calibration" not in payload
        assert payload["temperature"] == pytest.approx((_TARGET - _ROOM) + 26.0)

    def test_no_calibration_sends_the_room_target_and_no_offset(self):
        bt = _thermostat()
        bt.real_trvs[DEFAULT_TRV_ID].advanced = {
            "calibration": CalibrationOutput.HYBRID.value,
            "calibration_mode": CalibrationMode.NO_CALIBRATION.value,
        }

        payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert payload["temperature"] == pytest.approx(_TARGET)
        assert "local_temperature_calibration" not in payload

    def test_a_missing_reading_falls_back_to_setpoint_calibration(self):
        bt = _thermostat(current_temperature=None)

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset is None
        assert setpoint is None

    def test_a_disabled_calibration_entity_falls_back_to_the_target_temperature(self):
        bt = _thermostat()

        with patch(_DISABLED, return_value=True):
            payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert "local_temperature_calibration" not in payload
        assert payload["temperature"] == pytest.approx((_TARGET - _ROOM) + 26.0)

    def test_an_unavailable_calibration_entity_falls_back_to_the_target_temperature(
        self,
    ):
        """An adopted offset entity that is not live is no Hybrid offset channel."""
        bt = _thermostat()
        entity = bt.real_trvs[DEFAULT_TRV_ID].local_temperature_calibration_entity
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == entity:
                return State(entity, STATE_UNAVAILABLE)
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False):
            payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert "local_temperature_calibration" not in payload
        assert payload["temperature"] == pytest.approx((_TARGET - _ROOM) + 26.0)

    def test_a_service_offset_without_an_entity_still_splits(self):
        """An adapter that writes the offset by service call needs no entity."""
        bt = _thermostat(local_temperature_calibration_entity=None)

        class _ServiceOffsetAdapter:
            CAPABILITIES = AdapterCapabilities(
                offset_write=True, offset_needs_entity=False, valve_write=True
            )

        bt.real_trvs[DEFAULT_TRV_ID].adapter = _ServiceOffsetAdapter

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(-5.0)
        assert setpoint == pytest.approx(_TARGET + 1.5)

    def test_a_late_reading_does_not_count_the_written_offset_twice(self):
        """The old reading still includes the offset from before the write."""
        bt = _thermostat()
        first_offset, first_setpoint = _apply(bt, 26.0, 0.0)
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.last_calibration = first_offset
        trv.calibration_in_reading = 0.0
        trv.current_temperature = 26.0

        with patch(_DISABLED, return_value=False):
            late_offset, late_setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert first_offset == pytest.approx(-5.0)
        assert first_setpoint == pytest.approx(22.5)
        assert late_offset == pytest.approx(-5.0)
        assert late_setpoint == pytest.approx(22.5)

        trv.current_temperature = 21.0
        trv.calibration_in_reading = -5.0
        with patch(_DISABLED, return_value=False):
            settled_offset, settled_setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert settled_offset == pytest.approx(-5.0)
        assert settled_setpoint == pytest.approx(22.5)

    def test_a_late_reading_keeps_an_in_range_offset_from_being_counted_twice(self):
        """A reading of 22.5 asks for −3 and 21, not −5 and 22, until it updates."""
        bt = _thermostat(current_temperature=22.5)
        bt.room_temperature = _ROOM
        first_offset, first_setpoint = _apply(bt, 22.5, 0.0)
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.last_calibration = first_offset
        trv.calibration_in_reading = 0.0
        trv.current_temperature = 22.5

        with patch(_DISABLED, return_value=False):
            late_offset, late_setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert first_offset == pytest.approx(-3.0)
        assert first_setpoint == pytest.approx(_TARGET)
        assert late_offset == pytest.approx(-3.0)
        assert late_setpoint == pytest.approx(_TARGET)

    def test_a_setpoint_shifting_fallback_subtracts_the_offset_the_device_keeps(self):
        """COZB0001 keeps +5, so the target-only fallback must not add it again."""
        bt = _thermostat()
        bt.room_temperature = 20.0
        bt.heat_target_temperature = 21.0
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.current_temperature = 28.0
        trv.last_calibration = 5.0
        entity = trv.local_temperature_calibration_entity
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == entity:
                return State(entity, STATE_UNAVAILABLE)
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False), patch(_SHIFTS, return_value=True):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset is None
        assert setpoint == pytest.approx(24.0)

    def test_a_delayed_reading_fallback_normalizes_the_held_offset(self):
        """Fallback must not treat a pre-write reading as if it already held −5."""
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.current_temperature = 26.0
        trv.last_calibration = -5.0
        trv.calibration_in_reading = 0.0
        entity = trv.local_temperature_calibration_entity
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == entity:
                return State(entity, STATE_UNAVAILABLE)
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset is None
        assert setpoint == pytest.approx(22.5)

    def test_a_select_offset_pairs_the_setpoint_with_the_option_sent(self):
        """A select that can only send −5 must not keep the setpoint for −4."""
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.local_temperature_calibration_entity = "select.trv_calibration"
        trv.local_calibration_step = 1.0
        trv.current_temperature = 23.5
        trv.last_calibration = 0.0
        trv.calibration_in_reading = 0.0
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == "select.trv_calibration":
                return State(
                    entity_id, "0", attributes={"options": ["-5", "-3", "0", "3", "5"]}
                )
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(-5.0)
        assert setpoint == pytest.approx(20.0)

    def test_a_select_without_numeric_options_keeps_the_split_offset(self):
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.local_temperature_calibration_entity = "select.trv_calibration"
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == "select.trv_calibration":
                return State(entity_id, "auto", attributes={"options": ["auto", "off"]})
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(-5.0)
        assert setpoint == pytest.approx(22.5)

    def test_a_held_select_offset_is_snapped_before_the_setpoint_is_paired(self):
        bt = _thermostat()
        bt.tolerance = 0.3
        bt.room_temperature = 20.8
        bt.heat_target_temperature = 21.0
        bt.hvac_action = HVACAction.HEATING
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.advanced["calibration_mode"] = CalibrationMode.AGGRESSIVE_CALIBRATION.value
        trv.local_temperature_calibration_entity = "select.trv_calibration"
        trv.current_temperature = 22.8
        trv.last_calibration = -2.0
        trv.calibration_in_reading = -2.0
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == "select.trv_calibration":
                return State(
                    entity_id, "-2", attributes={"options": ["-5k", "0k", "5k"]}
                )
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(0.0)
        assert setpoint is not None

    def test_a_reading_offset_fallback_keeps_the_plain_target_shift(self):
        """A reading that already includes the offset needs no extra correction."""
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.last_calibration = 5.0
        trv.calibration_in_reading = 5.0
        trv.current_temperature = 26.0
        entity = trv.local_temperature_calibration_entity
        previous_get = bt.hass.states.get

        def _states(entity_id):
            if entity_id == entity:
                return State(entity, STATE_UNAVAILABLE)
            return previous_get(entity_id)

        bt.hass.states.get = _states

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset is None
        assert setpoint == pytest.approx((_TARGET - _ROOM) + 26.0)

    def test_a_setpoint_shifting_device_raises_the_target_for_the_residual(self):
        """A device that adds the offset to its setpoint still gets the overflow."""
        bt = _thermostat()
        bt.room_temperature = 20.0
        bt.heat_target_temperature = 21.0
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.current_temperature = 28.0
        trv.last_calibration = 0.0

        with patch(_DISABLED, return_value=False), patch(_SHIFTS, return_value=True):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(5.0)
        assert setpoint == pytest.approx(24.0)

    def test_the_tolerance_band_holds_hybrid_when_the_offset_can_carry_it(self):
        """Inside the band, Hybrid holds the last offset when nothing is left over."""
        bt = _thermostat()
        bt.tolerance = 0.3
        bt.room_temperature = 20.8
        bt.heat_target_temperature = 21.0
        bt.hvac_action = HVACAction.HEATING
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.advanced["calibration_mode"] = CalibrationMode.AGGRESSIVE_CALIBRATION.value
        trv.current_temperature = 22.8
        trv.last_calibration = -2.0
        trv.calibration_in_reading = -2.0

        with patch(_DISABLED, return_value=False):
            held = calculate_calibration_local(bt, DEFAULT_TRV_ID)
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert held == pytest.approx(-2.0)
        assert calibration_offset == pytest.approx(-2.0)
        assert setpoint == pytest.approx(21.0)

    def test_the_tolerance_band_keeps_the_hybrid_overflow_shift(self):
        """Holding the offset inside the band must not drop the leftover shift."""
        bt = _thermostat()
        bt.tolerance = 0.3
        bt.room_temperature = 20.8
        bt.heat_target_temperature = 21.0
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.advanced["calibration_mode"] = (
            CalibrationMode.HEATING_POWER_CALIBRATION.value
        )
        trv.current_temperature = 26.0
        trv.last_calibration = -5.0
        trv.calibration_in_reading = -5.0

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(-5.0)
        assert setpoint is not None
        assert setpoint != pytest.approx(21.0)
        assert setpoint > 21.0

    def test_a_trv_without_an_adapter_falls_back_to_the_target_temperature(self):
        bt = _thermostat()
        bt.real_trvs[DEFAULT_TRV_ID].adapter = None

        payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert "local_temperature_calibration" not in payload
        assert payload["temperature"] == pytest.approx((_TARGET - _ROOM) + 26.0)

    def test_a_non_finite_target_falls_back_to_setpoint_calibration(self):
        bt = _thermostat()
        bt.heat_target_temperature = float("nan")

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset is None
        assert setpoint is None

    def test_the_outbound_payload_carries_both_channels(self):
        bt = _thermostat()

        with patch(_DISABLED, return_value=False):
            payload = convert_outbound_states(bt, DEFAULT_TRV_ID, HVACMode.HEAT)

        assert payload is not None
        assert payload["local_temperature_calibration"] == pytest.approx(-5.0)
        assert payload["temperature"] == pytest.approx(_TARGET + 1.5)


class TestTheRepair:
    """A saturated offset is quiet; a shift past the target range is not."""

    @pytest.fixture
    def registry(self):
        with patch(f"{_WATCHER}.ir") as registry:
            yield registry

    def test_hybrid_does_not_report_an_offset_parked_at_its_limit(self, registry):
        bt = make_bt()
        bt._unique_id = "entry"
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.calibration = CalibrationOutput.HYBRID
        trv.calibration_offset_at_limit_reported = True

        follow_calibration_offset_at_limit(
            bt, DEFAULT_TRV_ID, -5.0, -5.0, (_LOW, _HIGH), _ROOM, None
        )

        assert trv.calibration_offset_at_limit is None
        assert not trv.calibration_offset_at_limit_reported
        registry.async_create_issue.assert_not_called()
        registry.async_delete_issue.assert_called_once()

    def test_a_shift_that_fits_raises_nothing(self, registry):
        bt = make_bt()
        bt._unique_id = "entry"
        elapsed = 0.0
        while elapsed < CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS:
            follow_hybrid_compensation_at_limit(bt, DEFAULT_TRV_ID, None, None)
            bt.clock.advance(300.0)
            elapsed += 300.0

        registry.async_create_issue.assert_not_called()
        assert not bt.real_trvs[DEFAULT_TRV_ID].hybrid_compensation_at_limit_reported

    def test_a_shift_past_the_target_range_is_reported_after_the_window(
        self, registry, caplog
    ):
        bt = make_bt()
        bt._unique_id = "entry"
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        caplog.set_level(logging.WARNING)

        run = None
        elapsed = 0.0
        while elapsed < CALIBRATION_OFFSET_AT_LIMIT_WINDOW_SECONDS - 1.0:
            follow_hybrid_compensation_at_limit(bt, DEFAULT_TRV_ID, 30.0, run)
            run = trv.hybrid_compensation_at_limit
            bt.clock.advance(300.0)
            elapsed += 300.0
        assert not trv.hybrid_compensation_at_limit_reported

        bt.clock.advance(1.0)
        follow_hybrid_compensation_at_limit(bt, DEFAULT_TRV_ID, 30.0, run)

        assert trv.hybrid_compensation_at_limit_reported
        registry.async_create_issue.assert_called_once()
        follow_hybrid_compensation_at_limit(
            bt, DEFAULT_TRV_ID, 30.0, trv.hybrid_compensation_at_limit
        )
        registry.async_create_issue.assert_called_once()
        issue = registry.async_create_issue.call_args.kwargs
        assert issue["translation_key"] == "hybrid_compensation_at_limit"
        assert issue["issue_id"] == (
            f"entry_hybrid_compensation_at_limit_{DEFAULT_TRV_ID}"
        )
        assert issue["translation_placeholders"]["minutes"] == "60"
        assert issue["translation_placeholders"]["entity"] == DEFAULT_TRV_ID

    def test_a_shift_that_fits_again_takes_the_report_back(self, registry):
        bt = make_bt()
        bt._unique_id = "entry"
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        run = None
        for _ in range(13):
            follow_hybrid_compensation_at_limit(bt, DEFAULT_TRV_ID, 30.0, run)
            run = trv.hybrid_compensation_at_limit
            bt.clock.advance(300.0)
        assert trv.hybrid_compensation_at_limit_reported

        follow_hybrid_compensation_at_limit(bt, DEFAULT_TRV_ID, None, run)

        assert not trv.hybrid_compensation_at_limit_reported
        registry.async_delete_issue.assert_called()


class TestTheForm:
    """Hybrid is a choice beside the two existing calibration outputs."""

    def test_an_offset_channel_offers_hybrid_and_keeps_the_local_default(self):
        options = _selector_options(
            _fields(DeviceChannels(offset_write=True)), CONF_CALIBRATION
        )

        assert options == [
            CalibrationOutput.TARGET_TEMP_BASED,
            CalibrationOutput.LOCAL_BASED,
            CalibrationOutput.HYBRID,
        ]

    def test_a_valve_and_an_offset_keep_the_existing_order_and_add_hybrid(self):
        options = _selector_options(
            _fields(DeviceChannels(offset_write=True, valve_write=True)),
            CONF_CALIBRATION,
        )

        assert options == [
            CalibrationOutput.DIRECT_VALVE_BASED,
            CalibrationOutput.TARGET_TEMP_BASED,
            CalibrationOutput.LOCAL_BASED,
            CalibrationOutput.HYBRID,
        ]

    def test_no_offset_channel_does_not_offer_hybrid(self):
        options = _selector_options(_fields(DeviceChannels()), CONF_CALIBRATION)

        assert options == [CalibrationOutput.TARGET_TEMP_BASED]


class TestHybridRecoveryAndRefusal:
    """Metadata refresh and a refused offset write keep the pair consistent."""

    @pytest.mark.asyncio
    async def test_offset_metadata_is_refreshed_when_the_entity_returns(self):
        """A ±5 device must not keep the default ±7 after a startup fallback."""
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.offset_metadata_loaded = False
        trv.min_local_calibration = -7.0
        trv.max_local_calibration = 7.0
        trv.local_calibration_step = 0.5
        trv.last_calibration = 0.0
        entity = trv.local_temperature_calibration_entity
        previous_get = bt.hass.states.get

        def _unavailable(entity_id):
            if entity_id == entity:
                return State(entity, STATE_UNAVAILABLE)
            return previous_get(entity_id)

        bt.hass.states.get = _unavailable
        with patch(_DISABLED, return_value=False):
            fallback_offset, fallback_setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )
        assert fallback_offset is None
        assert fallback_setpoint == pytest.approx((_TARGET - _ROOM) + 26.0)

        bt.hass.states.get = previous_get
        with (
            patch(
                "custom_components.better_thermostat.calibration.get_calibration_offset",
                autospec=True,
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.calibration.get_min_calibration_offset",
                autospec=True,
                return_value=-5.0,
            ),
            patch(
                "custom_components.better_thermostat.calibration.get_max_calibration_offset",
                autospec=True,
                return_value=5.0,
            ),
            patch(
                "custom_components.better_thermostat.calibration.get_calibration_offset_step",
                autospec=True,
                return_value=0.5,
            ),
        ):
            loaded = await refresh_hybrid_offset_metadata(bt, DEFAULT_TRV_ID)

        assert loaded is True
        assert trv.min_local_calibration == pytest.approx(-5.0)
        assert trv.max_local_calibration == pytest.approx(5.0)
        assert trv.offset_metadata_loaded is True

        with patch(_DISABLED, return_value=False):
            calibration_offset, setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )

        assert calibration_offset == pytest.approx(-5.0)
        assert setpoint == pytest.approx(22.5)

    def test_a_refused_offset_write_pairs_the_setpoint_with_the_held_offset(self):
        """If −5 is refused and the TRV still holds 0, the setpoint carries the gap."""
        bt = _thermostat()
        with patch(_DISABLED, return_value=False):
            requested_offset, requested_setpoint = calculate_hybrid_calibration(
                bt, DEFAULT_TRV_ID
            )
            held_setpoint = hybrid_setpoint_for_held_offset(bt, DEFAULT_TRV_ID, 0.0)

        assert requested_offset == pytest.approx(-5.0)
        assert requested_setpoint == pytest.approx(22.5)
        assert held_setpoint == pytest.approx((_TARGET - _ROOM) + 26.0)

    @pytest.mark.asyncio
    async def test_a_failed_metadata_refresh_leaves_hybrid_on_the_fallback(self):
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.offset_metadata_loaded = False

        with patch(
            "custom_components.better_thermostat.calibration.get_calibration_offset",
            autospec=True,
            side_effect=TimeoutError,
        ):
            loaded = await refresh_hybrid_offset_metadata(bt, DEFAULT_TRV_ID)

        assert loaded is False
        assert trv.offset_metadata_loaded is False

    def test_a_held_offset_setpoint_needs_a_reading_and_a_finite_target(self):
        bt = _thermostat(current_temperature=None)
        assert hybrid_setpoint_for_held_offset(bt, DEFAULT_TRV_ID, 0.0) is None

        bt = _thermostat()
        bt.heat_target_temperature = float("nan")
        assert hybrid_setpoint_for_held_offset(bt, DEFAULT_TRV_ID, 0.0) is None

    def test_a_setpoint_shifting_held_offset_inverts_the_correction(self):
        bt = _thermostat()
        bt.room_temperature = 20.0
        bt.heat_target_temperature = 21.0
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.current_temperature = 28.0
        trv.last_calibration = 0.0
        trv.calibration_in_reading = 0.0

        with patch(_DISABLED, return_value=False), patch(_SHIFTS, return_value=True):
            held_setpoint = hybrid_setpoint_for_held_offset(bt, DEFAULT_TRV_ID, 0.0)

        assert held_setpoint == pytest.approx(21.0 - (20.0 - 28.0))

    def test_a_held_offset_past_the_target_range_records_the_limit(self):
        """A refused offset that forces 31.5 must still mark the 30 °C bound."""
        bt = _thermostat()
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.current_temperature = 30.0
        trv.max_temp = 30.0

        with patch(_DISABLED, return_value=False):
            held_setpoint = hybrid_setpoint_for_held_offset(bt, DEFAULT_TRV_ID, 0.0)

        assert held_setpoint == pytest.approx(31.5)
        assert trv.hybrid_setpoint_limit == pytest.approx(30.0)

    def test_the_tolerance_hold_does_not_run_the_controller_twice(self):
        """An in-range Hybrid cycle advances a PID controller once."""
        from custom_components.better_thermostat.calibration import BALANCE_STRATEGIES

        bt = _thermostat()
        bt.tolerance = 0.3
        bt.room_temperature = 20.8
        bt.heat_target_temperature = 21.0
        bt.hvac_action = HVACAction.HEATING
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.advanced["calibration_mode"] = CalibrationMode.PID_CALIBRATION.value
        trv.current_temperature = 22.8
        trv.last_calibration = -2.0
        trv.calibration_in_reading = -2.0
        strategy = BALANCE_STRATEGIES[CalibrationMode.PID_CALIBRATION]
        calls = {"count": 0}
        original = strategy.compute

        def _count(bt_arg, entity_id):
            calls["count"] += 1
            return 40.0, False

        object.__setattr__(strategy, "compute", _count)
        try:
            with patch(_DISABLED, return_value=False):
                calibration_offset, setpoint = calculate_hybrid_calibration(
                    bt, DEFAULT_TRV_ID
                )
        finally:
            object.__setattr__(strategy, "compute", original)

        assert calls["count"] == 1
        assert calibration_offset is not None
        assert setpoint is not None

    def test_a_held_offset_reuses_the_first_unlimited_correction(self):
        """A refused write must not advance the PID integral a second time."""
        from custom_components.better_thermostat.utils.calibration.pid import (
            PIDState,
            build_pid_loop_key,
        )

        class _StateMgr:
            def __init__(self):
                self.pid = {}

            @property
            def state(self):
                return self

            def set_pid(self, key, pid):
                self.pid[key] = pid

            def reset_pid_states(self, prefix):
                return 0

        bt = _thermostat()
        bt.unique_id = "uid"
        bt.contact_open = False
        bt.call_for_heat = True
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.schedule_save_state = lambda: None
        bt.state_mgr = _StateMgr()
        bt.hvac_action = HVACAction.HEATING
        bt.temperature_slope = None
        bt.room_temperature_filtered = None
        trv = bt.real_trvs[DEFAULT_TRV_ID]
        trv.advanced["calibration_mode"] = CalibrationMode.PID_CALIBRATION.value
        trv.current_temperature = 26.0
        loop_key = build_pid_loop_key(bt, DEFAULT_TRV_ID)
        bt.state_mgr.pid[loop_key] = PIDState(pid_integral=1.0)

        with patch(_DISABLED, return_value=False):
            calculate_hybrid_calibration(bt, DEFAULT_TRV_ID)
            after_first = bt.state_mgr.pid[loop_key].pid_integral
            hybrid_setpoint_for_held_offset(bt, DEFAULT_TRV_ID, 0.0)
            after_held = bt.state_mgr.pid[loop_key].pid_integral

        assert trv.hybrid_unlimited_offset is not None
        assert after_first != pytest.approx(1.0)
        assert after_held == pytest.approx(after_first)
