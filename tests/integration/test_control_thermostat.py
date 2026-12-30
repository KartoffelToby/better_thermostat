"""A control thermostat and the room's heating target show the same value.

A turn at the control thermostat sets the room's target, a target that moves by
any other path is shown on the control thermostat, and the control thermostat's
answer to a write is not taken for a turn.
"""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.better_thermostat.core.target_change import ChangeCause
from custom_components.better_thermostat.events.control_thermostat import (
    MAX_UNANSWERED_WRITES,
    sync_control_thermostat,
)
from custom_components.better_thermostat.utils.const import (
    CONF_CONTROL_THERMOSTAT,
    CONF_THERMOSTAT,
)
from custom_components.better_thermostat.utils.helpers import entry_settings

from .conftest import (
    BT_ENTITY,
    SENSOR_ID,
    WRITE_BUDGET,
    SimulatedClimate,
    accepted_form,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import FAHRENHEIT_TRV, GENERIC_HEAT_TRV, DeviceProfile
from .presence_room import AWAY_TARGET, COMFORT_TARGET, automation_call, presence_room
from .setup_mode import open_full_user_form

CONTROL_ID = "climate.fake_control_thermostat"

# A wall thermostat with a wider range than the room's TRV, on half degrees.
CONTROL = DeviceProfile(
    name="control_thermostat",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id=CONTROL_ID,
    entity_name="fake control thermostat",
    hvac_modes=(HVACMode.HEAT, HVACMode.OFF),
    hvac_mode=HVACMode.HEAT,
    min_temp=4.5,
    max_temp=30.5,
    target_temperature_step=0.5,
    current_temperature=20.0,
    target_temperature=17.0,
)

# A control thermostat whose range ends inside the room's.
NARROW_CONTROL = replace(
    CONTROL, name="narrow_control_thermostat", min_temp=10.0, max_temp=25.0
)

# A wall thermostat that also runs a schedule of its own.
SCHEDULED_CONTROL = replace(
    CONTROL,
    name="scheduled_control_thermostat",
    hvac_modes=(HVACMode.HEAT, HVACMode.AUTO, HVACMode.OFF),
)

DEGRADED_CHECK = (
    "custom_components.better_thermostat.climate.check_and_update_degraded_mode"
)

# A control thermostat on a Fahrenheit system, on whole degrees like the TRV.
FAHRENHEIT_CONTROL = replace(
    FAHRENHEIT_TRV,
    name="fahrenheit_control_thermostat",
    entity_id=CONTROL_ID,
    entity_name="fake control thermostat",
    min_temp=40.0,
    max_temp=87.0,
    target_temperature=63.0,
)


async def _room(
    hass,
    trv_profile: DeviceProfile = GENERIC_HEAT_TRV,
    control_profile: DeviceProfile = CONTROL,
):
    """Set up a room with one TRV and a control thermostat, and let it settle."""
    device, control = await build_devices(hass, trv_profile, control_profile)
    set_room_sensor(hass, 19.0)
    template = make_entry(trv_profile)
    entry = MockConfigEntry(
        domain=template.domain,
        title=template.title,
        data={**template.data, CONF_CONTROL_THERMOSTAT: CONTROL_ID},
        version=template.version,
        minor_version=template.minor_version,
    )
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await wait_for(hass, lambda: _shown(control) == _published_target(hass))
    return bt, device, control


def _published_target(hass) -> float | None:
    """Return the room's target as the thermostat publishes it."""
    state = hass.states.get(BT_ENTITY)
    return None if state is None else state.attributes.get("temperature")


def _shown(control: SimulatedClimate) -> float | None:
    return control.target_temperature


async def _turn(
    hass,
    control: SimulatedClimate,
    temperature: float | None,
    context: Context | None = None,
) -> None:
    """Turn the control thermostat's dial, or let ``context`` set it."""
    with patch(WRITE_BUDGET, 0.0):
        control._attr_native_target_temperature = temperature
        control.async_set_context(context or Context())
        control.async_write_ha_state()
        await hass.async_block_till_done()


async def _set_target(hass, temperature: float) -> None:
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: BT_ENTITY, "temperature": temperature},
            blocking=True,
        )
        await hass.async_block_till_done()


async def test_the_control_thermostat_shows_the_target_from_the_start(hass):
    bt, _, control = await _room(hass)

    assert _shown(control) == bt.heat_target_temperature


