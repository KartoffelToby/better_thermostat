"""A quick setup leaves a TRV that already regulates on the room sensor uncalibrated.

A TRV bound to a sensor and a Z-Wave Spirit whose offset selects its
external sensor run their own control loop on the room temperature. The
quick step, driven through Home Assistant's flow manager, must store no
calibration for them.
"""

from unittest.mock import patch

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION_MODE,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CalibrationMode,
)
from custom_components.better_thermostat.utils.helpers import (
    REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
)

from .conftest import DOMAIN, SENSOR_ID, profile_id, set_room_sensor
from .device_profiles import TRV_ID, ZWAVE_SPIRIT_OFFSET_TRV
from .setup_mode import open_setup_mode
from .test_trv_facts_detection import MATTER_BOUND_TRV, SPIRIT_EXTERNAL_SENSOR_OFFSET


async def _stored_calibration_mode(hass, integration: str) -> object:
    """Run menu, quick and confirm for a living room; return the stored mode."""
    set_room_sensor(hass, 19.0)
    with patch(
        "custom_components.better_thermostat.config_flow.get_trv_intigration",
        autospec=True,
        return_value=integration,
    ):
        form = await open_setup_mode(hass, "quick")
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"],
            {
                "name": "Living room",
                CONF_THERMOSTAT: [TRV_ID],
                CONF_TEMPERATURE_SENSOR: SENSOR_ID,
                "room_type": "living",
                "room_size": "medium",
            },
        )
        assert result["step_id"] == "quick_confirm", result
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    return entry.options[CONF_THERMOSTAT][0]["advanced"][CONF_CALIBRATION_MODE]


@pytest.mark.parametrize(
    "fake_trv", [ZWAVE_SPIRIT_OFFSET_TRV], indirect=True, ids=profile_id
)
async def test_a_spirit_whose_offset_selects_its_sensor_gets_no_calibration(
    hass, fake_trv
):
    fake_trv.offset_number._attr_native_value = SPIRIT_EXTERNAL_SENSOR_OFFSET
    fake_trv.offset_number.async_write_ha_state()

    mode = await _stored_calibration_mode(hass, fake_trv.profile.integration)

    assert mode == CalibrationMode.NO_CALIBRATION


@pytest.mark.parametrize("fake_trv", [MATTER_BOUND_TRV], indirect=True, ids=profile_id)
async def test_a_trv_bound_to_a_sensor_gets_no_calibration(hass, fake_trv):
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

    mode = await _stored_calibration_mode(hass, fake_trv.profile.integration)

    assert mode == CalibrationMode.NO_CALIBRATION
