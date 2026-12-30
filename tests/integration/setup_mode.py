"""Open the config flow on the path a test drives.

The config flow starts with the setup mode menu. A test of the full path
picks "full" there and gets the user step's form.
"""

from homeassistant.data_entry_flow import FlowResultType

from custom_components.better_thermostat.utils.const import (
    CONF_AVAILABILITY_GUARD,
    CONF_AVAILABILITY_GUARD_GRACE_SECONDS,
    CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE,
    CONF_PRESETS,
    CONF_TARGET_TEMP_MAX,
    CONF_TARGET_TEMP_MIN,
    CONF_TARGET_TEMP_STEP,
)

from .conftest import DOMAIN

# The room settings the quick step does not derive: a quick entry holds the
# full flow's defaults for them.
NOT_DERIVED_ROOM_SETTINGS = [
    CONF_PRESETS,
    CONF_TARGET_TEMP_MIN,
    CONF_TARGET_TEMP_MAX,
    CONF_TARGET_TEMP_STEP,
    CONF_AVAILABILITY_GUARD,
    CONF_AVAILABILITY_GUARD_GRACE_SECONDS,
    CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE,
]


async def open_setup_mode(hass, setup_mode: str):
    """Start a config flow, pick ``setup_mode`` in its menu, return the form."""
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert menu["type"] is FlowResultType.MENU, menu
    return await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": setup_mode}
    )


async def open_full_user_form(hass):
    """Start a config flow on the full path and return the user step's form."""
    form = await open_setup_mode(hass, "full")
    assert form["step_id"] == "user", form
    return form


async def run_full_flow(hass, user_input):
    """Run the full path with every advanced form left as shown; return the entry."""
    result = await open_full_user_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    while result["type"] is FlowResultType.FORM:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return result["result"]
