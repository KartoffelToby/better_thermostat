"""A TRV is calibrated from the offset it reports, not from a stale record.

The reading of a TRV contains the offset the TRV holds. With another offset on
record, one computed from the record is wrong by exactly the difference.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

from homeassistant.components.climate.const import HVACAction
from homeassistant.core import State
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.adapters import mqtt
from custom_components.better_thermostat.calibration import calculate_calibration_local
from custom_components.better_thermostat.model_fixes import COZB0001, ME167
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.held_offset import (
    READING_FOLLOWS_OFFSET_TIMEOUT_SECONDS,
    SAME_REPORT_SECONDS,
    diverging_offset,
    reading_awaits_offset,
)
from tests.factories import ThermostatStandIn, make_state, trv_record

ENTITY_ID = "climate.me167"
OFFSET_ENTITY = "number.me167_offset"
TARGET = 22.0
LAST_WRITTEN = 18.0
RAW_READING = 16.0
LONG_AGO = READING_FOLLOWS_OFFSET_TIMEOUT_SECONDS + 60.0


def _host(
    *,
    reported: str | None = "0",
    changed_seconds_ago: float = LONG_AGO,
    reading_seconds_ago: float | None = None,
    reading: float = RAW_READING,
    room: float = 19.4,
    mode: CalibrationMode = CalibrationMode.DEFAULT,
    attributes: dict[str, Any] | None = None,
    **trv_fields: Any,
) -> ThermostatStandIn:
    """Return a room whose TRV was last written 18 K and reports ``reported``."""
    now = dt_util.utcnow()
    host = ThermostatStandIn()
    host.kernel_state = make_state()
    host.name = "better_thermostat"
    host.device_name = "Test BT"
    host.tolerance = 0.3
    host.attr_hvac_action = None
    host.hvac_action = HVACAction.HEATING
    host.room_temperature = room
    host.heat_target_temperature = TARGET
    state = (
        None
        if reported is None
        else State(
            OFFSET_ENTITY,
            reported,
            attributes or {},
            last_changed=now - timedelta(seconds=changed_seconds_ago),
        )
    )
    host.hass = MagicMock()
    host.hass.states.get = lambda requested: (
        state if requested == OFFSET_ENTITY else None
    )
    fields: dict[str, Any] = {
        "entity_id": ENTITY_ID,
        "adapter": mqtt,
        "advanced": {"calibration_mode": mode},
        "calibration": CalibrationOutput.LOCAL_BASED,
        "calibration_received": True,
        "local_temperature_calibration_entity": OFFSET_ENTITY,
        "current_temperature": reading,
        "last_calibration": LAST_WRITTEN,
        "local_calibration_step": 1.0,
        "min_local_calibration": -20.0,
        "max_local_calibration": 20.0,
        "target_temp_step": 0.5,
        "min_temp": 5.0,
        "max_temp": 35.0,
        "model_quirks": ME167,
        "internal_temperature_reported": (
            None
            if reading_seconds_ago is None
            else now - timedelta(seconds=reading_seconds_ago)
        ),
    }
    host.real_trvs = {ENTITY_ID: trv_record(**(fields | trv_fields))}
    return host


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(CalibrationMode.DEFAULT, 3.0), (CalibrationMode.AGGRESSIVE_CALIBRATION, 0.0)],
)
def test_the_offset_is_computed_from_the_one_the_device_reports(mode, expected):
    host = _host(mode=mode)
    assert calculate_calibration_local(host, ENTITY_ID) == pytest.approx(expected)
    # The record of the last command stays, so the write path still sees that
    # the device does not hold it.
    assert host.real_trvs[ENTITY_ID].last_calibration == LAST_WRITTEN


def test_a_lost_offset_is_not_written_again_inside_the_tolerance_band():
    host = _host(room=21.8, mode=CalibrationMode.AGGRESSIVE_CALIBRATION)
    assert calculate_calibration_local(host, ENTITY_ID) == pytest.approx(3.0)


def test_the_tolerance_band_holds_an_offset_the_device_still_has():
    host = _host(reported="18", room=21.8, mode=CalibrationMode.AGGRESSIVE_CALIBRATION)
    assert calculate_calibration_local(host, ENTITY_ID) == LAST_WRITTEN


@pytest.mark.parametrize("reported", [None, "unavailable", "unknown", "abc", "inf"])
def test_an_unreadable_report_leaves_the_last_command_as_the_base(reported):
    host = _host(reported=reported, reading=34.0)
    assert diverging_offset(host, host.real_trvs[ENTITY_ID]) is None
    assert calculate_calibration_local(host, ENTITY_ID) == pytest.approx(3.0)


@pytest.mark.parametrize(
    "fields",
    [
        {"calibration_received": False},
        {"calibration": CalibrationOutput.TARGET_TEMP_BASED},
        {"local_temperature_calibration_entity": None},
    ],
)
def test_no_divergence_without_a_settled_offset_command(fields):
    host = _host(**fields)
    assert diverging_offset(host, host.real_trvs[ENTITY_ID]) is None


def test_a_report_one_step_off_is_the_command():
    host = _host(reported="17")
    assert diverging_offset(host, host.real_trvs[ENTITY_ID]) is None


def test_the_offset_of_a_select_is_read_without_its_unit():
    host = _host(reported="1.5k")
    assert diverging_offset(host, host.real_trvs[ENTITY_ID]) == 1.5


@pytest.mark.parametrize("reading_seconds_ago", [None, 600.0])
def test_no_offset_is_computed_from_a_reading_older_than_the_change(
    reading_seconds_ago,
):
    """The reading still contains the 18 K the device no longer holds."""
    host = _host(
        changed_seconds_ago=10.0, reading_seconds_ago=reading_seconds_ago, reading=34.0
    )
    assert calculate_calibration_local(host, ENTITY_ID) is None


@pytest.mark.parametrize(
    "reading_seconds_ago", [5.0, 10.0 + SAME_REPORT_SECONDS / 2], ids=["after", "with"]
)
def test_a_reading_that_came_with_or_after_the_change_is_used(reading_seconds_ago):
    host = _host(changed_seconds_ago=10.0, reading_seconds_ago=reading_seconds_ago)
    assert calculate_calibration_local(host, ENTITY_ID) == pytest.approx(3.0)


@pytest.mark.parametrize(
    ("stamped", "awaited"), [(RAW_READING, True), (34.0, False), (None, False)]
)
def test_the_report_time_of_a_reading_not_stored_yet_ends_no_wait(stamped, awaited):
    """The stored reading is older than the one the report time belongs to."""
    host = _host(
        changed_seconds_ago=10.0,
        reading_seconds_ago=5.0,
        reading=34.0,
        internal_temperature_stamped=stamped,
    )
    assert reading_awaits_offset(host, host.real_trvs[ENTITY_ID]) is awaited


def test_the_wait_for_a_reading_ends():
    host = _host(
        changed_seconds_ago=READING_FOLLOWS_OFFSET_TIMEOUT_SECONDS + 1.0,
        reading_seconds_ago=3600.0,
    )
    assert calculate_calibration_local(host, ENTITY_ID) == pytest.approx(3.0)


@pytest.mark.parametrize(
    "fields", [{"local_temperature_calibration_entity": None}, {"reported": None}]
)
def test_nothing_is_awaited_without_an_offset_state(fields):
    host = _host(changed_seconds_ago=10.0, **fields)
    assert reading_awaits_offset(host, host.real_trvs[ENTITY_ID]) is False


def test_a_reading_held_back_by_the_debounce_is_awaited_past_the_timeout():
    """The stored reading is known to be outdated until the newer one is taken."""
    host = _host(
        reading_seconds_ago=LONG_AGO - 1.0, reading=34.0, internal_reread_pending=True
    )
    assert calculate_calibration_local(host, ENTITY_ID) is None


def test_a_device_that_shifts_its_setpoint_waits_for_no_reading():
    """Its reading does not contain the offset, so none has to follow it."""
    host = _host(changed_seconds_ago=10.0, reading=21.0, model_quirks=COZB0001)
    assert calculate_calibration_local(host, ENTITY_ID) is not None


def test_a_reserved_value_is_read_as_no_offset():
    host = _host(reported="-128", attributes={"reserved_values": {"-128": "off"}})
    assert diverging_offset(host, host.real_trvs[ENTITY_ID]) == 0.0
