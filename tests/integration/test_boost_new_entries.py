"""New thermostats end a boost after two hours, existing ones as they did.

The duration is written once, when an entry is created. An entry from before
the setting carries none, which leaves its boosts without an end, and saving
its options does not change that.
"""

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
import pytest

from .boost_room import boost_room
from .conftest import (
    DOMAIN,
    SENSOR_ID,
    click_through_the_options,
    set_room_sensor,
    wait_for_startup,
)
from .device_profiles import TRV_ID
from .setup_mode import open_setup_mode, run_full_flow

DEVICES = {"name": "New room", "thermostat": [TRV_ID], "temperature_sensor": SENSOR_ID}


async def _created(hass, setup_mode: str):
    """Create an entry with every offered value left as it is."""
    set_room_sensor(hass, 19.0)
    if setup_mode == "full":
        return await run_full_flow(hass, DEVICES)
    result = await open_setup_mode(hass, "quick")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], DEVICES | {"room_type": "bathroom", "room_size": "small"}
    )
    while result["type"] is FlowResultType.FORM:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return result["result"]


def _shown_duration(hass, entry) -> float | None:
    """Return what the number shows, ``None`` without a number."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{entry.entry_id}_boost_duration"
    )
    return None if entity_id is None else float(hass.states.get(entity_id).state)


@pytest.mark.parametrize("setup_mode", ["quick", "full"])
async def test_a_new_entry_stores_two_hours(hass, fake_trv, setup_mode):
    """Both setup modes store the duration, also while Boost is not enabled."""
    entry = await _created(hass, setup_mode)

    assert "boost" not in entry.options["presets"]
    assert entry.options["boost_duration_minutes"] == 120
    assert _shown_duration(hass, entry) is None


async def test_boost_enabled_later_shows_two_hours(hass, fake_trv):
    """The number that appears with the preset shows what setup stored."""
    entry = await _created(hass, "quick")
    await wait_for_startup(hass, entry)

    await click_through_the_options(hass, entry, presets=["eco", "boost"])
    await wait_for_startup(hass, entry)

    assert _shown_duration(hass, entry) == 120


async def test_an_entry_without_a_duration_keeps_its_boosts_endless(hass):
    """The number shows 0, before and after its options are saved."""
    bt, _, entry = await boost_room(hass, minutes=None)
    assert bt.boost_duration_minutes == 0
    assert _shown_duration(hass, entry) == 0

    await click_through_the_options(hass, entry, tolerance=0.6)

    assert entry.options["tolerance"] == 0.6
    assert "boost_duration_minutes" not in entry.options
    assert _shown_duration(hass, entry) == 0


async def test_saving_the_options_keeps_the_duration(hass):
    """The options form does not show the duration and leaves it alone."""
    bt, _, entry = await boost_room(hass, minutes=45)

    await click_through_the_options(hass, entry, tolerance=0.6)

    assert entry.options["tolerance"] == 0.6
    assert entry.options["boost_duration_minutes"] == 45
    assert bt.boost_duration_minutes == 45
