"""A new entity_id for one of Better Thermostat's own entities changes nothing else.

Home Assistant gives a running entity its new entity_id in place when the
entity's classes declare that they run on under it, and otherwise removes the
entity and adds it again. A thermostat that is removed stops regulating, so
each entity here has to be the same object after the rename, and whatever
follows the thermostat has to follow it to the new id.
"""

from collections.abc import Iterator
from dataclasses import replace
import logging
from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.const import ATTR_TEMPERATURE, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import (
    Entity,
    EntityPlatformState,
    _entity_class_requires_readd,
)
from homeassistant.helpers.entity_platform import async_get_platforms
import pytest
from pytest_homeassistant.common import async_capture_events

from custom_components.better_thermostat import climate, number, sensor, switch
from custom_components.better_thermostat.utils.calibration.pid import (
    PIDState,
    build_pid_loop_key,
)
from custom_components.better_thermostat.utils.const import (
    EVENT_TARGET_CHANGED,
    CalibrationMode,
)

from .conftest import (
    BT_ENTITY,
    DOMAIN,
    WINDOW_ID,
    WRITE_BUDGET,
    assert_write_is,
    build_devices,
    counting_reloads,
    make_entry,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, HEAT_ONLY, SEPARATE_COOLER

RENAMED = "climate.living_room_heating"

PID_TRV = replace(
    GENERIC_HEAT_TRV, calibration_mode=CalibrationMode.PID_CALIBRATION.value
)


def _entity(hass, entity_id: str) -> Entity:
    """The running entity object behind ``entity_id``."""
    found = [
        platform.entities[entity_id]
        for platform in async_get_platforms(hass, DOMAIN)
        if entity_id in platform.entities
    ]
    assert len(found) == 1, entity_id
    return found[0]


async def _rename(hass, old: str, new: str) -> None:
    """Give an entity a new entity_id, as the entity settings dialog does."""
    er.async_get(hass).async_update_entity(old, new_entity_id=new)
    await hass.async_block_till_done()


async def _started_pid_room(hass):
    """Start a room whose TRV regulates on PID, with a window sensor."""
    set_room_sensor(hass, 18.0)
    hass.states.async_set(WINDOW_ID, "off")
    (trv,) = await build_devices(hass, PID_TRV)
    entry = make_entry(PID_TRV, with_window=True)
    await setup_entry(hass, entry)
    return trv, entry, await wait_for_startup(hass, entry)


def _own_entity_ids(hass, entry) -> list[str]:
    """Return every entity of the entry that is running."""
    return [
        reg_entry.entity_id
        for reg_entry in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if reg_entry.disabled_by is None
    ]


def _entity_classes() -> Iterator[type[Entity]]:
    """Yield every entity class the platforms define."""
    for platform in (climate, number, sensor, switch):
        for item in vars(platform).values():
            if (
                isinstance(item, type)
                and issubclass(item, Entity)
                and item.__module__ == platform.__name__
            ):
                yield item


@pytest.mark.parametrize("entity_class", _entity_classes(), ids=lambda c: c.__name__)
def test_no_entity_class_is_removed_and_added_again(entity_class):
    """Every entity class declares that it runs on under a new entity_id."""
    assert not _entity_class_requires_readd(entity_class)


async def test_every_entity_keeps_running_under_a_new_id(
    hass, entity_registry_enabled_by_default, caplog
):
    """Whichever entity the user renames, it is the same one afterwards."""
    _trv, entry, _bt = await _started_pid_room(hass)
    entity_ids = _own_entity_ids(hass, entry)
    assert {entity_id.split(".")[0] for entity_id in entity_ids} == {
        "binary_sensor",
        "climate",
        "number",
        "sensor",
        "switch",
    }
    caplog.clear()

    async with counting_reloads(hass, entry) as reloads:
        for old in entity_ids:
            entity = _entity(hass, old)
            before = hass.states.get(old)
            assert before is not None, old
            new = f"{old}_renamed"

            await _rename(hass, old, new)

            assert _entity(hass, new) is entity
            assert entity._platform_state is EntityPlatformState.ADDED
            assert hass.states.get(old) is None
            after = hass.states.get(new)
            assert after is not None, new
            assert after.state == before.state, new

    assert not reloads
    assert [r.message for r in caplog.records if r.levelno >= logging.WARNING] == []


@pytest.mark.parametrize(
    "device_role", [HEAT_ONLY, SEPARATE_COOLER], indirect=True, ids=profile_id
)
async def test_a_renamed_thermostat_goes_on_regulating(hass, device_role):
    """The control loop, the targets and the listeners outlive the rename."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(device_role.scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    control_task = bt._control_task
    assert control_task is not None
    target = bt.heat_target_temperature
    trv = device_role.thermostat

    await _rename(hass, BT_ENTITY, RENAMED)

    assert entry.runtime_data.climate is bt
    assert bt._control_task is control_task
    assert not control_task.done()
    assert bt.heat_target_temperature == target

    trv.set_temperature_calls.clear()
    set_room_sensor(hass, 16.0)
    with patch(WRITE_BUDGET, 0.0):
        assert await wait_for(hass, lambda: bt.room_temperature == 16.0)
        assert await wait_for(hass, lambda: trv.set_temperature_calls)
    assert_write_is(
        trv.set_temperature_calls[-1],
        target - 16.0 + trv.profile.current_temperature,
        trv.profile,
    )


async def test_a_renamed_thermostat_still_hears_its_window(hass):
    """An opened window turns the heating off under the new entity_id."""
    _trv, _entry, _bt = await _started_pid_room(hass)
    await _rename(hass, BT_ENTITY, RENAMED)

    hass.states.async_set(WINDOW_ID, "on")

    assert await wait_for(
        hass, lambda: hass.states.get(RENAMED).attributes["window_open"] is True
    )


async def test_a_renamed_thermostat_keeps_what_it_learned(hass):
    """The learned gains stay in memory and are saved by the same owner."""
    trv, _entry, bt = await _started_pid_room(hass)
    state_mgr = bt.state_mgr
    key = build_pid_loop_key(bt, trv.entity_id)
    state_mgr.set_pid(key, PIDState(pid_kp=77.0))

    await _rename(hass, BT_ENTITY, RENAMED)

    assert bt.state_mgr is state_mgr
    assert bt.state_in_memory is state_mgr
    assert state_mgr.get_pid(key).pid_kp == 77.0


async def test_a_target_set_under_the_new_id_survives_a_reload(hass):
    """The saved state is found under the new entity_id at the next start."""
    _trv, entry, _bt = await _started_pid_room(hass)
    await _rename(hass, BT_ENTITY, RENAMED)
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": RENAMED, ATTR_TEMPERATURE: 23.5},
        blocking=True,
    )

    assert await hass.config_entries.async_reload(entry.entry_id)
    await wait_for_startup(hass, entry)

    assert hass.states.get(RENAMED).attributes[ATTR_TEMPERATURE] == 23.5
    assert hass.states.get(BT_ENTITY) is None


async def test_the_target_change_event_names_the_new_id(hass):
    """An automation reads the thermostat's current entity_id off the event."""
    await _started_pid_room(hass)
    await _rename(hass, BT_ENTITY, RENAMED)
    events = async_capture_events(hass, EVENT_TARGET_CHANGED)

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": RENAMED, ATTR_TEMPERATURE: 23.5},
        blocking=True,
    )

    assert await wait_for(hass, lambda: events)
    assert events[-1].data["entity_id"] == RENAMED


