"""The sleep valve tolerance is a number, and a sensor shows a valve at rest."""

from datetime import datetime
import math

from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest

from custom_components.better_thermostat.climate import (
    _configured_sleep_valve_tolerance,
)

from .conftest import (
    DOMAIN,
    click_through_the_options,
    counting_reloads,
    wait_for_startup,
)
from .device_profiles import VALVE_TRV
from .sleep_room import sleep_room

MODE = "tpi_calibration"


def _entity_id(hass, entry, platform: str, suffix: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{suffix}"
    )


def _number(hass, entry) -> str | None:
    return _entity_id(hass, entry, "number", "sleep_valve_tolerance")


def _sensor(hass, entry) -> str | None:
    return _entity_id(hass, entry, "binary_sensor", "valve_at_rest")


async def _set(hass, entry, value: float) -> None:
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number(hass, entry), "value": value},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_the_number_starts_at_one_kelvin(hass):
    """An entry without the setting rests its valve as well."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)
    entity_id = _number(hass, room.entry)
    assert entity_id is not None

    state = hass.states.get(entity_id)

    assert "sleep_valve_tolerance" not in room.entry.data
    assert float(state.state) == 1.0
    assert state.attributes["min"] == 0
    assert state.attributes["max"] == 3
    assert state.attributes["step"] == 0.5
    assert state.attributes["device_class"] == "temperature_delta"
    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None
    assert registered.entity_category == "config"


async def test_a_tolerance_too_small_to_rest_on_becomes_the_smallest(hass):
    """An action can send any value; the number shows what the valve rests by."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)

    await _set(hass, room.entry, 0.2)

    assert room.bt.sleep_valve_tolerance_kelvin == 0.5
    assert float(hass.states.get(_number(hass, room.entry)).state) == 0.5


async def test_both_need_the_sleep_preset(hass):
    """Without Sleep there is nothing the tolerance could keep still."""
    room = await sleep_room(
        hass, VALVE_TRV, calibration_mode=MODE, presets=("eco", "boost")
    )

    assert _number(hass, room.entry) is None
    assert _sensor(hass, room.entry) is None


async def test_a_setting_that_moves_nothing_keeps_the_time(hass):
    """A cold room whose valve is wide open already gets no correction."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE, room_celsius=14.0)
    await room.select("sleep")
    assert room.opening() == 100
    sensor = _sensor(hass, room.entry)
    first = hass.states.get(sensor).attributes["set_at"]

    await room.night(14.5, 15.0)

    assert hass.states.get(sensor).attributes["set_at"] == first


async def test_a_failed_room_sensor_ends_the_rest(hass):
    """The last reading of a dead sensor says nothing about the room."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)
    await room.select("sleep")
    sensor = _sensor(hass, room.entry)
    assert hass.states.get(sensor).state == "on"

    hass.states.async_set("sensor.room_temperature", "unavailable")
    await room.pass_time(minutes=20)

    assert room.bt.kernel_state.control_mode.mode == "sensor_fallback"
    assert hass.states.get(sensor).state == "off"


async def test_zero_frees_a_resting_valve_at_once(hass):
    """The change is stored, needs no reload and applies in the same night."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)
    await room.select("sleep")
    await room.night(17.2)
    held = room.opening()

    async with counting_reloads(hass, room.entry) as reloads:
        await _set(hass, room.entry, 0)
        await room.pass_time(minutes=6)

    assert reloads == []
    assert room.entry.options["sleep_valve_tolerance"] == 0
    assert room.opening() != held
    assert hass.states.get(_sensor(hass, room.entry)).state == "off"


async def test_the_sensor_shows_the_resting_valve_and_when_it_was_set(hass):
    """It turns on with Sleep and moves its time with each new setting."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)
    sensor = _sensor(hass, room.entry)
    assert hass.states.get(sensor).state == "off"
    assert hass.states.get(sensor).attributes["set_at"] is None

    await room.select("sleep")
    state = hass.states.get(sensor)
    assert state.state == "on"
    first = datetime.fromisoformat(state.attributes["set_at"])

    await room.night(17.2)
    assert hass.states.get(sensor).attributes["set_at"] == first.isoformat()

    await room.night(16.4)
    second = datetime.fromisoformat(hass.states.get(sensor).attributes["set_at"])
    assert second > first

    await room.select("eco")
    assert hass.states.get(sensor).state == "off"


@pytest.mark.parametrize("value", [-0.1, 3.1, math.inf])
async def test_a_tolerance_out_of_range_is_refused(hass, value):
    """Home Assistant keeps the number to its range."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)

    with pytest.raises(ServiceValidationError):
        await _set(hass, room.entry, value)

    assert room.bt.sleep_valve_tolerance_kelvin == 1.0


async def test_a_tolerance_that_is_no_number_is_ignored(hass):
    """NaN passes the range check, so the number refuses it itself."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)

    await _set(hass, room.entry, math.nan)

    assert "sleep_valve_tolerance" not in room.entry.options
    assert room.bt.sleep_valve_tolerance_kelvin == 1.0


async def test_a_system_in_fahrenheit_shows_the_difference_in_its_unit(hass):
    """One kelvin is 1.8 °F, without the offset of an absolute temperature."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)
    state = hass.states.get(_number(hass, room.entry))
    assert float(state.state) == 1.8
    assert state.attributes["step"] == pytest.approx(0.9)
    assert state.attributes["max"] == pytest.approx(5.4)

    await _set(hass, room.entry, 0.9)

    assert room.bt.sleep_valve_tolerance_kelvin == pytest.approx(0.5)


async def test_saving_the_options_keeps_the_tolerance(hass):
    """No step of the dialog shows the setting."""
    room = await sleep_room(hass, VALVE_TRV, calibration_mode=MODE)
    await _set(hass, room.entry, 1.5)

    await click_through_the_options(hass, room.entry)
    await wait_for_startup(hass, room.entry)

    assert room.entry.options["sleep_valve_tolerance"] == 1.5


@pytest.mark.parametrize(
    ("stored", "unit", "kelvin"),
    [
        (None, UnitOfTemperature.CELSIUS, 1.0),
        ("nonsense", UnitOfTemperature.CELSIUS, 1.0),
        ("nan", UnitOfTemperature.CELSIUS, 1.0),
        (0, UnitOfTemperature.CELSIUS, 0.0),
        ("0.5", UnitOfTemperature.CELSIUS, 0.5),
        (0.1, UnitOfTemperature.CELSIUS, 0.5),
        (0.7, UnitOfTemperature.CELSIUS, 0.7),
        (-2, UnitOfTemperature.CELSIUS, 0.0),
        (12, UnitOfTemperature.CELSIUS, 3.0),
        (1.8, UnitOfTemperature.FAHRENHEIT, 1.0),
        (0.5, UnitOfTemperature.FAHRENHEIT, 0.5),
        (None, UnitOfTemperature.FAHRENHEIT, 1.0),
    ],
)
def test_a_stored_tolerance_is_read_into_its_range(stored, unit, kelvin):
    """What an entry holds is data until it is read."""
    read = _configured_sleep_valve_tolerance(stored, "Test BT", unit)

    assert read == pytest.approx(kelvin)