async def test_a_new_target_is_shown_on_the_control_thermostat(hass):
    bt, _, control = await _room(hass)

    await _set_target(hass, 22.5)

    assert await wait_for(hass, lambda: _shown(control) == 22.5)
    assert bt.heat_target_temperature == 22.5


async def test_a_turn_at_the_control_thermostat_sets_the_room(hass):
    bt, device, control = await _room(hass)
    # The TRV's setpoint is calibrated, so it is compared with its own past.
    before = device.target_temperature
    assert before is not None

    with patch(WRITE_BUDGET, 0.0):
        await _turn(hass, control, 23.0)
        assert await wait_for(
            hass, lambda: (device.target_temperature or before) > before
        )

    assert bt.heat_target_temperature == 23.0
    change = bt.target_changes.latest
    assert change is not None
    assert change.cause is ChangeCause.CONTROL_THERMOSTAT
    assert change.entity_id == CONTROL_ID


async def test_a_turn_off_the_preset_temperature_leaves_the_preset(hass):
    """A turn is a manual target like one set through the thermostat entity."""
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)
    bt.preset_mgr.update_temperature("away", 16.0)
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_PRESET_MODE,
            {ATTR_ENTITY_ID: BT_ENTITY, "preset_mode": "away"},
            blocking=True,
        )
    assert await wait_for(hass, lambda: _shown(control) == 16.0)

    await _turn(hass, control, 22.0)

    state = hass.states.get(BT_ENTITY)
    assert state is not None
    assert (state.attributes["preset_mode"], state.attributes["temperature"]) == (
        "none",
        22.0,
    )


async def test_a_late_answer_to_an_earlier_write_is_not_a_turn(hass):
    """A device may answer two writes in a row late, in order, under no context."""
    bt, _, control = await _room(hass)
    # The device takes both writes and publishes neither on its own.
    with patch.object(control, "async_set_temperature"):
        await _set_target(hass, 21.0)
        await _set_target(hass, 23.0)

    await _turn(hass, control, 21.0)
    await _turn(hass, control, 23.0)

    assert bt.heat_target_temperature == 23.0


async def test_a_turn_back_to_an_answered_write_sets_the_room(hass):
    """An answer retires its write, so the same value is a turn afterwards."""
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)
    await _set_target(hass, 23.0)
    assert await wait_for(hass, lambda: _shown(control) == 23.0)

    await _turn(hass, control, 21.0)

    assert bt.heat_target_temperature == 21.0


async def test_an_attribute_refresh_is_not_a_turn(hass):
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)
    before = bt.target_changes.latest

    control._attr_native_current_temperature = 24.0
    control.async_write_ha_state()
    await hass.async_block_till_done()

    assert bt.heat_target_temperature == 21.0
    assert bt.target_changes.latest is before


async def test_a_control_thermostat_that_returns_is_given_the_target(hass):
    bt, _, control = await _room(hass)
    control._attr_available = False
    control.async_write_ha_state()
    await hass.async_block_till_done()
    await _set_target(hass, 22.0)

    control._attr_available = True
    control.async_write_ha_state()

    assert await wait_for(hass, lambda: _shown(control) == 22.0)
    assert bt.heat_target_temperature == 22.0


async def test_a_value_outside_the_room_range_is_corrected_on_the_device(hass):
    """The control thermostat goes down to 4.5, the room only to its TRV's minimum."""
    bt, _, control = await _room(hass)

    await _turn(hass, control, 4.5)

    assert await wait_for(hass, lambda: bt.heat_target_temperature == bt.bt_min_temp)
    assert await wait_for(hass, lambda: _shown(control) == bt.bt_min_temp)


async def test_a_target_outside_the_device_range_is_shown_at_its_bound(hass):
    """Home Assistant refuses a setpoint outside the range the device publishes."""
    bt, _, control = await _room(hass, control_profile=NARROW_CONTROL)

    await _set_target(hass, 26.0)
    assert await wait_for(hass, lambda: _shown(control) == NARROW_CONTROL.max_temp)
    await _set_target(hass, 8.0)
    assert await wait_for(hass, lambda: _shown(control) == NARROW_CONTROL.min_temp)

    assert bt.heat_target_temperature == 8.0


@pytest.mark.parametrize(("target", "shown"), [(7.0, 10.5), (28.0, 24.5)])
async def test_a_bound_between_two_steps_is_shown_on_the_step_inside_it(
    hass, target, shown
):
    """A device whose range ends off its own step is still written on the step."""
    off_step = replace(CONTROL, name="off_step_control", min_temp=10.2, max_temp=24.8)
    _, _, control = await _room(hass, control_profile=off_step)

    await _set_target(hass, target)

    assert await wait_for(hass, lambda: _shown(control) == shown)


