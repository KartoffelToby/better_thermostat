"""A bathroom set up in the quick step, driven through Home Assistant's flow manager."""

import pytest

from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION_MODE,
    CONF_HOMEMATICIP,
    CONF_NO_OFF_SYSTEM_MODE,
    CONF_PROTECT_OVERHEATING,
    CONF_THERMOSTAT,
    CONF_VALVE_MAINTENANCE,
    CalibrationMode,
)

from .conftest import DOMAIN, SENSOR_ID, profile_id, set_room_sensor
from .device_profiles import SHELLY_BLU_THERMOSTAT_TRV, TRV_ID
from .setup_mode import open_setup_mode


@pytest.mark.parametrize(
    "fake_trv", [SHELLY_BLU_THERMOSTAT_TRV], indirect=True, ids=profile_id
)
async def test_a_quick_bathroom_with_a_heat_only_trv_stores_the_bathroom_rules(
    hass, fake_trv
):
    """A heat-only TRV gets the aggressive mode and the per-TRV flags."""
    set_room_sensor(hass, 19.0)
    form = await open_setup_mode(hass, "quick")

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            "name": "Bathroom",
            CONF_THERMOSTAT: [TRV_ID],
            "temperature_sensor": SENSOR_ID,
            "room_type": "bathroom",
            "room_size": "large",
        },
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    (entry,) = hass.config_entries.async_entries(DOMAIN)
    advanced = entry.options[CONF_THERMOSTAT][0]["advanced"]
    assert advanced[CONF_CALIBRATION_MODE] == CalibrationMode.AGGRESSIVE_CALIBRATION
    assert advanced[CONF_PROTECT_OVERHEATING] is True
    assert advanced[CONF_VALVE_MAINTENANCE] is True
    assert advanced[CONF_NO_OFF_SYSTEM_MODE] is True
    assert advanced[CONF_HOMEMATICIP] is False
