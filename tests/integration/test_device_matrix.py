"""End-to-end tests across the device forms the integration is used with.

The lifecycle tests drive one device from entry to write. These drive the
axes real devices differ on — the mode vocabulary, the setpoint grid, the
temperature unit, the calibration and valve channels, the device registry
entry and the role a device plays — and assert on what arrives at the
simulated device rather than on what Better Thermostat believes it sent.
"""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.climate import ClimateEntityFeature, HVACMode
from homeassistant.const import EVENT_CALL_SERVICE, UnitOfTemperature
from homeassistant.core import Context
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from .conftest import (
    BT_ENTITY,
    COOLER_RESEND,
    WRITE_BUDGET,
    assert_on_device_grid,
    assert_profile_adopted,
    build_devices,
    cooling_setpoint,
    make_entry,
    mode_commands,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import (
    AUTO_COOL_AC,
    AUTO_ONLY_TRV,
    DUAL_ROLE,
    ESPHOME_VALVE_TRV,
    FAHRENHEIT_TRV,
    GENERIC_HEAT_TRV,
    GROUP_SCENARIOS,
    HEAT_COOL_TRV,
    INTEGER_GRID_TRV,
    MQTT_OFFSET_TRV,
    OFF_GRID_FAHRENHEIT_TRV,
    RANGED_COOLER,
    ROLE_SCENARIOS,
    SEPARATE_COOLER,
    SHAPES_FROM_REPORTS,
    SINGLE_ROLE_PROFILES,
    SPARE_HEAT_TRV,
    SPARE_TRV_ID,
    TADO_OFFSET_TRV,
    TRV_ID,
    TUYA_OFFSET_TRV,
    VALVE_TRV,
    DeviceProfile,
    GroupScenario,
    RoleScenario,
    published_temperature,
    published_unit,
)


def _switched_off(profile: DeviceProfile) -> DeviceProfile:
    """Return the profile with the device sitting in off.

    A device already in the mode Better Thermostat wants receives no mode
    write at all, so on a device that was never commanded the absence of a
    write proves nothing. Starting from off makes the write the only way the
    device can reach its heating mode.
    """
    return replace(profile, hvac_mode=HVACMode.OFF)


@pytest.mark.parametrize(
    "fake_trv", SINGLE_ROLE_PROFILES, indirect=True, ids=profile_id
)
async def test_startup_adopts_the_device_capabilities(hass, fake_trv):
    """Startup reads back every capability the device publishes.

    The guard under every other row of the matrix: an axis whose values
    never reach the integration is an axis that proves nothing, and a
    device read too late looks like a device without capabilities.
    """
    profile = fake_trv.profile
    set_room_sensor(hass, profile.current_temperature, profile.temperature_unit)
    entry = make_entry(profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)

    assert_profile_adopted(bt, profile)


@pytest.mark.parametrize(
    ("fake_trv", "heat_auto_swapped"),
    [
        pytest.param(_switched_off(GENERIC_HEAT_TRV), False, id="generic_heat_trv"),
        pytest.param(_switched_off(HEAT_COOL_TRV), False, id="heat_cool_trv"),
        pytest.param(
            _switched_off(AUTO_COOL_AC), True, id="auto_cool_ac-heat_auto_swapped"
        ),
        pytest.param(
            _switched_off(AUTO_ONLY_TRV), True, id="auto_only_trv-heat_auto_swapped"
        ),
    ],
    indirect=["fake_trv"],
)
async def test_mode_write_reaches_a_device_that_offers_the_mode(
    hass, fake_trv, heat_auto_swapped
):
    """Switching the thermostat on writes a mode the device offers.

    Every device names its heating mode differently: plain heat, heat_cool,
    or the auto that the swap option declares to mean heat. Whichever it is,
    the device has to end up in it, so the observables are the write that
    arrived and the mode the device is left in.
    """
    profile = fake_trv.profile
    set_room_sensor(hass, 18.0)
    entry = make_entry(profile, heat_auto_swapped=heat_auto_swapped)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, profile)
    fake_trv.set_hvac_mode_calls.clear()

    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": BT_ENTITY, "hvac_mode": "heat"},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": BT_ENTITY, "temperature": 22.0},
        blocking=True,
    )

    assert await wait_for(hass, lambda: fake_trv.set_hvac_mode_calls)
    written = fake_trv.set_hvac_mode_calls[-1]
    assert written in profile.hvac_modes
    assert written != HVACMode.OFF
    assert hass.states.get(TRV_ID).state == written


