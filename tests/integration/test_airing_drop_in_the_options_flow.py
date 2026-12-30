"""The options dialog leaves the settings alone that it does not show.

The airing temperature drop has only its number. The dialog reads the entry
when it opens and writes it when it closes, and the number can change it in
between.
"""

from custom_components.better_thermostat.utils.const import (
    CONF_AIRING_TEMPERATURE_DROP,
    CONF_TOLERANCE,
)

from .conftest import accepted_form, wait_for_startup
from .test_airing_temperature_drop import _number, _room, _set


async def _save_the_dialog(hass, entry, *, meanwhile, tolerance: float) -> None:
    """Submit the first step, let something happen, and submit the last one."""
    flow = hass.config_entries.options
    first = await flow.async_init(entry.entry_id)
    last = await flow.async_configure(
        first["flow_id"], accepted_form(first, tolerance=tolerance)
    )
    assert last["step_id"] == "advanced"
    await meanwhile()
    done = await flow.async_configure(last["flow_id"], accepted_form(last))
    assert done["type"] == "create_entry"
    await hass.async_block_till_done()
    await wait_for_startup(hass, entry)


def _shown(hass, entry) -> float:
    return float(hass.states.get(_number(hass, entry)).state)


async def test_a_drop_changed_meanwhile_survives_the_dialog(hass):
    """The number's value is the newer one."""
    entry, _bt = await _room(hass, 21.0)
    await _set(hass, entry, 3.0)

    await _save_the_dialog(
        hass, entry, meanwhile=lambda: _set(hass, entry, 2.0), tolerance=0.5
    )

    assert entry.options[CONF_AIRING_TEMPERATURE_DROP] == 2.0
    assert entry.options[CONF_TOLERANCE] == 0.5
    assert _shown(hass, entry) == 2.0


async def test_a_drop_set_for_the_first_time_meanwhile_survives_the_dialog(hass):
    """The entry had no such setting when the dialog opened."""
    entry, _bt = await _room(hass, 21.0)

    await _save_the_dialog(
        hass, entry, meanwhile=lambda: _set(hass, entry, 2.0), tolerance=0.5
    )

    assert entry.options[CONF_AIRING_TEMPERATURE_DROP] == 2.0
    assert _shown(hass, entry) == 2.0


async def test_a_setting_the_dialog_shows_keeps_what_was_submitted(hass):
    """The user confirmed the tolerance of the form after the number moved."""
    entry, _bt = await _room(hass, 21.0)

    async def change_the_tolerance() -> None:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.bt_test_tolerance", "value": 0.8},
            blocking=True,
        )
        assert entry.options[CONF_TOLERANCE] == 0.8

    await _save_the_dialog(hass, entry, meanwhile=change_the_tolerance, tolerance=0.5)

    assert entry.options[CONF_TOLERANCE] == 0.5
    assert CONF_AIRING_TEMPERATURE_DROP not in entry.options


async def test_a_drop_removed_meanwhile_stays_removed(hass):
    """The dialog brings no value back that the entry has lost."""
    entry, _bt = await _room(hass, 21.0)
    await _set(hass, entry, 3.0)

    async def remove() -> None:
        options = dict(entry.options)
        del options[CONF_AIRING_TEMPERATURE_DROP]
        hass.config_entries.async_update_entry(entry, options=options)
        await hass.async_block_till_done()

    await _save_the_dialog(hass, entry, meanwhile=remove, tolerance=0.5)

    assert CONF_AIRING_TEMPERATURE_DROP not in entry.options
    assert _shown(hass, entry) == 4.0
