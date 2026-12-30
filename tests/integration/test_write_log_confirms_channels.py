"""The diagnostics download shows when a TRV took a valve position or an offset.

Every case writes through the channel the control loop writes through, lets the
simulated TRV report, and reads the download a user attaches to an issue.
"""

from dataclasses import replace
from datetime import datetime
from typing import Any, cast

from homeassistant.components.number import NumberDeviceClass
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_mock_service

from custom_components.better_thermostat.adapters.delegate import (
    set_calibration_offset,
    set_hvac_mode,
    set_temperature,
    set_valve,
)
from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from tests.factories import release_device

from .conftest import (
    make_entry,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import (
    GENERIC_HEAT_TRV,
    MQTT_OFFSET_TRV,
    OFF_GRID_FAHRENHEIT_TRV,
    TADO_OFFSET_TRV,
    VALVE_TRV,
    ZHA_TRVZB_VALVE_DEGREES,
    ValveChannel,
)

TERMOWEB_OFFSET_TRV = replace(
    MQTT_OFFSET_TRV, name="termoweb_offset_trv", model="Heater"
)
"""A heater that subtracts the offset it holds, once its maker is TermoWeb."""

ZWA021_VALVE_TRV = replace(
    VALVE_TRV, name="zwa021_valve_trv", integration="zwave_js", model="ZWA021"
)
"""A head whose quirk writes the valve and names no entity that reports it."""

OFFSET_AND_VALVE_TRV = replace(
    MQTT_OFFSET_TRV,
    name="offset_and_valve_trv",
    valve_channel=ValveChannel.NUMBER_ENTITY,
)
"""A head calibrated through its offset that reports a valve position as well."""

DECONZ_OFFSET_TRV = replace(
    TADO_OFFSET_TRV, name="deconz_offset_trv", integration="deconz"
)
"""A head that shows its offset on its climate entity in hundredths of a Kelvin."""

FAHRENHEIT_OFFSET_TRV = replace(
    OFF_GRID_FAHRENHEIT_TRV,
    name="fahrenheit_offset_trv",
    offset_device_class=NumberDeviceClass.TEMPERATURE_DELTA,
    offset_unit=UnitOfTemperature.FAHRENHEIT,
)
"""A head whose calibration number counts in Fahrenheit degrees."""


async def _started(hass, trv):
    """Bring the room up and return its entry and thermostat at rest."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return entry, bt


async def _entries(hass, entry, entity_id, channel) -> list[dict[str, object]]:
    """Return the entries of a channel as the download shows them."""
    download = await async_get_config_entry_diagnostics(hass, entry)
    logs = cast(
        "dict[str, dict[str, dict[str, list[dict[str, object]]]]]",
        download["write_log"],
    )
    return logs[entity_id][channel]["entries"]


async def _last_entry(hass, entry, entity_id, channel) -> dict[str, object]:
    """Return the newest entry of a channel as the download shows it."""
    return (await _entries(hass, entry, entity_id, channel))[-1]


def _report(number, value: float) -> datetime:
    """Let the TRV report ``value`` on a number of its own, and say when."""
    number._attr_native_value = value
    number.async_write_ha_state()
    return dt_util.now()


def _position(hass, trv) -> tuple[float, float]:
    """Return the opening and the closing degree a TRVZB reports."""
    return (
        float(hass.states.get(trv.valve_opening_degree.entity_id).state),
        float(hass.states.get(trv.valve_closing_degree.entity_id).state),
    )


def _confirmed_between(
    logged, earliest: datetime, latest: datetime, *, field="confirmed_at"
) -> bool:
    confirmed_at = logged.get(field)
    return (
        confirmed_at is not None
        and earliest <= datetime.fromisoformat(confirmed_at) <= latest
    )


@pytest.mark.parametrize("fake_trv", [VALVE_TRV], indirect=True, ids=profile_id)
async def test_a_reported_valve_position_confirms_the_write(hass, fake_trv):
    """The confirmation carries the time of the report, not of the write."""
    entry, bt = await _started(hass, fake_trv)
    fake_trv.valve_number.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 63)
    written = await _last_entry(hass, entry, fake_trv.entity_id, "valve adapter")
    assert (written["value"], written.get("confirmed_at")) == (63, None)

    before = dt_util.now()
    after = _report(fake_trv.valve_number, 63.0)

    logged = await _last_entry(hass, entry, fake_trv.entity_id, "valve adapter")
    assert logged["value"] == 63
    assert _confirmed_between(logged, before, after)


@pytest.mark.parametrize(
    ("fake_trv", "maker", "on_the_wire"),
    [
        pytest.param(MQTT_OFFSET_TRV, None, 2.5, id="number"),
        pytest.param(TERMOWEB_OFFSET_TRV, "TermoWeb", -2.5, id="negated"),
        pytest.param(FAHRENHEIT_OFFSET_TRV, None, 4.5, id="fahrenheit"),
    ],
    indirect=["fake_trv"],
)
async def test_a_reported_offset_confirms_the_write(hass, fake_trv, maker, on_the_wire):
    """The TRV holds the offset in its own sign and unit, and still confirms it."""
    registry = dr.async_get(hass)
    entity = er.async_get(hass).async_get(fake_trv.entity_id)
    assert entity is not None and entity.device_id is not None
    registry.async_update_device(entity.device_id, manufacturer=maker)
    entry, bt = await _started(hass, fake_trv)
    number = fake_trv.offset_number
    number.drop_next_write = True
    assert await set_calibration_offset(bt, fake_trv.entity_id, 2.5)
    assert number.set_value_calls[-1] == pytest.approx(on_the_wire)
    written = await _last_entry(hass, entry, fake_trv.entity_id, "offset")
    assert "confirmed_at" not in written

    before = dt_util.now()
    after = _report(number, on_the_wire)

    logged = await _last_entry(hass, entry, fake_trv.entity_id, "offset")
    assert _confirmed_between(logged, before, after)


@pytest.mark.parametrize(
    ("fake_trv", "service", "shown", "confirmed"),
    [
        pytest.param(
            TADO_OFFSET_TRV,
            ("tado", "set_climate_temperature_offset"),
            {"offset_celsius": 2.5},
            True,
            id="tado",
        ),
        pytest.param(
            DECONZ_OFFSET_TRV,
            ("deconz", "configure"),
            {"offset": 250},
            True,
            id="deconz",
        ),
        pytest.param(
            DECONZ_OFFSET_TRV,
            ("deconz", "configure"),
            {"offset": 0},
            False,
            id="another-offset",
        ),
        pytest.param(
            DECONZ_OFFSET_TRV, ("deconz", "configure"), {}, False, id="no-offset"
        ),
        pytest.param(
            TADO_OFFSET_TRV,
            ("tado", "set_climate_temperature_offset"),
            {},
            False,
            id="tado-no-offset",
        ),
        pytest.param(
            DECONZ_OFFSET_TRV,
            ("deconz", "configure"),
            {"offset": "soon"},
            False,
            id="no-number",
        ),
        pytest.param(
            TADO_OFFSET_TRV,
            ("tado", "set_climate_temperature_offset"),
            {"offset_celsius": 2.5, "assumed_state": True},
            False,
            id="assumed",
        ),
    ],
    indirect=["fake_trv"],
)
async def test_an_offset_shown_on_the_climate_entity_confirms_the_write(
    hass, fake_trv, service, shown, confirmed
):
    """A TRV without an offset entity confirms through the state it does have."""
    async_mock_service(hass, *service)
    entry, bt = await _started(hass, fake_trv)
    assert await set_calibration_offset(bt, fake_trv.entity_id, 2.5)
    written = await _last_entry(hass, entry, fake_trv.entity_id, "offset")
    assert (written["value"], written.get("confirmed_at")) == (2.5, None)

    before = dt_util.now()
    fake_trv._attr_extra_state_attributes = {"reported": "again", **shown}
    fake_trv.async_write_ha_state()
    after = dt_util.now()

    logged = await _last_entry(hass, entry, fake_trv.entity_id, "offset")
    assert _confirmed_between(logged, before, after) is confirmed


@pytest.mark.parametrize(
    "fake_trv", [ZHA_TRVZB_VALVE_DEGREES], indirect=True, ids=profile_id
)
async def test_a_position_on_two_numbers_needs_the_report_of_both(hass, fake_trv):
    """One number alone leaves open whether the TRV took the whole position."""
    entry, bt = await _started(hass, fake_trv)
    opening, closing = fake_trv.valve_opening_degree, fake_trv.valve_closing_degree
    opening.drop_next_write = closing.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 63)

    _report(opening, 63.0)
    half = await _last_entry(hass, entry, fake_trv.entity_id, "valve override")
    assert (half["value"], half.get("confirmed_at")) == (63, None)

    before = dt_util.now()
    after = _report(closing, 37.0)
    logged = await _last_entry(hass, entry, fake_trv.entity_id, "valve override")
    assert _confirmed_between(logged, before, after)


@pytest.mark.parametrize(
    "fake_trv", [ZHA_TRVZB_VALVE_DEGREES], indirect=True, ids=profile_id
)
async def test_a_split_write_is_confirmed_by_its_last_position(hass, fake_trv):
    """The TRV opens a little before it closes, and only the close is the answer.

    It reports the close while the service call that carries it is under way.
    """
    entry, bt = await _started(hass, fake_trv)
    assert await set_valve(bt, fake_trv.entity_id, 60)
    assert await set_valve(bt, fake_trv.entity_id, 5)
    split = await _entries(hass, entry, fake_trv.entity_id, "valve override")
    assert [logged["value"] for logged in split[-2:]] == [60, 70]

    before = dt_util.now()
    assert await wait_for(hass, lambda: _position(hass, fake_trv) == (5.0, 95.0))
    await hass.async_block_till_done()

    split = await _entries(hass, entry, fake_trv.entity_id, "valve override")
    assert [logged["value"] for logged in split[-2:]] == [70, 5]
    assert _confirmed_between(split[-1], before, dt_util.now())


@pytest.mark.parametrize(
    ("fake_trv", "channel", "reported", "confirmed"),
    [
        pytest.param(VALVE_TRV, "valve adapter", 58.0, True, id="valve-at-tolerance"),
        pytest.param(VALVE_TRV, "valve adapter", 57.0, False, id="valve-below"),
        pytest.param(VALVE_TRV, "valve adapter", 69.0, False, id="valve-above"),
        pytest.param(MQTT_OFFSET_TRV, "offset", 2.0, True, id="offset-one-step"),
        pytest.param(MQTT_OFFSET_TRV, "offset", 1.5, False, id="offset-two-steps"),
    ],
    indirect=["fake_trv"],
)
async def test_the_control_loops_tolerance_decides_what_confirms(
    hass, fake_trv, channel, reported, confirmed
):
    """63 % and 2.5 K are written; the TRV reports what it made of them."""
    entry, bt = await _started(hass, fake_trv)
    number = fake_trv.valve_number or fake_trv.offset_number
    number.drop_next_write = True
    if channel == "offset":
        assert await set_calibration_offset(bt, fake_trv.entity_id, 2.5)
    else:
        assert await set_valve(bt, fake_trv.entity_id, 63)

    _report(number, reported)

    logged = await _last_entry(hass, entry, fake_trv.entity_id, channel)
    assert ("confirmed_at" in logged) is confirmed


@pytest.mark.parametrize("fake_trv", [VALVE_TRV], indirect=True, ids=profile_id)
async def test_a_position_never_reported_stays_unconfirmed(hass, fake_trv):
    """Neither the TRV's other reports nor an assumed state stand in for it."""
    entry, bt = await _started(hass, fake_trv)
    valve = fake_trv.valve_number
    valve.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 63)

    fake_trv._attr_native_current_temperature = 19.4
    fake_trv.async_write_ha_state()
    valve._attr_assumed_state = True
    _report(valve, 63.0)
    valve._attr_available = False
    valve.async_write_ha_state()

    logged = await _last_entry(hass, entry, fake_trv.entity_id, "valve adapter")
    assert (logged["value"], logged.get("confirmed_at")) == (63, None)