@pytest.mark.parametrize(
    "fake_trv",
    [_switched_off(AUTO_COOL_AC), _switched_off(AUTO_ONLY_TRV)],
    indirect=True,
    ids=["auto_cool_ac", "auto_only_trv"],
)
async def test_device_without_an_offered_heating_mode_keeps_its_mode(
    hass, fake_trv, caplog
):
    """A device offering no heating mode is left alone and told about.

    Better Thermostat will not guess which of a device's modes heats: on a
    head that offers auto but no heat, auto may mean heating, and on an air
    conditioner offering the same list it means automatic heat/cool. So no
    mode command is dispatched at all, the device keeps the mode it had, and
    the user is pointed at the swap option that would resolve the ambiguity.
    The setpoint is unaffected by any of that and still arrives.

    The counterpart is the swapped parametrization of the mode-write test
    above: the same two devices do receive their heating mode once the entry
    declares what auto means.
    """
    profile = fake_trv.profile
    set_room_sensor(hass, 18.0)
    entry = make_entry(profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, profile)
    fake_trv.set_hvac_mode_calls.clear()
    dispatched = async_capture_events(hass, EVENT_CALL_SERVICE)

    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": BT_ENTITY, "hvac_mode": "heat"},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": BT_ENTITY, "temperature": 22.0},
        blocking=True,
    )
    # The setpoint arriving is the same control cycle that decided against
    # the mode, so by now the mode decision has been taken.
    assert await wait_for(hass, lambda: fake_trv.set_temperature_calls)

    assert mode_commands(dispatched, TRV_ID) == []
    assert fake_trv.set_hvac_mode_calls == []
    assert hass.states.get(TRV_ID).state == HVACMode.OFF
    assert_on_device_grid(fake_trv.set_temperature_calls[-1], profile)

    # The device is not silently abandoned: the one thing that would make it
    # controllable is named, once.
    declined = [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "ERROR" and "does not offer HVAC mode" in record.message
    ]
    assert len(declined) == 1
    assert TRV_ID in declined[0]
    assert "heat auto swapped" in declined[0]


@pytest.mark.parametrize(
    ("fake_trv", "requested", "expected_setpoint"),
    [
        pytest.param(GENERIC_HEAT_TRV, 20.5, 20.5, id="generic_heat_trv"),
        pytest.param(INTEGER_GRID_TRV, 20.5, 21.0, id="integer_grid_trv"),
        pytest.param(FAHRENHEIT_TRV, 68.5, 69.0, id="fahrenheit_trv"),
    ],
    indirect=["fake_trv"],
)
async def test_setpoint_rounds_to_the_device_grid(
    hass, fake_trv, requested, expected_setpoint
):
    """The setpoint arrives snapped to the grid the device publishes.

    The room sensor reads what the device reads, so the calibration is a
    no-op and the value under test is the target itself. A room demanding
    heat rounds it up onto the grid, so the whole-degree device receives
    the next full degree instead of a setpoint it is already sitting at.
    Target and setpoint are both in the unit the device is published in: on
    a Fahrenheit system the grid is whole degrees Fahrenheit, which is 5/9 K
    in the Celsius the rounding happens in.
    """
    profile = fake_trv.profile
    set_room_sensor(
        hass,
        published_temperature(profile, profile.current_temperature),
        published_unit(profile),
    )
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, fake_trv.profile)
    await hass.async_block_till_done()

    with patch(WRITE_BUDGET, 0.0):
        baseline = len(fake_trv.set_temperature_calls)
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "temperature": requested},
            blocking=True,
        )
        assert await wait_for(
            hass, lambda: len(fake_trv.set_temperature_calls) > baseline
        )

    assert fake_trv.set_temperature_calls[-1] == pytest.approx(expected_setpoint)


