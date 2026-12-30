"""The form fields that show only while another field makes them count.

Home Assistant drops a hidden field from the submission, so each of these
fields is checked twice: which condition shows it, and what the entry holds
once it was hidden.
"""

from homeassistant.config_entries import ConfigEntryState
import pytest

from .conftest import (
    SENSOR_ID,
    WINDOW_ID,
    accepted_form,
    build_devices,
    form_default,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, TRV_ID
from .setup_mode import open_full_user_form

GUARD_ID = "binary_sensor.heat_pump_powered"


def _visible(form, key):
    """Return the condition under which ``form`` shows the field ``key``."""
    (marker,) = [m for m in form["data_schema"].schema if m.schema == key]
    return marker.visible


async def _options_flow(hass, entry, *, clear=(), user=None, advanced=None):
    """Save the options with ``user`` and ``advanced`` changed; return the forms."""
    manager = hass.config_entries.options
    user_form = await manager.async_init(entry.entry_id)
    submission = accepted_form(user_form, **(user or {}))
    for key in clear:
        submission.pop(key)
    advanced_form = await manager.async_configure(user_form["flow_id"], submission)
    assert advanced_form["step_id"] == "advanced", advanced_form
    done = await manager.async_configure(
        advanced_form["flow_id"], accepted_form(advanced_form, **(advanced or {}))
    )
    assert done["type"] == "create_entry", done
    await hass.async_block_till_done()
    return user_form, advanced_form


async def _entry(hass, options=None):
    set_room_sensor(hass, 19.0)
    await build_devices(hass, GENERIC_HEAT_TRV)
    entry = make_entry(GENERIC_HEAT_TRV)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, **(options or {})}
    )
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    return entry


def _advanced(entry):
    return entry.options["thermostat"][0]["advanced"]


@pytest.mark.parametrize(
    ("key", "shown_with"),
    [
        ("window_off_delay", "window_sensors"),
        ("window_off_delay_after", "window_sensors"),
        ("door_off_delay", "door_sensors"),
        ("door_off_delay_after", "door_sensors"),
        ("availability_guard_grace_seconds", "availability_guard"),
    ],
)
async def test_a_setting_of_an_optional_entity_shows_with_the_entity(
    hass, key, shown_with
):
    form = await open_full_user_form(hass)

    assert _visible(form, key) == {"field": shown_with, "operator": "exists"}


async def test_the_room_size_shows_for_mpc_v2_only(hass):
    entry = await _entry(hass)

    _, advanced_form = await _options_flow(hass, entry)

    assert _visible(advanced_form, "mpc_v2_plant_preset") == {
        "field": "calibration_mode",
        "value": "mpc_v2_calibration",
    }


async def test_the_room_size_survives_a_change_of_mode_and_back(hass):
    entry = await _entry(hass)
    await _options_flow(
        hass,
        entry,
        advanced={
            "calibration_mode": "mpc_v2_calibration",
            "mpc_v2_plant_preset": "small_room",
        },
    )
    assert _advanced(entry)["mpc_v2_plant_preset"] == "small_room"

    # The room size next to another mode is a hidden value, which is dropped.
    await _options_flow(
        hass,
        entry,
        advanced={
            "calibration_mode": "pid_calibration",
            "mpc_v2_plant_preset": "large_room",
        },
    )
    assert _advanced(entry)["calibration_mode"] == "pid_calibration"
    assert _advanced(entry)["mpc_v2_plant_preset"] == "small_room"

    _, form = await _options_flow(
        hass, entry, advanced={"calibration_mode": "mpc_v2_calibration"}
    )
    assert form_default(form, "mpc_v2_plant_preset") == "small_room"
    assert _advanced(entry)["mpc_v2_plant_preset"] == "small_room"


async def test_the_delays_survive_taking_the_sensor_out(hass):
    entry = await _entry(
        hass,
        {
            "window_sensors": WINDOW_ID,
            "window_off_delay": 125,
            "window_off_delay_after": 30,
        },
    )

    await _options_flow(
        hass,
        entry,
        clear=["window_sensors"],
        user={"window_off_delay": {"hours": 1, "minutes": 0, "seconds": 0}},
    )

    assert entry.options["window_sensors"] is None
    assert entry.options["window_off_delay"] == 125
    assert entry.options["window_off_delay_after"] == 30


@pytest.mark.parametrize(
    ("key", "fallback"),
    [
        ("window_off_delay", 0),
        ("window_off_delay_after", 0),
        ("door_off_delay", 0),
        ("door_off_delay_after", 0),
        ("availability_guard_grace_seconds", 600),
    ],
)
async def test_saving_replaces_a_hidden_duration_the_setup_refuses(hass, key, fallback):
    set_room_sensor(hass, 19.0)
    await build_devices(hass, GENERIC_HEAT_TRV)
    entry = make_entry(GENERIC_HEAT_TRV)
    entry.add_to_hass(hass)

    for stored, seconds in (
        ({"hours": 0, "minutes": 2, "seconds": 0}, 120),
        ([30], fallback),
    ):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, key: stored}
        )
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_ERROR

        await _options_flow(hass, entry)

        assert entry.options[key] == seconds
        assert entry.state is ConfigEntryState.LOADED


async def test_a_new_entry_without_the_entities_stores_the_defaults(hass):
    set_room_sensor(hass, 19.0)
    await build_devices(hass, GENERIC_HEAT_TRV)
    manager = hass.config_entries.flow
    form = await open_full_user_form(hass)

    form = await manager.async_configure(
        form["flow_id"],
        {"name": "Bare", "thermostat": [TRV_ID], "temperature_sensor": SENSOR_ID},
    )
    form = await manager.async_configure(
        form["flow_id"], {"calibration_mode": "pid_calibration"}
    )
    done = await manager.async_configure(form["flow_id"], {})
    await hass.async_block_till_done()

    options = done["result"].options
    assert options["window_off_delay"] == 0
    assert options["window_off_delay_after"] == 0
    assert options["door_off_delay"] == 0
    assert options["door_off_delay_after"] == 0
    assert options["availability_guard_grace_seconds"] == 600
    assert options["thermostat"][0]["advanced"]["mpc_v2_plant_preset"] == "auto"


async def test_a_selected_guard_stores_its_grace_period(hass):
    entry = await _entry(hass)

    await _options_flow(
        hass,
        entry,
        user={
            "availability_guard": GUARD_ID,
            "availability_guard_grace_seconds": {
                "hours": 0,
                "minutes": 15,
                "seconds": 0,
            },
        },
    )

    assert entry.options["availability_guard_grace_seconds"] == 900