@pytest.mark.parametrize("scope", ["room", "trv"])
@pytest.mark.parametrize(
    ("fake_trv", "channel"),
    [
        pytest.param(VALVE_TRV, "valve adapter", id="valve"),
        pytest.param(MQTT_OFFSET_TRV, "offset", id="offset"),
        pytest.param(TADO_OFFSET_TRV, "offset", id="offset-on-climate"),
    ],
    indirect=["fake_trv"],
)
async def test_a_released_trv_confirms_nothing(hass, fake_trv, channel, scope):
    """What a released TRV reports is the user's doing."""
    async_mock_service(hass, "tado", "set_climate_temperature_offset")
    entry, bt = await _started(hass, fake_trv)
    number = fake_trv.valve_number or fake_trv.offset_number
    if number is not None:
        number.drop_next_write = True
    if channel == "offset":
        assert await set_calibration_offset(bt, fake_trv.entity_id, 2.5)
    else:
        assert await set_valve(bt, fake_trv.entity_id, 63)

    release_device(bt, fake_trv.entity_id, scope)
    if number is None:
        fake_trv._attr_extra_state_attributes = {"offset_celsius": 2.5}
        fake_trv.async_write_ha_state()
    else:
        _report(number, number.set_value_calls[-1])

    logged = await _last_entry(hass, entry, fake_trv.entity_id, channel)
    assert "confirmed_at" not in logged