@pytest.mark.parametrize("fake_trv", [FAHRENHEIT_TRV], indirect=True, ids=profile_id)
async def test_fahrenheit_device_is_read_and_written_in_its_own_unit(hass, fake_trv):
    """A device on a Fahrenheit system publishes and receives Fahrenheit.

    The range and the reading are converted into Celsius on the way in and
    the step is scaled as the difference it is; the setpoint is converted
    back on the way out and lands on the device's own whole-degree grid. A
    Celsius-sized number would sit far below the device's range, and a value
    rounded before the conversion would sit off its grid.
    """
    profile = fake_trv.profile
    set_room_sensor(hass, 64.4, UnitOfTemperature.FAHRENHEIT)
    entry = make_entry(profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, profile)

    trv = bt.real_trvs[TRV_ID]
    # 41 and 86 °F, read as 41.5 and 85.5: a whole degree Fahrenheit may be
    # Home Assistant's rounding of the device's bound, so the bound is read
    # half a degree inward.
    assert trv.min_temp == pytest.approx(
        TemperatureConverter.convert(
            41.5, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
        )
    )
    assert trv.max_temp == pytest.approx(
        TemperatureConverter.convert(
            85.5, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
        )
    )
    assert trv.target_temp_step == pytest.approx(0.5556, abs=1e-3)

    assert await wait_for(hass, lambda: fake_trv.set_temperature_calls)
    written = fake_trv.set_temperature_calls[-1]
    assert profile.min_temp <= written <= profile.max_temp
    assert_on_device_grid(written, profile)


@pytest.mark.parametrize(
    "fake_trv",
    [MQTT_OFFSET_TRV, OFF_GRID_FAHRENHEIT_TRV],
    indirect=True,
    ids=profile_id,
)
async def test_offset_reaches_the_calibration_number_entity(hass, fake_trv):
    """A device with a calibration number is corrected through that entity.

    The channel only exists because the device carries a registry entry: the
    calibration entity is found by walking the device the head belongs to.

    The offset is a difference in Kelvin whatever unit the system publishes
    in: a room 2 K warmer than the device reads is corrected by 2, not by the
    3.6 the same difference measures in Fahrenheit.
    """
    profile = fake_trv.profile
    unit = published_unit(profile)
    device_reading = TemperatureConverter.convert(
        published_temperature(profile, profile.current_temperature),
        unit,
        UnitOfTemperature.CELSIUS,
    )
    expected_offset = 2.0
    room = TemperatureConverter.convert(
        device_reading + expected_offset, UnitOfTemperature.CELSIUS, unit
    )
    set_room_sensor(hass, room, unit)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, fake_trv.profile)

    # The calibration entity is zeroed once on startup, so the write under
    # test is the last one, never the only one.
    offset_number = fake_trv.offset_number
    assert await wait_for(
        hass,
        lambda: (
            offset_number.set_value_calls
            and offset_number.set_value_calls[-1] == pytest.approx(expected_offset)
        ),
    ), offset_number.set_value_calls
    assert float(hass.states.get(offset_number.entity_id).state) == pytest.approx(
        expected_offset
    )
    assert bt.real_trvs[TRV_ID].last_calibration == pytest.approx(expected_offset)