@pytest.mark.parametrize("renames", [1, 2])
async def test_the_entities_of_a_renamed_thermostat_follow_it(
    hass, entity_registry_enabled_by_default, renames
):
    """A state published under the new id reaches the numbers, sensors and switches.

    Every step publishes the thermostat only, with no control cycle and no
    announcement of learned state, so the subscription to the thermostat's
    state is the one way the values can arrive.
    """
    _trv, entry, bt = await _started_pid_room(hass)
    registry = er.async_get(hass)
    offset_entity_id, pause_entity_id, slope_entity_id, pid_output_entity_id = (
        registry.async_get_entity_id(domain, DOMAIN, f"{bt.unique_id}_{suffix}")
        for domain, suffix in (
            ("number", "target_offset"),
            ("switch", "pause_learning"),
            ("sensor", "temp_slope"),
            ("sensor", "pid_output"),
        )
    )
    current = BT_ENTITY
    for count in range(renames):
        renamed = f"{RENAMED}_{count}"
        await _rename(hass, current, renamed)
        current = renamed

    bt.target_offset = 1.5
    bt.learning_paused = True
    bt.temperature_slope = 0.0123
    bt.async_write_ha_state()
    await hass.async_block_till_done()

    assert hass.states.get(offset_entity_id).state == "1.5"
    assert hass.states.get(pause_entity_id).state == "on"
    assert float(hass.states.get(slope_entity_id).state) == pytest.approx(0.0123)

    bt.bt_hvac_mode = HVACMode.OFF
    bt.async_write_ha_state()
    await hass.async_block_till_done()
    assert hass.states.get(pid_output_entity_id).state == STATE_UNAVAILABLE


