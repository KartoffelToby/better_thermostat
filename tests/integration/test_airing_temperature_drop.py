"""How far a room may cool during an airing is the user's setting.

The number lives on the device page and in the entry's settings, and the
running thermostat takes a new value at once, also for an open window.
"""

import math

from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory, UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
import pytest

from custom_components.better_thermostat.utils.const import CONF_AIRING_TEMPERATURE_DROP

from .conftest import (
    BT_ENTITY,
    HUMIDITY_ID,
    WINDOW_ID,
    build_devices,
    click_through_the_options,
    counting_reloads,
    make_entry,
    set_room_humidity,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .device_profiles import FAHRENHEIT_TRV, GENERIC_HEAT_TRV
from .test_airing import observations_taken

AIRING = "sensor.bt_test_airing"


async def _room(hass, temperature, *, unit_system=METRIC_SYSTEM, with_window=True):
    """Start a thermostat in a room of this temperature with the window closed."""
    hass.config.units = unit_system
    unit = unit_system.temperature_unit
    profile = (
        FAHRENHEIT_TRV if unit == UnitOfTemperature.FAHRENHEIT else GENERIC_HEAT_TRV
    )
    await build_devices(hass, profile)
    set_room_sensor(hass, temperature, unit)
    set_room_humidity(hass, 80)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(profile, with_window=with_window, with_humidity=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await hass.async_block_till_done()
    return entry, bt


def _registered(hass, entry) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        NUMBER_DOMAIN,
        "better_thermostat",
        f"{entry.entry_id}_{CONF_AIRING_TEMPERATURE_DROP}",
    )


def _number(hass, entry) -> str:
    entity_id = _registered(hass, entry)
    assert entity_id is not None
    return entity_id


async def _set(hass, entry, value: float) -> None:
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: _number(hass, entry), ATTR_VALUE: value},
        blocking=True,
    )
    await hass.async_block_till_done()


async def _report(hass, bt, temperature, unit=UnitOfTemperature.CELSIUS) -> None:
    set_room_sensor(hass, temperature, unit)
    await observations_taken(hass, bt)


async def _open_window(hass, bt) -> None:
    hass.states.async_set(WINDOW_ID, "on")
    await observations_taken(hass, bt)
    assert hass.states.get(AIRING).state == "airing"


async def test_a_room_that_has_cooled_by_4_k_is_finished(hass):
    """The reading that crosses the limit ends the airing, moisture or not."""
    _entry, bt = await _room(hass, 21.9)
    await _open_window(hass, bt)

    hass.states.async_set(HUMIDITY_ID, "70")
    await _report(hass, bt, 18.0)
    assert hass.states.get(AIRING).state == "airing"
    hass.states.async_set(HUMIDITY_ID, "60")
    await _report(hass, bt, 17.9)

    airing = hass.states.get(AIRING)
    assert airing.state == "finished"
    assert airing.attributes["reason"] == "temperature_drop"


async def test_a_new_limit_counts_for_the_open_window(hass):
    """The thermostat takes the limit without a reload and applies it at once."""
    entry, bt = await _room(hass, 21.0)
    shown = hass.states.get(_number(hass, entry))
    assert float(shown.state) == 4.0
    assert (shown.attributes["min"], shown.attributes["max"]) == (1.0, 10.0)
    assert shown.attributes["step"] == 0.5
    assert shown.attributes["device_class"] == "temperature_delta"
    registered = er.async_get(hass).async_get(_number(hass, entry))
    assert registered is not None
    assert registered.entity_category is EntityCategory.CONFIG

    await _open_window(hass, bt)
    await _report(hass, bt, 18.8)
    assert hass.states.get(AIRING).state == "airing"

    async with counting_reloads(hass, entry) as reloads:
        await _set(hass, entry, 2.0)

    assert hass.states.get(AIRING).state == "finished"
    assert reloads == []
    assert entry.runtime_data.climate is bt
    assert entry.options[CONF_AIRING_TEMPERATURE_DROP] == 2.0
    assert float(hass.states.get(_number(hass, entry)).state) == 2.0


async def test_a_value_out_of_range_changes_nothing(hass):
    """Home Assistant refuses a value out of range; the number refuses NaN."""
    entry, _bt = await _room(hass, 21.0)

    for refused in (0.5, 10.5):
        with pytest.raises(ServiceValidationError):
            await _set(hass, entry, refused)
    await _set(hass, entry, math.nan)

    assert CONF_AIRING_TEMPERATURE_DROP not in entry.options
    assert float(hass.states.get(_number(hass, entry)).state) == 4.0


async def test_there_is_no_number_without_a_window_sensor(hass):
    """Without a window contact there is no airing to limit."""
    entry, _bt = await _room(hass, 21.0, with_window=False)

    assert _registered(hass, entry) is None
    assert hass.states.get(BT_ENTITY) is not None


async def test_a_fahrenheit_system_shows_and_stores_fahrenheit(hass):
    """The limit is a difference: 4 K are 7.2 °F, and the room counts in kelvin."""
    unit = UnitOfTemperature.FAHRENHEIT
    entry, bt = await _room(hass, 70.0, unit_system=US_CUSTOMARY_SYSTEM)
    shown = hass.states.get(_number(hass, entry))
    assert float(shown.state) == 7.2
    assert (shown.attributes["min"], shown.attributes["max"]) == (1.8, 18.0)
    assert shown.attributes["step"] == 0.9
    assert shown.attributes["unit_of_measurement"] == unit

    await _set(hass, entry, 9.0)
    assert entry.options[CONF_AIRING_TEMPERATURE_DROP] == 9.0
    assert float(hass.states.get(_number(hass, entry)).state) == 9.0
    assert bt.config.airing_temperature_drop_kelvin == pytest.approx(5.0)

    await _open_window(hass, bt)
    await _report(hass, bt, 61.5, unit)
    assert hass.states.get(AIRING).state == "airing"
    await _report(hass, bt, 61.0, unit)
    assert hass.states.get(AIRING).state == "finished"


async def test_saving_the_options_leaves_the_limit_as_it_is(hass):
    """The options dialog neither adds the setting nor loses it."""
    entry, _bt = await _room(hass, 21.0)
    await click_through_the_options(hass, entry)
    await wait_for_startup(hass, entry)
    assert CONF_AIRING_TEMPERATURE_DROP not in entry.options
    assert float(hass.states.get(_number(hass, entry)).state) == 4.0

    await _set(hass, entry, 3.5)
    await click_through_the_options(hass, entry, tolerance=0.5)
    assert entry.options[CONF_AIRING_TEMPERATURE_DROP] == 3.5
    assert float(hass.states.get(_number(hass, entry)).state) == 3.5
