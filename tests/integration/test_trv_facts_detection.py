"""The config flow detects the facts of a TRV as one value.

The advanced step offers and defaults its settings from what the TRV can do:
its writable channels, a valve as its sole actuator, a bound sensor, a
Spirit offset that selects its external sensor, a HomematicIP integration
an off mode, and AUTO as the only heating mode. A second setup step reads the same value, so each device
form here must come out with the facts the advanced step acts on.
"""

from dataclasses import replace

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.config_flow import (
    ConfigFlow,
    _detected_channels_and_facts,
    _new_trv_draft,
    _offers_off_mode,
    _TrvDraft,
)
from custom_components.better_thermostat.utils.helpers import (
    REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
)
from custom_components.better_thermostat.utils.trv_facts import TrvFacts

from .conftest import profile_id
from .device_profiles import (
    AUTO_COOL_AC,
    AUTO_ONLY_TRV,
    BOSCH_BTH_RA_VALVE_TRV,
    EXTERNAL_INPUT_TRVZB,
    FAHRENHEIT_TRV,
    GENERIC_HEAT_TRV,
    HEAT_COOL_TRV,
    INTEGER_GRID_TRV,
    MATTER_FIRMWARE_OFFSET_TRV,
    MATTER_NARROW_OFFSET_TRV,
    MQTT_OFFSET_TRV,
    OFF_GRID_FAHRENHEIT_TRV,
    RANGE_ONLY_HEAT_TRV,
    SHELLY_BLU_THERMOSTAT_TRV,
    SHELLY_BLU_VALVE_TRV,
    SHELLY_BLU_Z2M_TRV,
    TADO_OFFSET_TRV,
    TRV_ID,
    TUYA_OFFSET_TRV,
    VALVE_TRV,
    ZHA_DANFOSS_ALLY_TRV,
    ZHA_VALVE_QUIRK_TRV,
    ZWAVE_CAPPED_TRV,
    ZWAVE_SPIRIT_OFFSET_TRV,
    DeviceProfile,
)

SETPOINT_ONLY = TrvFacts(offers_off_mode=True)
OFFSET = TrvFacts(offset_write=True, offers_off_mode=True)
VALVE = TrvFacts(valve_write=True, offers_off_mode=True)
OFFSET_AND_VALVE = TrvFacts(offset_write=True, valve_write=True, offers_off_mode=True)
AUTO_HEATING = replace(SETPOINT_ONLY, heats_only_in_auto=True)

EXPECTED_FACTS: dict[DeviceProfile, TrvFacts] = {
    GENERIC_HEAT_TRV: SETPOINT_ONLY,
    AUTO_COOL_AC: AUTO_HEATING,
    AUTO_ONLY_TRV: AUTO_HEATING,
    HEAT_COOL_TRV: SETPOINT_ONLY,
    INTEGER_GRID_TRV: SETPOINT_ONLY,
    FAHRENHEIT_TRV: SETPOINT_ONLY,
    OFF_GRID_FAHRENHEIT_TRV: OFFSET,
    RANGE_ONLY_HEAT_TRV: SETPOINT_ONLY,
    ZWAVE_CAPPED_TRV: SETPOINT_ONLY,
    ZHA_DANFOSS_ALLY_TRV: SETPOINT_ONLY,
    MQTT_OFFSET_TRV: OFFSET,
    TUYA_OFFSET_TRV: OFFSET,
    ZWAVE_SPIRIT_OFFSET_TRV: OFFSET_AND_VALVE,
    MATTER_NARROW_OFFSET_TRV: OFFSET,
    MATTER_FIRMWARE_OFFSET_TRV: OFFSET,
    TADO_OFFSET_TRV: OFFSET,
    EXTERNAL_INPUT_TRVZB: OFFSET_AND_VALVE,
    VALVE_TRV: VALVE,
    BOSCH_BTH_RA_VALVE_TRV: VALVE,
    ZHA_VALVE_QUIRK_TRV: OFFSET_AND_VALVE,
    SHELLY_BLU_VALVE_TRV: TrvFacts(valve_write=True, valve_only=True),
    SHELLY_BLU_Z2M_TRV: TrvFacts(
        offset_write=True, valve_write=True, valve_only=True, offers_off_mode=True
    ),
    SHELLY_BLU_THERMOSTAT_TRV: TrvFacts(),
}

