"""A BLU TRV under Zigbee2MQTT follows its valve only while in manual mode."""

from dataclasses import replace
import logging
from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.adapters import mqtt
from custom_components.better_thermostat.config_flow import (
    ConfigFlow,
    _detected_channels_and_facts,
    _TrvDraft,
)
from custom_components.better_thermostat.model_fixes import default
from custom_components.better_thermostat.model_fixes.model_quirks import (
    engage_valve_control,
    valve_control_released,
)
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CONF_CALIBRATION_MODE,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    compute_control_cycle,
    control_trv,
    desired_diverges,
)

from .conftest import (
    BT_ENTITY,
    SENSOR_ID,
    WRITE_BUDGET,
    make_entry,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import SHELLY_BLU_Z2M_TRV, TRV_ID, manual_mode_switch_id

SWITCH_ID = manual_mode_switch_id(SHELLY_BLU_Z2M_TRV)

pytestmark = pytest.mark.parametrize(
    "fake_trv", [SHELLY_BLU_Z2M_TRV], indirect=True, ids=profile_id
)


@pytest.fixture(autouse=True)
def immediate_writes():
    """Exercise device policy without waiting for ordinary write spacing."""
    with patch(WRITE_BUDGET, 0.0):
        yield


async def _heat(hass, fake_trv):
    """Set up a cold room and wait until the valve is open."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": BT_ENTITY, "temperature": 23.0, "hvac_mode": "heat"},
        blocking=True,
    )
    assert await wait_for(hass, lambda: fake_trv.valve_number.native_value > 0)
    await hass.async_block_till_done()
    return bt


def _diverges(bt):
    return desired_diverges(bt, *compute_control_cycle(bt, record=False, commit=False))


async def test_heating_and_off_keep_the_trv_in_manual_mode(hass, fake_trv):
    """Neither heating nor OFF sends the mode that would end manual mode."""
    bt = await _heat(hass, fake_trv)
    assert bt.real_trvs[TRV_ID].uses_valve_only_control
    assert fake_trv.manual_mode_switch.is_on
    assert fake_trv.manual_mode_switch.turn_on_calls == 1

    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": BT_ENTITY, "hvac_mode": "off"},
        blocking=True,
    )
    assert await wait_for(hass, lambda: fake_trv.valve_number.native_value == 0)
    await hass.async_block_till_done()

    assert fake_trv.manual_mode_switch.is_on
    assert fake_trv.set_hvac_mode_calls == []
    assert fake_trv.set_temperature_calls == []


async def test_the_adapter_sends_a_valve_driven_trv_no_thermostat_command(
    hass, fake_trv
):
    """Callers outside the control cycle cannot end manual mode either."""
    bt = await _heat(hass, fake_trv)
    fake_trv.offset_number.set_value_calls.clear()

    await mqtt.set_hvac_mode(bt, TRV_ID, HVACMode.HEAT)
    await mqtt.set_temperature(bt, TRV_ID, 21.0)
    assert await mqtt.set_calibration_offset(bt, TRV_ID, 2.0) is False

    assert fake_trv.offset_number.set_value_calls == []
    assert fake_trv.set_hvac_mode_calls == []
    assert fake_trv.set_temperature_calls == []
    assert fake_trv.manual_mode_switch.is_on


async def test_a_trv_that_left_manual_mode_is_put_back(hass, fake_trv):
    """An unchanged opening is written again once manual mode reports off."""
    bt = await _heat(hass, fake_trv)
    assert not _diverges(bt)

    fake_trv.manual_mode_switch.report(is_on=False)
    assert _diverges(bt)
    writes_before = len(fake_trv.valve_number.set_value_calls)
    await control_trv(bt, TRV_ID)

    assert fake_trv.manual_mode_switch.is_on
    assert len(fake_trv.valve_number.set_value_calls) == writes_before + 1
    assert not _diverges(bt)


@pytest.mark.parametrize(
    ("reported", "turned_on"), [("on", 0), ("unavailable", 0), ("unknown", 1)]
)
async def test_manual_mode_is_written_unless_on_or_out_of_reach(
    hass, fake_trv, reported, turned_on
):
    """A switch with no known state is turned on; one off the air is left alone."""
    bt = await _heat(hass, fake_trv)
    fake_trv.manual_mode_switch.turn_on_calls = 0
    hass.states.async_set(SWITCH_ID, reported)

    await mqtt.set_valve(bt, TRV_ID, 40)

    assert fake_trv.manual_mode_switch.turn_on_calls == turned_on
    assert fake_trv.valve_number.native_value == 40


async def test_a_disabled_switch_is_reported_once_and_the_valve_still_written(
    hass, fake_trv, caplog
):
    """A user who disabled the switch gets one warning, not one per write."""
    bt = await _heat(hass, fake_trv)
    er.async_get(hass).async_update_entity(
        SWITCH_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await mqtt.set_valve(bt, TRV_ID, 40)
        await mqtt.set_valve(bt, TRV_ID, 45)

    assert fake_trv.valve_number.native_value == 45
    assert caplog.text.count("no enabled manual mode switch") == 1


async def test_a_trv_gone_from_the_registry_has_no_manual_mode_to_leave(hass, fake_trv):
    """Without a registry entry there is no device to find the switch on."""
    bt = await _heat(hass, fake_trv)
    fake_trv.manual_mode_switch.report(is_on=False)
    assert valve_control_released(bt, TRV_ID)

    er.async_get(hass).async_remove(TRV_ID)

    assert not valve_control_released(bt, TRV_ID)


async def test_a_model_without_the_quirk_is_never_switched(hass, fake_trv):
    """Only a model that leaves valve control is put back into it."""
    bt = await _heat(hass, fake_trv)
    fake_trv.manual_mode_switch.report(is_on=False)
    bt.real_trvs[TRV_ID].model_quirks = default

    await engage_valve_control(bt, TRV_ID)

    assert not fake_trv.manual_mode_switch.is_on
    assert not valve_control_released(bt, TRV_ID)


async def test_setpoint_control_leaves_manual_mode_alone(hass, fake_trv):
    """Another calibration type keeps writing modes and setpoints."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(
        replace(
            fake_trv.profile,
            calibration=CalibrationOutput.TARGET_TEMP_BASED,
            calibration_mode=CalibrationMode.DEFAULT,
        )
    )
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert not bt.real_trvs[TRV_ID].uses_valve_only_control
    for mode in (HVACMode.OFF, HVACMode.HEAT):
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {"entity_id": BT_ENTITY, "hvac_mode": mode},
            blocking=True,
        )
        assert await wait_for(hass, lambda mode=mode: fake_trv.hvac_mode == mode)
    assert fake_trv.set_temperature_calls
    assert fake_trv.manual_mode_switch.turn_on_calls == 0