@pytest.mark.parametrize("target", [24.7, 28.0])
async def test_a_bound_on_a_fine_step_is_shown_as_it_is(hass, target):
    """A tenth of a degree is no exact number, and the bound is still on the step."""
    fine = replace(
        CONTROL, name="fine_control", max_temp=24.7, target_temperature_step=0.1
    )
    fine_trv = replace(
        GENERIC_HEAT_TRV, name="fine_trv", configured_target_temperature_step="0.1"
    )
    _, _, control = await _room(hass, fine_trv, fine)

    await _set_target(hass, target)

    assert await wait_for(hass, lambda: _shown(control) == 24.7)


async def test_a_fahrenheit_device_without_a_step_stays_inside_its_range(hass):
    """A device with no usable step is written on whole degrees Fahrenheit."""
    no_step = replace(FAHRENHEIT_CONTROL, min_temp=50.1, target_temperature_step=0.0)
    fine_trv = replace(
        FAHRENHEIT_TRV,
        name="fine_fahrenheit_trv",
        configured_target_temperature_step="0.1",
    )
    _, _, control = await _room(hass, fine_trv, no_step)

    await _set_target(hass, 46.0)

    assert await wait_for(hass, lambda: _shown(control) == 51.0)


async def test_a_report_without_a_setpoint_is_not_a_turn(hass):
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)

    await _turn(hass, control, None)

    assert bt.heat_target_temperature == 21.0


async def test_a_refused_write_leaves_the_room_on_its_target(hass):
    bt, _, control = await _room(hass)

    with patch.object(
        control, "async_set_temperature", side_effect=HomeAssistantError("no")
    ):
        await _set_target(hass, 22.0)

    assert bt.heat_target_temperature == 22.0
    assert _shown(control) != 22.0


async def test_the_reconciliation_tick_repeats_a_write_the_device_lost(hass):
    """No control cycle writes the control thermostat, so the tick has to."""
    bt, _, control = await _room(hass)
    with patch.object(
        control, "async_set_temperature", side_effect=HomeAssistantError("no")
    ):
        await _set_target(hass, 22.0)
    assert _shown(control) != 22.0

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()

    assert await wait_for(hass, lambda: _shown(control) == 22.0)
    assert bt.heat_target_temperature == 22.0


async def test_a_device_that_never_shows_the_target_is_not_written_for_ever(hass):
    """A locked device takes the call and keeps its value; each write costs radio."""
    _, _, control = await _room(hass)
    with patch.object(control, "async_set_temperature") as write:
        await _set_target(hass, 22.0)
        for _ in range(MAX_UNANSWERED_WRITES + 2):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
            await hass.async_block_till_done()

    assert write.await_count == MAX_UNANSWERED_WRITES


async def test_a_setpoint_reported_while_off_is_not_a_turn(hass):
    """An integration shows a placeholder setpoint for a device that is off."""
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)

    control._attr_hvac_mode = HVACMode.OFF
    await _turn(hass, control, 4.5)

    assert bt.heat_target_temperature == 21.0
    assert _shown(control) == 4.5


async def test_a_device_switched_on_again_is_given_the_target(hass):
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)
    control._attr_hvac_mode = HVACMode.OFF
    await _turn(hass, control, 4.5)

    control._attr_hvac_mode = HVACMode.HEAT
    await _turn(hass, control, 12.0)

    assert await wait_for(hass, lambda: _shown(control) == 21.0)
    assert bt.heat_target_temperature == 21.0


async def _write_until_the_limit(hass, control: SimulatedClimate) -> None:
    """Let a device take every write of a new target and show none of them."""
    with patch.object(control, "async_set_temperature") as write:
        await _set_target(hass, 22.0)
        for _ in range(MAX_UNANSWERED_WRITES):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
            await hass.async_block_till_done()
    assert write.await_count == MAX_UNANSWERED_WRITES


async def test_a_device_switched_on_again_is_written_past_the_write_limit(hass):
    """A device that ignored its writes may take them once it is on again."""
    _, _, control = await _room(hass)
    await _write_until_the_limit(hass, control)
    control._attr_hvac_mode = HVACMode.OFF
    await _turn(hass, control, 4.5)

    control._attr_hvac_mode = HVACMode.HEAT
    await _turn(hass, control, 12.0)

    assert await wait_for(hass, lambda: _shown(control) == 22.0)