def _entities_of(trv) -> list[Any]:
    numbers = [
        trv.valve_number,
        trv.offset_number,
        trv.valve_opening_degree,
        trv.valve_closing_degree,
    ]
    return [trv, *(number for number in numbers if number is not None)]


@pytest.mark.parametrize(
    ("fake_trv", "channel", "write", "value"),
    [
        pytest.param(GENERIC_HEAT_TRV, "temperature", set_temperature, 23.0),
        pytest.param(GENERIC_HEAT_TRV, "hvac_mode", set_hvac_mode, "heat"),
        pytest.param(MQTT_OFFSET_TRV, "offset", set_calibration_offset, 2.5),
        pytest.param(VALVE_TRV, "valve adapter", set_valve, 63),
        pytest.param(ZHA_TRVZB_VALVE_DEGREES, "valve override", set_valve, 63),
    ],
    indirect=["fake_trv"],
    ids=["setpoint", "mode", "offset", "valve", "valve-quirk"],
)
async def test_a_repeat_after_a_disconnection_is_confirmed_again(
    hass, fake_trv, channel, write, value
):
    """The first confirmation stays, and the last one shows the TRV is back."""
    entry, bt = await _started(hass, fake_trv)
    await write(bt, fake_trv.entity_id, value)
    fake_trv._attr_native_current_temperature = 19.3
    fake_trv.async_write_ha_state()
    first = await _last_entry(hass, entry, fake_trv.entity_id, channel)
    assert (first["value"], "confirmed_at" in first) == (value, True)

    for available in (False, True):
        for entity in _entities_of(fake_trv):
            entity._attr_available = available
            entity.async_write_ha_state()
    back_at = dt_util.now()
    await write(bt, fake_trv.entity_id, value)
    fake_trv._attr_native_current_temperature = 19.4
    for entity in _entities_of(fake_trv):
        entity.async_write_ha_state()

    again = await _last_entry(hass, entry, fake_trv.entity_id, channel)
    assert again["value"] == value
    assert cast("int", again["count"]) >= 2
    assert again["confirmed_at"] == first["confirmed_at"]
    assert _confirmed_between(again, back_at, dt_util.now(), field="last_confirmed_at")