@pytest.mark.parametrize("fake_trv", [MQTT_OFFSET_TRV], indirect=True, ids=profile_id)
async def test_an_unanswered_offset_reopens_the_calibration_gate(hass, fake_trv):
    """A device that never confirms an offset is given up on, not waited on.

    The calibration channel writes under a gate that shuts the moment a
    command goes out and only reopens once the device is seen holding it. A
    head that swallows the command silently — the write is on the wire, the
    value never lands — would hold that gate shut for the lifetime of the
    entity and the offset would never be written again, however far the room
    drifted. So a command the device never answers is abandoned instead of
    waited on, and the device is left visibly diverged from what it was
    commanded, which is the state the reconciler acts on.
    """
    set_room_sensor(hass, 21.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, fake_trv.profile)
    trv = bt.real_trvs[TRV_ID]
    offset_number = fake_trv.offset_number
    assert await wait_for(hass, lambda: offset_number.set_value_calls)

    with patch(WRITE_BUDGET, 0.0):
        # The device swallows the offset the warmer room calls for.
        offset_number.drop_next_write = True
        baseline = len(offset_number.set_value_calls)
        set_room_sensor(hass, 23.0)
        assert await wait_for(
            hass, lambda: len(offset_number.set_value_calls) > baseline
        )

        # The command went out and the device kept the value it had.
        lost = offset_number.set_value_calls[-1]
        assert trv.last_calibration == pytest.approx(lost)
        assert float(hass.states.get(offset_number.entity_id).state) != pytest.approx(
            lost
        )

        # It is abandoned rather than waited on forever.
        assert await wait_for(hass, lambda: trv.calibration_received)

    # Better Thermostat still holds a command the device never took, so the
    # divergence the reconciler compares against is a real one.
    reported = float(hass.states.get(offset_number.entity_id).state)
    assert trv.last_calibration != pytest.approx(reported)


@pytest.mark.parametrize("fake_trv", [TUYA_OFFSET_TRV], indirect=True, ids=profile_id)
async def test_an_offset_write_leaves_the_mode_and_the_target_alone(hass, fake_trv):
    """Writing an offset to a head that kept its mode sends it no mode.

    A head that falls back to a setpoint of its own whenever it is told a
    mode would report that setpoint after the offset write, and the room
    would take it for a turn at the device. The room keeps the target the
    user set, and the head keeps the setpoint Better Thermostat gave it.
    """
    set_room_sensor(hass, 20.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, fake_trv.profile)
    trv = bt.real_trvs[TRV_ID]
    offset_number = fake_trv.offset_number
    assert offset_number is not None

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "temperature": 21.0},
            blocking=True,
        )
        assert await wait_for(hass, lambda: fake_trv.native_target_temperature == 21.0)
        fake_trv.set_hvac_mode_calls.clear()

        baseline = len(offset_number.set_value_calls)
        set_room_sensor(hass, 22.5)
        assert await wait_for(
            hass, lambda: len(offset_number.set_value_calls) > baseline
        )
        assert await wait_for(
            hass, lambda: not bt.ignore_states and trv.calibration_received
        )
        assert await wait_for(
            hass,
            lambda: (
                not any(
                    task.get_name().startswith("bt_trigger_trv_change")
                    for task in bt._owned_tasks
                )
            ),
        )

    assert fake_trv.set_hvac_mode_calls == []
    assert bt.heat_target_temperature == 21.0
    assert fake_trv.hvac_mode == HVACMode.HEAT_COOL
    assert fake_trv.native_target_temperature == 21.0


@pytest.mark.parametrize("fake_trv", [TADO_OFFSET_TRV], indirect=True, ids=profile_id)
async def test_offset_reaches_the_ecosystem_service(hass, fake_trv):
    """A device without a calibration entity is corrected by a service call."""
    offset_calls = async_mock_service(hass, "tado", "set_climate_temperature_offset")
    room = 21.0
    expected_offset = room - fake_trv.profile.current_temperature
    set_room_sensor(hass, room)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, fake_trv.profile)

    assert await wait_for(hass, lambda: offset_calls)
    payload = offset_calls[-1].data
    assert payload["entity_id"] == TRV_ID
    assert payload["offset"] == pytest.approx(expected_offset)