async def test_a_change_between_heat_and_auto_keeps_the_write_limit(hass):
    """Only a device that was off starts over; a schedule switches often."""
    _, _, control = await _room(hass, control_profile=SCHEDULED_CONTROL)
    await _write_until_the_limit(hass, control)

    with patch.object(control, "async_set_temperature") as write:
        control._attr_hvac_mode = HVACMode.AUTO
        await _turn(hass, control, 12.0)

    assert write.await_count == 0


async def test_a_report_under_the_context_of_a_write_is_not_a_turn(hass):
    """Home Assistant keeps a call's context on the entity for some seconds.

    A turn in that time cannot be told from a device correcting what it was
    written, so it is left to the reconciliation tick.
    """
    bt, _, control = await _room(hass)
    await _set_target(hass, 21.0)
    assert await wait_for(hass, lambda: _shown(control) == 21.0)
    context_of_the_write = hass.states.get(CONTROL_ID).context

    with patch.object(bt, "async_set_context") as answered_calls:
        await _turn(hass, control, 23.0, context=context_of_the_write)

    assert bt.heat_target_temperature == 21.0
    # The answer to the write is no call the thermostat answers either.
    assert context_of_the_write not in [
        call.args[0] for call in answered_calls.call_args_list
    ]


async def test_an_answer_off_the_written_value_is_not_a_turn(hass):
    """A device that holds another value than it was written is not turned."""
    bt, _, control = await _room(hass)

    async def hold_two_degrees_less(**kwargs):
        control._attr_native_target_temperature = kwargs["temperature"] - 2.0
        control.async_write_ha_state()

    with patch.object(
        control, "async_set_temperature", side_effect=hold_two_degrees_less
    ):
        await _set_target(hass, 22.0)

    assert _shown(control) == 20.0
    assert bt.heat_target_temperature == 22.0


async def test_a_correction_after_an_optimistic_answer_is_not_a_turn(hass):
    """An integration may show the written value first and the device's after."""
    bt, _, control = await _room(hass)

    async def show_it_then_two_degrees_less(**kwargs):
        for shown in (kwargs["temperature"], kwargs["temperature"] - 2.0):
            control._attr_native_target_temperature = shown
            control.async_write_ha_state()

    with patch.object(
        control, "async_set_temperature", side_effect=show_it_then_two_degrees_less
    ):
        await _set_target(hass, 22.0)

    assert _shown(control) == 20.0
    assert bt.heat_target_temperature == 22.0


async def test_a_write_leaves_a_running_cycle_its_cause(hass):
    """A cycle that runs again names the cause it answers as the parent."""
    bt, _, control = await _room(hass)
    with patch.object(control, "async_set_temperature"):
        await _set_target(hass, 22.0)
        cause = Context()
        bt.command_contexts.note_origin(cause)
        cycle = bt.command_contexts.open()

        await sync_control_thermostat(bt)

    assert bt.command_contexts.cause_of(cycle) is cause


async def test_two_turns_are_taken_in_the_order_they_arrive(hass):
    """The second turn is the one the room keeps, whatever holds the first up."""
    bt, _, control = await _room(hass)
    first_check_held = asyncio.Event()
    checks = 0

    async def hold_the_first_check(*_args, **_kwargs) -> bool:
        nonlocal checks
        checks += 1
        if checks == 1:
            await first_check_held.wait()
        return False

    with patch(DEGRADED_CHECK, hold_the_first_check), patch(WRITE_BUDGET, 0.0):
        for temperature in (24.0, 23.0):
            control._attr_native_target_temperature = temperature
            control.async_set_context(Context())
            control.async_write_ha_state()
            await asyncio.sleep(0)
        first_check_held.set()
        await hass.async_block_till_done()

    assert bt.heat_target_temperature == 23.0


async def test_released_devices_leave_the_control_thermostat_alone(hass):
    """Released devices are the user's: nothing is written and no turn is taken."""
    bt, _, control = await _room(hass)
    bt.devices_released = True

    await _set_target(hass, 22.0)
    await _turn(hass, control, 25.0)

    assert _shown(control) == 25.0
    assert bt.heat_target_temperature == 22.0


