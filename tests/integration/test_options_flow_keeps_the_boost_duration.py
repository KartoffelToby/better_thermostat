"""A boost duration changed while the options are open outlives their saving.

The options forms show no field for it, so they cannot know a newer value.
It is taken from the entry when the options are written. A setting the forms
do show is the user's submission.
"""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.better_thermostat.config_flow import (
    SETTINGS_WITHOUT_A_FORM_FIELD,
)

from .boost_room import boost_room
from .conftest import (
    accepted_form,
    click_through_the_options,
    counting_reloads,
    wait_for_startup,
)

KEY = "boost_duration_minutes"


async def _saved_room(hass, *, minutes):
    """Set up a room whose options were saved once, as every real entry's are."""
    _, _, entry = await boost_room(hass, minutes=minutes)
    await click_through_the_options(hass, entry)
    bt = await wait_for_startup(hass, entry)
    return bt, entry


async def _set_number(hass, setting: str, value: float) -> None:
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": f"number.bt_test_{setting}", "value": value},
        blocking=True,
    )
    await hass.async_block_till_done()


async def _first_step(hass, entry, **overrides):
    """Submit the first step of the options and return the form of the last."""
    form = await hass.config_entries.options.async_init(entry.entry_id)
    form = await hass.config_entries.options.async_configure(
        form["flow_id"], accepted_form(form, **overrides)
    )
    assert form["step_id"] == "advanced", form
    return form


async def _last_step(hass, form) -> None:
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], accepted_form(form)
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()


@pytest.mark.parametrize("stored", [60, None], ids=["changed", "added"])
async def test_a_duration_set_between_the_steps_stays(hass, stored):
    """Changed or stored for the first time, the number's value is kept."""
    bt, entry = await _saved_room(hass, minutes=stored)

    form = await _first_step(hass, entry)
    await _set_number(hass, "boost_duration", 45)
    async with counting_reloads(hass, entry) as reloads:
        await _last_step(hass, form)

    assert entry.options[KEY] == 45
    assert bt.boost_duration_minutes == 45
    assert reloads == []


async def test_a_duration_removed_between_the_steps_stays_removed(hass):
    """The entry as it is at the write decides, also when it carries no value."""
    _, entry = await _saved_room(hass, minutes=60)

    form = await _first_step(hass, entry)
    without = {key: value for key, value in entry.options.items() if key != KEY}
    hass.config_entries.async_update_entry(entry, data={}, options=without)
    await hass.async_block_till_done()
    await _last_step(hass, form)

    assert KEY not in entry.options
    assert entry.state is ConfigEntryState.LOADED


async def test_a_setting_the_form_shows_keeps_the_submission(hass):
    """The user saved a tolerance, so a number moved meanwhile gives way."""
    _, entry = await _saved_room(hass, minutes=60)

    form = await _first_step(hass, entry, tolerance=0.7)
    await _set_number(hass, "tolerance", 0.2)
    await _last_step(hass, form)

    assert entry.options["tolerance"] == 0.7
    assert entry.options[KEY] == 60


async def test_no_listed_setting_has_a_form_field(hass):
    """A setting that gains a field belongs to the form and leaves the list."""
    _, entry = await _saved_room(hass, minutes=60)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    fields = {str(marker.schema) for marker in form["data_schema"].schema}
    form = await hass.config_entries.options.async_configure(
        form["flow_id"], accepted_form(form)
    )
    fields |= {str(marker.schema) for marker in form["data_schema"].schema}
    hass.config_entries.options.async_abort(form["flow_id"])

    assert KEY in SETTINGS_WITHOUT_A_FORM_FIELD
    assert fields.isdisjoint(SETTINGS_WITHOUT_A_FORM_FIELD)