@pytest.mark.parametrize(
    "fake_trv", [ZHA_TRVZB_VALVE_DEGREES], indirect=True, ids=profile_id
)
async def test_a_number_renamed_while_running_still_confirms(hass, fake_trv):
    """The write that goes to the new entity id is confirmed from there."""
    entry, bt = await _started(hass, fake_trv)
    assert await set_valve(bt, fake_trv.entity_id, 60)
    opening = fake_trv.valve_opening_degree
    er.async_get(hass).async_update_entity(
        opening.entity_id, new_entity_id="number.renamed_opening_degree"
    )
    await hass.async_block_till_done()
    opening.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 80)

    before = dt_util.now()
    after = _report(opening, 80.0)

    assert opening.entity_id == "number.renamed_opening_degree"
    logged = await _last_entry(hass, entry, fake_trv.entity_id, "valve override")
    assert logged["value"] == 80
    assert _confirmed_between(logged, before, after)


@pytest.mark.parametrize("fake_trv", [VALVE_TRV], indirect=True, ids=profile_id)
async def test_an_unloaded_thermostat_listens_no_more(hass, fake_trv):
    """A report after the unload reaches no log, also after one more write."""
    entry, bt = await _started(hass, fake_trv)
    fake_trv.valve_number.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 63)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    _report(fake_trv.valve_number, 63.0)
    fake_trv.valve_number.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 70)
    _report(fake_trv.valve_number, 70.0)

    log: Any = bt.real_trvs[fake_trv.entity_id].write_log.export()
    entries = log["valve adapter"]["entries"]
    assert [logged["value"] for logged in entries[-2:]] == [63, 70]
    assert not any("confirmed_at" in logged for logged in entries[-2:])


