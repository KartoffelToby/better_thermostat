"""The settings of the presence feature in the setup and in the options.

Both source fields take several entities. Each delay belongs to its field,
and a thermostat with a source always offers the Away preset, which is what
it switches to while nobody is there.
"""

import pytest

from .conftest import (
    SENSOR_ID,
    accepted_form,
    build_devices,
    click_through_the_options,
    form_default,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, TRV_ID
from .setup_mode import open_full_user_form, open_setup_mode, run_full_flow

ANNA = "person.anna"
BEN = "device_tracker.ben_phone"
GUEST = "input_boolean.guest"
MOTION = "binary_sensor.office_motion"
PRESENCE_KEYS = {
    "persons",
    "presence_sensors",
    "person_delay_seconds",
    "room_delay_seconds",
}


def _user_input(**fields):
    return {
        "name": "Office",
        "thermostat": [TRV_ID],
        "temperature_sensor": SENSOR_ID,
    } | fields


@pytest.fixture(name="room")
async def _room(hass):
    set_room_sensor(hass, 19.0)
    await build_devices(hass, GENERIC_HEAT_TRV)


async def _entry(hass, **options):
    entry = make_entry(GENERIC_HEAT_TRV)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={}, options={**entry.data, **options}
    )
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    return entry


@pytest.mark.parametrize(
    ("key", "shown_with"),
    [("person_delay_seconds", "persons"), ("room_delay_seconds", "presence_sensors")],
)
async def test_a_delay_shows_with_its_field(hass, key, shown_with):
    form = await open_full_user_form(hass)

    (marker,) = [m for m in form["data_schema"].schema if m.schema == key]

    assert marker.visible == {"field": shown_with, "operator": "exists"}


@pytest.mark.usefixtures("room")
async def test_the_setup_stores_the_sources_and_their_delays(hass):
    entry = await run_full_flow(
        hass,
        _user_input(
            persons=[ANNA, BEN, GUEST],
            presence_sensors=[MOTION],
            person_delay_seconds={"hours": 0, "minutes": 5, "seconds": 0},
            room_delay_seconds={"hours": 1, "minutes": 0, "seconds": 0},
            presets=["eco"],
        ),
    )

    assert entry.options["persons"] == [ANNA, BEN, GUEST]
    assert entry.options["presence_sensors"] == [MOTION]
    assert entry.options["person_delay_seconds"] == 300
    assert entry.options["room_delay_seconds"] == 3600
    assert entry.options["presets"] == ["eco", "away"]


@pytest.mark.usefixtures("room")
async def test_a_setup_without_a_source_stores_nothing_of_it(hass):
    entry = await run_full_flow(hass, _user_input(presets=["eco"]))

    assert not PRESENCE_KEYS & set(entry.options)
    assert entry.options["presets"] == ["eco"]


@pytest.mark.usefixtures("room")
async def test_the_quick_setup_takes_the_sources_and_the_default_delays(hass):
    form = await open_setup_mode(hass, "quick")
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        _user_input(
            room_type="living",
            room_size="auto",
            sensors={"persons": [ANNA], "presence_sensors": [MOTION]},
        ),
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    entry = result["result"]

    assert entry.options["persons"] == [ANNA]
    assert entry.options["presence_sensors"] == [MOTION]
    assert entry.options["presets"] == ["eco", "away"]
    bt = await wait_for_startup(hass, entry)
    assert bt.config.person_delay_seconds == 600
    assert bt.config.room_delay_seconds == 1800


@pytest.mark.usefixtures("room")
async def test_the_options_add_a_source_and_enable_away(hass):
    entry = await _entry(hass, presets=["comfort"])

    (form, *_) = await click_through_the_options(
        hass,
        entry,
        persons=[ANNA],
        person_delay_seconds={"hours": 0, "minutes": 20, "seconds": 0},
    )

    assert form_default(form, "person_delay_seconds") == {
        "hours": 0,
        "minutes": 10,
        "seconds": 0,
    }
    assert form_default(form, "room_delay_seconds") == {
        "hours": 0,
        "minutes": 30,
        "seconds": 0,
    }
    assert entry.options["persons"] == [ANNA]
    assert entry.options["person_delay_seconds"] == 1200
    assert entry.options["presets"] == ["comfort", "away"]
    assert "room_delay_seconds" not in entry.options
    bt = await wait_for_startup(hass, entry)
    assert bt.config.person_entity_ids == (ANNA,)


@pytest.mark.usefixtures("room")
async def test_saving_the_options_unchanged_keeps_the_sources(hass):
    stored = {
        "persons": [ANNA, GUEST],
        "presence_sensors": [MOTION],
        "person_delay_seconds": 120,
        "room_delay_seconds": 240,
        "presets": ["away"],
    }
    entry = await _entry(hass, **stored)

    await click_through_the_options(hass, entry)

    assert {key: entry.options[key] for key in stored} == stored


@pytest.mark.usefixtures("room")
async def test_saving_the_options_without_a_source_adds_no_key(hass):
    entry = await _entry(hass, presets=["comfort"])

    await click_through_the_options(hass, entry)

    assert not PRESENCE_KEYS & set(entry.options)
    assert entry.options["presets"] == ["comfort"]


@pytest.mark.usefixtures("room")
@pytest.mark.parametrize("emptied_to", [None, []], ids=["missing", "empty_list"])
async def test_emptying_a_field_takes_the_source_out(hass, emptied_to):
    entry = await _entry(
        hass, persons=[ANNA], person_delay_seconds=120, presets=["away"]
    )
    manager = hass.config_entries.options
    form = await manager.async_init(entry.entry_id)
    submission = accepted_form(form)
    submission.pop("persons")
    if emptied_to is not None:
        submission["persons"] = emptied_to
    form = await manager.async_configure(form["flow_id"], submission)
    await manager.async_configure(form["flow_id"], accepted_form(form))
    await hass.async_block_till_done()

    assert "persons" not in entry.options
    bt = await wait_for_startup(hass, entry)
    assert bt.config.person_entity_ids == ()