async def test_the_stored_model_decides_when_the_registry_names_none(hass, fake_trv):
    """The form applies the same model fallback as the running thermostat."""
    flow = ConfigFlow()
    flow.hass = hass
    draft = _TrvDraft(
        entity_id=TRV_ID,
        integration="mqtt",
        adapter=mqtt,
        stored={"trv": TRV_ID, "model": "SBTR-001AEU"},
    )
    with patch(
        "custom_components.better_thermostat.config_flow.get_device_model",
        autospec=True,
        side_effect=lambda _flow, _id, configured_model=None: (
            configured_model or "generic"
        ),
    ):
        _channels, facts = await _detected_channels_and_facts(flow, draft)
    assert facts.valve_only


async def test_the_options_refuse_a_mode_without_a_valve_position(hass, fake_trv):
    """No calibration cannot drive a TRV whose valve is the only actuator."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    with patch(
        "custom_components.better_thermostat.config_flow.get_trv_intigration",
        return_value="mqtt",
    ):
        result = await manager.async_configure(
            result["flow_id"],
            {
                "name": "BLU room",
                "thermostat": [TRV_ID],
                "temperature_sensor": SENSOR_ID,
            },
        )
    result = await manager.async_configure(
        result["flow_id"],
        {
            CONF_CALIBRATION: CalibrationOutput.DIRECT_VALVE_BASED,
            CONF_CALIBRATION_MODE: CalibrationMode.NO_CALIBRATION,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CALIBRATION_MODE: "valve_only_calibration_mode"}