@pytest.mark.parametrize("fake_trv", [ZWA021_VALVE_TRV], indirect=True, ids=profile_id)
async def test_a_quirks_write_is_confirmed_by_the_adopted_valve_number(hass, fake_trv):
    """A quirk that names no entity leaves the answer to the TRV's own number."""
    async_mock_service(hass, "zwave_js", "set_value")
    entry, bt = await _started(hass, fake_trv)
    assert await set_valve(bt, fake_trv.entity_id, 63)
    written = await _last_entry(hass, entry, fake_trv.entity_id, "valve override")
    assert (written["value"], written.get("confirmed_at")) == (63, None)

    before = dt_util.now()
    after = _report(fake_trv.valve_number, 63.0)

    logged = await _last_entry(hass, entry, fake_trv.entity_id, "valve override")
    assert _confirmed_between(logged, before, after)


@pytest.mark.parametrize(
    "fake_trv", [OFFSET_AND_VALVE_TRV], indirect=True, ids=profile_id
)
async def test_a_position_nobody_wrote_is_not_logged(hass, fake_trv):
    """The TRV moves its own valve, which answers no write on any channel."""
    entry, bt = await _started(hass, fake_trv)
    fake_trv.offset_number.drop_next_write = True
    assert await set_calibration_offset(bt, fake_trv.entity_id, 2.5)

    _report(fake_trv.valve_number, 63.0)

    log = bt.real_trvs[fake_trv.entity_id].write_log.export()
    assert not {"valve override", "valve adapter"} & log.keys()
    logged = await _last_entry(hass, entry, fake_trv.entity_id, "offset")
    assert "confirmed_at" not in logged


@pytest.mark.parametrize("fake_trv", [VALVE_TRV], indirect=True, ids=profile_id)
async def test_a_number_the_trv_gave_up_confirms_nothing(hass, fake_trv):
    """An adapter can drop a valve number that no longer drives the valve."""
    entry, bt = await _started(hass, fake_trv)
    fake_trv.valve_number.drop_next_write = True
    assert await set_valve(bt, fake_trv.entity_id, 63)
    trv = bt.real_trvs[fake_trv.entity_id]
    trv.valve_position_entity = trv.valve_position_writable = None
    await set_temperature(bt, fake_trv.entity_id, 23.0)

    _report(fake_trv.valve_number, 63.0)

    logged = await _last_entry(hass, entry, fake_trv.entity_id, "valve adapter")
    assert (logged["value"], logged.get("confirmed_at")) == (63, None)