async def test_a_fahrenheit_device_is_written_on_its_own_grid(hass):
    """The target reaches the device in the system unit, on whole degrees."""
    _, _, control = await _room(hass, FAHRENHEIT_TRV, FAHRENHEIT_CONTROL)

    await _set_target(hass, 70.0)

    assert await wait_for(hass, lambda: _shown(control) == 70.0)


@pytest.mark.parametrize(
    ("step", "target", "shown"),
    [
        (1.0, 46.0, 51.0),
        (1.0, 84.0, 79.0),
        (0.5, 46.0, 50.5),
        (0.5, 84.0, 79.5),
        (2.0, 46.0, 52.0),
    ],
)
async def test_a_fahrenheit_device_is_written_on_its_grid_at_its_bound(
    hass, step, target, shown
):
    """A bound is read half a degree inward, which can lie between grid points."""
    narrow = replace(
        FAHRENHEIT_CONTROL, min_temp=50.0, max_temp=80.0, target_temperature_step=step
    )
    _, _, control = await _room(hass, FAHRENHEIT_TRV, narrow)

    await _set_target(hass, target)

    assert await wait_for(hass, lambda: _shown(control) == shown)


async def test_a_turn_at_a_fahrenheit_device_sets_the_room(hass):
    _, _, control = await _room(hass, FAHRENHEIT_TRV, FAHRENHEIT_CONTROL)

    await _turn(hass, control, 72.0)

    assert _published_target(hass) == 72.0
    assert _shown(control) == 72.0


async def _presence_room(hass):
    """Set up a room that is lowered while nobody is there, with a control thermostat."""
    room = await presence_room(
        hass, profiles=(GENERIC_HEAT_TRV, CONTROL), control_thermostat=CONTROL_ID
    )
    control = hass.data[CLIMATE_DOMAIN].get_entity(CONTROL_ID)
    await room.select("comfort")
    assert await wait_for(hass, lambda: _shown(control) == COMFORT_TARGET)
    return room, control


async def test_the_control_thermostat_shows_the_lowered_target_and_the_return(hass):
    """The device follows a target the absence and the return set."""
    room, control = await _presence_room(hass)

    await room.leave()
    assert await wait_for(hass, lambda: _shown(control) == AWAY_TARGET)

    await room.come_home()
    assert await wait_for(hass, lambda: _shown(control) == COMFORT_TARGET)


async def test_a_turn_during_an_absence_sets_the_room(hass):
    """A hand at the device is the user's word, also while nobody is there."""
    room, control = await _presence_room(hass)
    await room.leave()
    assert await wait_for(hass, lambda: _shown(control) == AWAY_TARGET)

    await _turn(hass, control, 22.0)
    await room.settle()

    assert _published_target(hass) == 22.0
    assert _shown(control) == 22.0


async def test_an_automation_at_the_device_during_an_absence_is_kept_for_the_return(
    hass,
):
    """The room stays lowered, the device shows that again, and the return brings the value."""
    room, control = await _presence_room(hass)
    await room.leave()
    assert await wait_for(hass, lambda: _shown(control) == AWAY_TARGET)

    await _turn(hass, control, 22.0, automation_call())
    await room.settle()

    assert room.shown == ("away", AWAY_TARGET)
    assert await wait_for(hass, lambda: _shown(control) == AWAY_TARGET)
    await room.come_home()
    assert room.shown == ("none", 22.0)
    assert await wait_for(hass, lambda: _shown(control) == 22.0)


async def _submit_options(hass, entry, control_thermostat: str):
    """Submit the first options step with ``control_thermostat`` chosen."""
    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        accepted_form(form, **{CONF_CONTROL_THERMOSTAT: control_thermostat}),
    )
    return result


async def test_the_options_take_a_control_thermostat_and_keep_it(hass):
    await build_devices(hass, GENERIC_HEAT_TRV, CONTROL)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    result = await _submit_options(hass, entry, CONTROL_ID)
    while result["type"] is FlowResultType.FORM:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], accepted_form(result)
        )
    await hass.async_block_till_done()

    assert entry_settings(entry)[CONF_CONTROL_THERMOSTAT] == CONTROL_ID


async def test_a_trv_of_the_room_is_refused_as_control_thermostat(hass):
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    result = await _submit_options(hass, entry, GENERIC_HEAT_TRV.entity_id)

    assert result["errors"] == {CONF_CONTROL_THERMOSTAT: "control_thermostat_is_device"}