@pytest.mark.parametrize(
    "fake_trv", [VALVE_TRV, ESPHOME_VALVE_TRV], indirect=True, ids=profile_id
)
async def test_valve_percentage_reaches_the_valve_number_entity(hass, fake_trv):
    """A valve-driven device is controlled by percentage, not by setpoint.

    The percentage follows the demand rather than the target: a room that is
    already warm enough leaves the valve shut, and a room calling for heat
    opens it. Both ends arrive at the number entity on the device.
    """
    set_room_sensor(hass, 21.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, fake_trv.profile)

    valve_number = fake_trv.valve_number
    assert await wait_for(hass, lambda: valve_number.set_value_calls)
    assert valve_number.set_value_calls[-1] == pytest.approx(0.0)

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "temperature": 24.0},
            blocking=True,
        )
        assert await wait_for(
            hass, lambda: any(value > 0 for value in valve_number.set_value_calls)
        )

    opened = valve_number.set_value_calls[-1]
    assert 0.0 < opened <= 100.0
    assert float(hass.states.get(valve_number.entity_id).state) == pytest.approx(opened)
    assert bt.real_trvs[TRV_ID].last_valve_percent == pytest.approx(opened)


@pytest.mark.parametrize("fake_trv", [VALVE_TRV], indirect=True, ids=profile_id)
async def test_a_valve_closes_while_the_device_reports_no_temperature(hass, fake_trv):
    """The valve follows the room while the device reports no reading of its own.

    The percentage is sized from the room sensor; the device's internal
    temperature only feeds the setpoint. A device that publishes no reading
    of its own must not leave the valve where it was when the room warms up.
    """
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    valve_number = fake_trv.valve_number

    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "temperature": 22.0},
            blocking=True,
        )
        assert await wait_for(
            hass,
            lambda: (
                valve_number.set_value_calls and valve_number.set_value_calls[-1] > 0
            ),
        )

        fake_trv._attr_native_current_temperature = None
        fake_trv.async_write_ha_state()
        assert await wait_for(
            hass, lambda: bt.real_trvs[TRV_ID].current_temperature is None
        )

        set_room_sensor(hass, 24.0)
        assert await wait_for(
            hass, lambda: valve_number.set_value_calls[-1] == pytest.approx(0.0)
        ), valve_number.set_value_calls

    assert float(hass.states.get(valve_number.entity_id).state) == pytest.approx(0.0)


async def test_options_flow_swaps_the_thermostat_to_a_device_less_entity(hass):
    """The configured thermostat can be swapped for an entity without a device.

    A device-less climate entity resolves to no manufacturer and no model, so
    the options flow has to fall back to the model it carries itself. It is
    the one path where the flow — not the climate entity — is the object model
    resolution is asked about, and the swap is what puts a TRV on it that the
    entry has never seen.
    """
    await build_devices(hass, GENERIC_HEAT_TRV, SPARE_HEAT_TRV)
    set_room_sensor(hass, 18.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["step_id"] == "user"

    swapped = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {
            "name": entry.options["name"],
            "thermostat": [SPARE_TRV_ID],
            "temperature_sensor": entry.options["temperature_sensor"],
        },
    )

    assert swapped["step_id"] == "advanced"
    assert swapped["description_placeholders"]["trv"] == SPARE_TRV_ID