async def test_every_switch_of_a_renamed_thermostat_follows_it(
    hass, entity_registry_enabled_by_default
):
    """Each kind of switch reads its position off a state under the new id."""
    trv, _entry, bt = await _started_pid_room(hass)
    registry = er.async_get(hass)
    switch_ids = {
        unique_id: registry.async_get_entity_id("switch", DOMAIN, unique_id)
        for unique_id in (
            f"{bt.unique_id}_release_devices",
            f"{bt.unique_id}_window_detection",
            switch.BetterThermostatReleaseTrvSwitch.build_unique_id(
                bt.unique_id, trv.entity_id
            ),
            switch.BetterThermostatChildLockSwitch.build_unique_id(
                bt.unique_id, trv.entity_id
            ),
        )
    }
    before = {
        entity_id: hass.states.get(entity_id).state for entity_id in switch_ids.values()
    }
    assert set(before.values()) == {"on", "off"}
    await _rename(hass, BT_ENTITY, RENAMED)

    bt.devices_released = True
    bt.released_trvs.add(trv.entity_id)
    bt.kernel_state = replace(bt.kernel_state, window_detection=False)
    bt.real_trvs[trv.entity_id].advanced["child_lock"] = True
    bt.async_write_ha_state()
    await hass.async_block_till_done()

    assert {entity_id: hass.states.get(entity_id).state for entity_id in before} == {
        entity_id: "off" if state == "on" else "on"
        for entity_id, state in before.items()
    }


async def test_a_renamed_child_lock_switch_is_restored(
    hass, entity_registry_enabled_by_default
):
    """The lock set before the switch was renamed is back after a reload."""
    trv, entry, bt = await _started_pid_room(hass)
    lock_id = er.async_get(hass).async_get_entity_id(
        "switch",
        DOMAIN,
        switch.BetterThermostatChildLockSwitch.build_unique_id(
            bt.unique_id, trv.entity_id
        ),
    )
    assert lock_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": lock_id}, blocking=True
    )
    renamed = "switch.living_room_lock"
    await _rename(hass, lock_id, renamed)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await wait_for_startup(hass, entry)

    assert hass.states.get(renamed).state == "on"
    assert hass.states.get(lock_id) is None


async def test_a_stranger_under_the_old_id_does_not_move_the_entities(
    hass, entity_registry_enabled_by_default
):
    """Another entity that takes the freed entity_id is not read as the thermostat."""
    _trv, _entry, bt = await _started_pid_room(hass)
    offset_entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{bt.unique_id}_target_offset"
    )
    await _rename(hass, BT_ENTITY, RENAMED)
    shown = hass.states.get(offset_entity_id).state
    bt.target_offset = 1.5

    hass.states.async_set(BT_ENTITY, "heat")
    await hass.async_block_till_done()

    assert hass.states.get(offset_entity_id).state == shown