SPIRIT_EXTERNAL_SENSOR_OFFSET = -128

MATTER_BOUND_TRV = replace(
    MATTER_NARROW_OFFSET_TRV, name="matter_bound_trv", model=None
)


def _flow(hass) -> ConfigFlow:
    flow = ConfigFlow()
    flow.hass = hass
    return flow


async def _detect_trv_facts(
    flow: ConfigFlow, trv: _TrvDraft, *, new_entry: bool = False
) -> TrvFacts:
    _channels, facts = await _detected_channels_and_facts(
        flow, trv, new_entry=new_entry
    )
    return facts


async def _draft(flow: ConfigFlow, profile: DeviceProfile) -> _TrvDraft:
    """Return the new draft of the TRV under the integration of its profile.

    The simulated device is registered by the test integration, so the
    integration the flow reads from the registry is replaced by the one a
    real device of the profile belongs to.
    """
    trv, _model = await _new_trv_draft(flow, profile.entity_id)
    return replace(
        trv,
        integration=profile.integration,
        adapter=None,
        stored={**trv.stored, "integration": profile.integration},
    )


@pytest.mark.parametrize(
    ("fake_trv", "expected"),
    [
        pytest.param(profile, facts, id=profile.name)
        for profile, facts in EXPECTED_FACTS.items()
    ],
    indirect=["fake_trv"],
)
async def test_each_device_form_comes_out_with_the_facts_the_advanced_step_reads(
    hass, fake_trv, expected
):
    flow = _flow(hass)
    trv = await _draft(flow, fake_trv.profile)

    assert await _detect_trv_facts(flow, trv, new_entry=True) == expected


@pytest.mark.parametrize(
    "fake_trv", [ZWAVE_SPIRIT_OFFSET_TRV], indirect=True, ids=profile_id
)
async def test_a_new_spirit_whose_offset_selects_its_sensor_has_an_external_offset(
    hass, fake_trv
):
    fake_trv.offset_number._attr_native_value = SPIRIT_EXTERNAL_SENSOR_OFFSET
    fake_trv.offset_number.async_write_ha_state()
    flow = _flow(hass)
    trv = await _draft(flow, fake_trv.profile)

    assert await _detect_trv_facts(flow, trv, new_entry=True) == replace(
        OFFSET_AND_VALVE, external_offset=True
    )
    assert await _detect_trv_facts(flow, trv) == OFFSET_AND_VALVE


@pytest.mark.parametrize("fake_trv", [MATTER_BOUND_TRV], indirect=True, ids=profile_id)
async def test_a_trv_bound_to_a_sensor_has_a_bound_sensor(hass, fake_trv):
    registry = er.async_get(hass)
    climate_entry = registry.async_get(TRV_ID)
    assert climate_entry is not None and climate_entry.device_id is not None
    registry.async_get_or_create(
        "binary_sensor",
        "matter",
        "fake_trv_remote_sensing_local_temperature",
        device_id=climate_entry.device_id,
        translation_key=REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
        suggested_object_id="fake_trv_remote_sensing",
    )
    hass.states.async_set("binary_sensor.fake_trv_remote_sensing", "on")
    flow = _flow(hass)
    trv = await _draft(flow, fake_trv.profile)

    assert await _detect_trv_facts(flow, trv) == replace(OFFSET, bound_sensor=True)


@pytest.mark.parametrize("integration", ["homematicip_cloud", "HomematicIP_Local"])
async def test_a_trv_of_a_homematic_integration_is_homematic(
    hass, fake_trv, integration
):
    flow = _flow(hass)
    trv, _model = await _new_trv_draft(flow, TRV_ID)
    trv = replace(trv, integration=integration, adapter=None)

    assert await _detect_trv_facts(flow, trv) == replace(SETPOINT_ONLY, homematic=True)


async def test_a_trv_without_a_state_offers_no_off_mode(hass):
    assert _offers_off_mode(hass, "climate.not_there") is False


async def test_an_unavailable_ramses_zone_offers_the_off_mode(hass):
    entry = er.async_get(hass).async_get_or_create(
        "climate", "ramses_cc", "01:048459_00"
    )
    hass.states.async_set(entry.entity_id, STATE_UNAVAILABLE)

    assert _offers_off_mode(hass, entry.entity_id) is True