async def test_a_climate_without_a_target_is_refused_as_control_thermostat(hass):
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    hass.states.async_set("climate.no_target", "heat", {"supported_features": 0})

    result = await _submit_options(hass, entry, "climate.no_target")

    assert result["errors"] == {
        CONF_CONTROL_THERMOSTAT: "control_thermostat_no_target_temperature"
    }


async def test_a_climate_with_a_range_alone_is_refused_as_control_thermostat(hass):
    """The control thermostat is read and written through its single target."""
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    hass.states.async_set(
        "climate.range_only",
        "heat",
        {"supported_features": ClimateEntityFeature.TARGET_TEMPERATURE_RANGE},
    )

    result = await _submit_options(hass, entry, "climate.range_only")

    assert result["errors"] == {
        CONF_CONTROL_THERMOSTAT: "control_thermostat_no_target_temperature"
    }


OTHER_TRV_ID = "climate.other_room_trv"


def _other_room(hass, entity_id: str, **settings) -> MockConfigEntry:
    """Add a second room heating with ``entity_id``, which is not set up."""
    template = make_entry(
        replace(CONTROL, name="other_room", entity_id=entity_id), name="Other Room"
    )
    entry = MockConfigEntry(
        domain=template.domain,
        title="Other Room",
        data={**template.data, **settings},
        options=dict(template.options),
        version=template.version,
        minor_version=template.minor_version,
    )
    entry.add_to_hass(hass)
    return entry


async def test_a_trv_of_another_room_is_refused_as_control_thermostat(hass):
    """A thermostat another room heats with is no control thermostat."""
    await build_devices(hass, GENERIC_HEAT_TRV, CONTROL)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    _other_room(hass, CONTROL_ID)

    result = await _submit_options(hass, entry, CONTROL_ID)

    assert result["errors"] == {CONF_CONTROL_THERMOSTAT: "trv_in_use"}
    assert result["description_placeholders"]["trv"] == CONTROL_ID
    assert result["description_placeholders"]["entry"] == "Other Room"


async def test_the_control_thermostat_of_another_room_is_refused_as_trv(hass):
    """Another room's control thermostat heats nothing."""
    await build_devices(hass, GENERIC_HEAT_TRV, CONTROL)
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    _other_room(hass, OTHER_TRV_ID, **{CONF_CONTROL_THERMOSTAT: CONTROL_ID})

    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        accepted_form(
            form, **{CONF_THERMOSTAT: [GENERIC_HEAT_TRV.entity_id, CONTROL_ID]}
        ),
    )

    assert result["errors"] == {CONF_THERMOSTAT: "trv_in_use"}
    assert result["description_placeholders"]["trv"] == CONTROL_ID
    assert result["description_placeholders"]["entry"] == "Other Room"


async def test_a_room_keeps_a_control_thermostat_another_room_took_as_trv(hass):
    """An overlap the entry has already does not block its other settings."""
    _, _, _ = await _room(hass)
    entry = hass.config_entries.async_entries(make_entry(GENERIC_HEAT_TRV).domain)[0]
    _other_room(hass, CONTROL_ID)

    result = await _submit_options(hass, entry, CONTROL_ID)

    assert not result.get("errors")


async def test_a_new_room_cannot_take_a_trv_of_another_room_as_control_thermostat(hass):
    await build_devices(hass, GENERIC_HEAT_TRV, CONTROL)
    set_room_sensor(hass, 19.0)
    _other_room(hass, CONTROL_ID)

    form = await open_full_user_form(hass)
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            "name": "New Room",
            CONF_THERMOSTAT: [GENERIC_HEAT_TRV.entity_id],
            "temperature_sensor": SENSOR_ID,
            CONF_CONTROL_THERMOSTAT: CONTROL_ID,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "trv_in_use"
    assert result["description_placeholders"] == {
        "trv": CONTROL_ID,
        "entry": "Other Room",
    }


async def test_a_new_room_cannot_heat_with_the_control_thermostat_of_another_room(hass):
    await build_devices(hass, GENERIC_HEAT_TRV, CONTROL)
    set_room_sensor(hass, 19.0)
    _other_room(hass, OTHER_TRV_ID, **{CONF_CONTROL_THERMOSTAT: CONTROL_ID})

    form = await open_full_user_form(hass)
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            "name": "New Room",
            CONF_THERMOSTAT: [CONTROL_ID],
            "temperature_sensor": SENSOR_ID,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "trv_in_use"
    assert result["description_placeholders"]["trv"] == CONTROL_ID