@pytest.mark.parametrize(
    "device_role",
    [
        pytest.param(SEPARATE_COOLER, id="separate_cooler"),
        pytest.param(RANGED_COOLER, id="ranged_cooler"),
        pytest.param(DUAL_ROLE, id="dual_role"),
    ],
    indirect=True,
)
async def test_cooling_demand_reaches_the_cooler(hass, device_role):
    """A room above the cooling target leaves the cooler cooling.

    Both throttles are opened: the write budget paces the thermostat channel
    and the resend interval paces the cooler channel, and the demand appears
    within the window of both.
    """
    cooler = device_role.cooler
    set_room_sensor(hass, 27.0)
    entry = make_entry(device_role.scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, device_role.scenario.trv)

    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "target_temp_low": 19.0, "target_temp_high": 23.0},
            blocking=True,
        )
        assert await wait_for(hass, lambda: "cool" in cooler.set_hvac_mode_calls)
        assert await wait_for(hass, lambda: cooler.set_temperature_calls)

    assert hass.states.get(cooler.entity_id).state == HVACMode.COOL
    written = cooler.set_temperature_calls[-1]
    assert cooling_setpoint(written) == pytest.approx(23.0)

    # The payload follows what the device accepts: a cooler that publishes
    # only a band rejects a plain setpoint outright, so the cooling target
    # has to arrive as the upper bound of one.
    takes_a_setpoint = bool(
        cooler.profile.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    )
    assert isinstance(written, dict) is not takes_a_setpoint


@pytest.mark.parametrize(
    ("description", "shape"),
    [
        pytest.param(description, shape, id=description)
        for description, shape in sorted(SHAPES_FROM_REPORTS.items())
    ],
)
def test_every_reported_shape_is_still_in_the_matrix(description, shape):
    """A shape a user reported stays in the matrix the suite runs over.

    The regression test written for a report covers the one path the bug sat
    on. What keeps the shape covered afterwards is its membership here: drop a
    profile from the matrix and every parametrized test quietly stops running
    against it, with nothing failing to say so.
    """
    if isinstance(shape, GroupScenario):
        matrix = GROUP_SCENARIOS
    elif isinstance(shape, RoleScenario):
        matrix = ROLE_SCENARIOS
    else:
        matrix = SINGLE_ROLE_PROFILES

    assert shape in matrix, f"{description} is no longer part of the matrix"


HEAT_AND_AUTO_TRV = replace(
    GENERIC_HEAT_TRV,
    name="heat_and_auto_trv",
    hvac_modes=(HVACMode.HEAT, HVACMode.AUTO, HVACMode.OFF),
)
"""A head offering heat and, besides it, an auto mode that runs its own schedule."""


@pytest.mark.parametrize(
    "room_mode", [HVACMode.HEAT, HVACMode.OFF], ids=["heating", "off"]
)
@pytest.mark.parametrize("fake_trv", [HEAT_AND_AUTO_TRV], indirect=True, ids=profile_id)
async def test_an_unswapped_device_turned_to_auto_is_put_back_into_the_room_mode(
    hass, fake_trv, room_mode
):
    """A device turned to auto without the swap option returns to the room's mode.

    Without the swap option auto names neither heating nor off, so the room
    keeps the mode it had, and the next control cycle writes that mode back
    to the device.
    """
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {"entity_id": BT_ENTITY, "hvac_mode": room_mode},
            blocking=True,
        )
        assert await wait_for(
            hass, lambda: fake_trv.hvac_mode == room_mode and not bt.ignore_states
        )
    fake_trv.set_hvac_mode_calls.clear()

    # A turn at the device reaches Home Assistant as a state the device
    # publishes under a context of its own.
    fake_trv._attr_hvac_mode = HVACMode.AUTO
    fake_trv.async_set_context(Context())
    fake_trv.async_write_ha_state()
    await hass.async_block_till_done()
    assert await wait_for(
        hass,
        lambda: (
            not any(
                task.get_name().startswith("bt_trigger_trv_change")
                for task in bt._owned_tasks
            )
        ),
    )

    assert bt.bt_hvac_mode == room_mode
    assert hass.states.get(BT_ENTITY).state == room_mode

    with patch(WRITE_BUDGET, 0.0):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        assert await wait_for(hass, lambda: fake_trv.set_hvac_mode_calls)

    assert fake_trv.set_hvac_mode_calls == [room_mode]
    assert hass.states.get(TRV_ID).state == room_mode
    assert bt.bt_hvac_mode == room_mode
