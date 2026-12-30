"""Integration tests for Better Thermostat's purpose-specific triggers.

Home Assistant 2026 exposes integration triggers under their own domain section
in the Automation Editor via ``async_get_triggers_for_target`` and validates and
runs them via ``trigger: better_thermostat.<key>`` with ``target`` and
``options``. These tests exercise discovery, state transitions, ``for`` holds,
area-wide ``behavior`` modes, and isolation from unrelated entities.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import cast

from homeassistant.components import automation
from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.websocket_api.automation import (
    async_get_triggers_for_target,
)
from homeassistant.const import CONF_OPTIONS, CONF_TARGET, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.better_thermostat.core.desired import AnomalyCode
from custom_components.better_thermostat.utils.const import ATTR_STATE_ANOMALIES, DOMAIN

from .conftest import (
    BT_ENTITY,
    WINDOW_ID,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import (
    GENERIC_HEAT_TRV,
    MPC_V2_VALVE_TRV,
    SPARE_TRV_ID,
    DeviceProfile,
)

MPC_V2_TRIGGERS = {
    f"{DOMAIN}.heat_loss_detected",
    f"{DOMAIN}.additional_heat_source_detected",
    f"{DOMAIN}.sustained_heat_loss_detected",
}
CONTACT_TRIGGERS = {f"{DOMAIN}.window_opened", f"{DOMAIN}.window_closed"}
ANOMALY_CLIMATE_TRIGGERS = {
    f"{DOMAIN}.suspected_open_window_detected",
    f"{DOMAIN}.no_heat_delivery_detected",
}
THERMOSTAT_TRIGGERS = {
    f"{DOMAIN}.airing_finished",
    f"{DOMAIN}.degraded_mode_entered",
    f"{DOMAIN}.device_error_detected",
    f"{DOMAIN}.heating_blocked",
    f"{DOMAIN}.target_temperature_reached",
}
ALL_BT_TRIGGERS = (
    MPC_V2_TRIGGERS | CONTACT_TRIGGERS | ANOMALY_CLIMATE_TRIGGERS | THERMOSTAT_TRIGGERS
)

SPARE_MPC_V2_TRV: DeviceProfile = replace(
    MPC_V2_VALVE_TRV,
    name="spare_mpc_v2_trv",
    entity_id=SPARE_TRV_ID,
    entity_name="spare trv",
)


def _bt_device_id(hass: HomeAssistant, entry_id: str) -> str:
    """Return the Better Thermostat device id for ``entry_id``."""
    registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(registry, entry_id):
        if reg_entry.domain == "climate" and reg_entry.device_id is not None:
            return reg_entry.device_id
    raise AssertionError(f"no climate device registered for entry {entry_id}")


def _entity_id_for(hass: HomeAssistant, entry_id: str, translation_key: str) -> str:
    """Return the entity id of ``translation_key`` created for ``entry_id``."""
    registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(registry, entry_id):
        if reg_entry.translation_key == translation_key:
            return reg_entry.entity_id
    raise AssertionError(
        f"no entity with translation_key={translation_key!r} for entry {entry_id}"
    )


def _bt_triggers_from(offered: set[str]) -> set[str]:
    """Filter an offered trigger set down to Better Thermostat's own triggers."""
    return {item for item in offered if item.startswith(f"{DOMAIN}.")}


def _set_entity_state(hass: HomeAssistant, entity_id: str, new_state: str) -> None:
    """Update ``entity_id``'s state while preserving its published attributes."""
    current = hass.states.get(entity_id)
    assert current is not None, f"missing state for {entity_id}"
    hass.states.async_set(entity_id, new_state, dict(current.attributes))


def _set_climate_anomalies(
    hass: HomeAssistant, entity_id: str, codes: list[str]
) -> None:
    """Republish ``entity_id`` with an updated ``anomalies`` attribute."""
    current = hass.states.get(entity_id)
    assert current is not None, f"missing state for {entity_id}"
    assert ATTR_STATE_ANOMALIES in current.attributes
    hass.states.async_set(
        entity_id, current.state, {**current.attributes, ATTR_STATE_ANOMALIES: codes}
    )


async def _setup_mpc_v2_room(
    hass: HomeAssistant,
    *,
    profile: DeviceProfile = MPC_V2_VALVE_TRV,
    name: str = "BT Test",
    with_window: bool = True,
    build: bool = True,
):
    """Set up an MPC v2 Better Thermostat room and wait for startup."""
    set_room_sensor(hass, 19.0)
    if with_window:
        hass.states.async_set(WINDOW_ID, "off")
    if build:
        await build_devices(hass, profile)
    entry = make_entry(profile, name=name, with_window=with_window)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    return entry, bt, _bt_device_id(hass, entry.entry_id)


async def _arm_automation(hass: HomeAssistant, trigger_config: dict[str, object]):
    """Register one automation with ``trigger_config`` and return recorded calls."""
    from homeassistant.setup import async_setup_component

    calls = async_mock_service(hass, "test", "automation")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "bt_trigger_test",
                    "triggers": [trigger_config],
                    "actions": [
                        {
                            "action": "test.automation",
                            "data": {"entity_id": "{{ trigger.entity_id }}"},
                        }
                    ],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    assert hass.states.async_entity_ids("automation")
    return calls


async def test_target_discovery_exposes_all_triggers_on_mpc_v2_with_window(
    hass: HomeAssistant,
) -> None:
    """An MPC v2 room with a contact sensor exposes all seven Better Thermostat triggers."""
    _entry, _bt, device_id = await _setup_mpc_v2_room(hass, with_window=True)

    offered = await async_get_triggers_for_target(
        hass, {"device_id": [device_id]}, expand_group=False
    )
    assert _bt_triggers_from(offered) == ALL_BT_TRIGGERS


async def test_target_discovery_hides_mpc_v2_and_contact_triggers_when_absent(
    hass: HomeAssistant, fake_trv
) -> None:
    """A room without MPC v2 and without contact sensor gets only climate anomaly triggers."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV, with_window=False)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    device_id = _bt_device_id(hass, entry.entry_id)

    offered = await async_get_triggers_for_target(
        hass, {"device_id": [device_id]}, expand_group=False
    )
    assert _bt_triggers_from(offered) == ANOMALY_CLIMATE_TRIGGERS | THERMOSTAT_TRIGGERS


async def test_target_discovery_shows_contact_triggers_without_mpc_v2(
    hass: HomeAssistant, fake_trv
) -> None:
    """A non-MPC-v2 room with a contact sensor exposes contact and anomaly triggers."""
    set_room_sensor(hass, 19.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(GENERIC_HEAT_TRV, with_window=True)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    device_id = _bt_device_id(hass, entry.entry_id)

    offered = await async_get_triggers_for_target(
        hass, {"device_id": [device_id]}, expand_group=False
    )
    assert _bt_triggers_from(offered) == (
        ANOMALY_CLIMATE_TRIGGERS | CONTACT_TRIGGERS | THERMOSTAT_TRIGGERS
    )


async def test_target_discovery_offers_none_for_foreign_device(
    hass: HomeAssistant,
) -> None:
    """A device from another integration receives no Better Thermostat triggers."""
    _entry, _bt, _bt_dev_id = await _setup_mpc_v2_room(hass, with_window=True)
    other_entry = MockConfigEntry(domain="other_integration")
    other_entry.add_to_hass(hass)
    foreign_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other_integration", "sensor_1")},
    )
    er.async_get(hass).async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        "other_integration",
        "foreign_opening",
        device_id=foreign_device.id,
        config_entry=other_entry,
        original_device_class=BinarySensorDeviceClass.OPENING,
    )
    await hass.async_block_till_done()

    offered = await async_get_triggers_for_target(
        hass, {"device_id": [foreign_device.id]}, expand_group=False
    )
    assert _bt_triggers_from(offered) == set()


async def test_heat_loss_detected_fires_on_transition_only(hass: HomeAssistant) -> None:
    """``heat_loss_detected`` fires on ``additional_loss`` entry and ignores repeats or recovery."""
    entry, _bt, device_id = await _setup_mpc_v2_room(hass)
    insulation_entity = _entity_id_for(hass, entry.entry_id, "insulation")
    _set_entity_state(hass, insulation_entity, "good")
    await hass.async_block_till_done()

    calls = await _arm_automation(
        hass,
        {
            "trigger": f"{DOMAIN}.heat_loss_detected",
            CONF_TARGET: {"device_id": device_id},
        },
    )

    _set_entity_state(hass, insulation_entity, "additional_loss")
    assert await wait_for(hass, lambda: len(calls) == 1)
    assert calls[0].data["entity_id"] == insulation_entity

    # Repeating the target state does not re-fire.
    _set_entity_state(hass, insulation_entity, "additional_loss")
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Coming back from unavailable into additional_loss does not fire.
    _set_entity_state(hass, insulation_entity, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    _set_entity_state(hass, insulation_entity, "additional_loss")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_sustained_heat_loss_detected_fires_on_detected(
    hass: HomeAssistant,
) -> None:
    """``sustained_heat_loss_detected`` fires on entering ``detected`` and ignores unavailable."""
    entry, _bt, device_id = await _setup_mpc_v2_room(hass)
    sustained_entity = _entity_id_for(
        hass, entry.entry_id, "sustained_heat_loss_detection"
    )
    _set_entity_state(hass, sustained_entity, "checking")
    await hass.async_block_till_done()

    calls = await _arm_automation(
        hass,
        {
            "trigger": f"{DOMAIN}.sustained_heat_loss_detected",
            CONF_TARGET: {"device_id": device_id},
        },
    )

    _set_entity_state(hass, sustained_entity, "detected")
    assert await wait_for(hass, lambda: len(calls) == 1)

    _set_entity_state(hass, sustained_entity, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    _set_entity_state(hass, sustained_entity, "detected")
    await hass.async_block_till_done()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("strength_option", "sequence", "expected_count"),
    [
        (None, ["none", "weak", "strong"], 1),
        (None, ["none", "strong"], 1),
        ("weak", ["none", "weak", "strong"], 1),
        ("weak", ["none", "strong"], 0),
        ("strong", ["none", "weak", "strong"], 1),
        ("strong", ["none", "strong"], 1),
    ],
    ids=[
        "default_weak_then_strong",
        "default_direct_strong",
        "weak_only_accepts_weak",
        "weak_only_ignores_strong",
        "strong_only_fires_on_upgrade",
        "strong_only_direct_strong",
    ],
)
async def test_additional_heat_source_detected_respects_strength(
    hass: HomeAssistant,
    strength_option: str | None,
    sequence: list[str],
    expected_count: int,
) -> None:
    """``additional_heat_source_detected`` honours the selected ``strength`` option."""
    entry, _bt, device_id = await _setup_mpc_v2_room(hass)
    heat_source_entity = _entity_id_for(hass, entry.entry_id, "additional_heat_source")
    _set_entity_state(hass, heat_source_entity, sequence[0])
    await hass.async_block_till_done()

    trigger_config: dict[str, object] = {
        "trigger": f"{DOMAIN}.additional_heat_source_detected",
        CONF_TARGET: {"device_id": device_id},
    }
    if strength_option is not None:
        trigger_config[CONF_OPTIONS] = {"strength": strength_option}

    calls = await _arm_automation(hass, trigger_config)

    for state in sequence[1:]:
        _set_entity_state(hass, heat_source_entity, state)
        await hass.async_block_till_done()

    assert len(calls) == expected_count


async def test_window_opened_and_closed_ignore_foreign_area_sensors(
    hass: HomeAssistant, fake_trv
) -> None:
    """``window_opened`` and ``window_closed`` watch only the BT contact sensor in an area."""
    set_room_sensor(hass, 19.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(GENERIC_HEAT_TRV, with_window=True)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    device_id = _bt_device_id(hass, entry.entry_id)

    area = ar.async_get(hass).async_get_or_create("Living Room")
    dr.async_get(hass).async_update_device(device_id, area_id=area.id)

    foreign_entry = MockConfigEntry(domain="other_integration")
    foreign_entry.add_to_hass(hass)
    foreign_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=foreign_entry.entry_id,
        identifiers={("other_integration", "window_contact")},
    )
    dr.async_get(hass).async_update_device(foreign_device.id, area_id=area.id)
    foreign_sensor = er.async_get(hass).async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        "other_integration",
        "foreign_window",
        device_id=foreign_device.id,
        config_entry=foreign_entry,
        original_device_class=BinarySensorDeviceClass.OPENING,
    )
    hass.states.async_set(
        foreign_sensor.entity_id,
        "off",
        {"device_class": BinarySensorDeviceClass.OPENING},
    )

    from homeassistant.setup import async_setup_component

    calls = async_mock_service(hass, "test", "window_event")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "bt_window_pair",
                    "triggers": [
                        {
                            "trigger": f"{DOMAIN}.window_opened",
                            CONF_TARGET: {"area_id": area.id},
                            "id": "opened",
                        },
                        {
                            "trigger": f"{DOMAIN}.window_closed",
                            CONF_TARGET: {"area_id": area.id},
                            "id": "closed",
                        },
                    ],
                    "actions": [
                        {
                            "action": "test.window_event",
                            "data": {"id": "{{ trigger.id }}"},
                        }
                    ],
                }
            ]
        },
    )
    await hass.async_block_till_done()

    # Foreign opening sensor in the same area must not trigger Better Thermostat's trigger.
    _set_entity_state(hass, foreign_sensor.entity_id, "on")
    await hass.async_block_till_done()
    assert calls == []

    # Real BT contact change fires opened, then closed.
    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(hass, lambda: len(calls) == 1)
    assert calls[0].data["id"] == "opened"

    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(hass, lambda: len(calls) == 2)
    assert calls[1].data["id"] == "closed"


@pytest.mark.parametrize(
    ("trigger_key", "code"),
    [
        ("suspected_open_window_detected", AnomalyCode.UNEXPECTED_RAPID_LOSS.value),
        ("no_heat_delivery_detected", AnomalyCode.NO_HEAT_DELIVERY.value),
    ],
)
async def test_climate_anomaly_triggers_fire_on_entry_and_ignore_unrelated_changes(
    hass: HomeAssistant, fake_trv, trigger_key: str, code: str
) -> None:
    """Climate anomaly triggers fire once when their code appears and ignore restarts."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    device_id = _bt_device_id(hass, entry.entry_id)

    calls = await _arm_automation(
        hass,
        {"trigger": f"{DOMAIN}.{trigger_key}", CONF_TARGET: {"device_id": device_id}},
    )

    other_code = (
        AnomalyCode.NO_HEAT_DELIVERY.value
        if code != AnomalyCode.NO_HEAT_DELIVERY.value
        else AnomalyCode.UNEXPECTED_RAPID_LOSS.value
    )
    # Adding a different anomaly does not fire this trigger.
    _set_climate_anomalies(hass, BT_ENTITY, [other_code])
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Adding this anomaly fires once.
    _set_climate_anomalies(hass, BT_ENTITY, [other_code, code])
    assert await wait_for(hass, lambda: len(calls) == 1)

    # Removing the other anomaly while keeping ours does not re-fire.
    _set_climate_anomalies(hass, BT_ENTITY, [code])
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Becoming unavailable and returning with the code active does not fire.
    current = hass.states.get(BT_ENTITY)
    assert current is not None
    saved_attrs = dict(current.attributes)
    saved_state = current.state
    hass.states.async_set(BT_ENTITY, STATE_UNAVAILABLE, {})
    await hass.async_block_till_done()
    hass.states.async_set(BT_ENTITY, saved_state, saved_attrs)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_for_duration_holds_cancels_and_survives_unrelated_updates(
    hass: HomeAssistant, fake_trv
) -> None:
    """``options.for`` delays firing, cancels on early clear, and survives unrelated updates."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    device_id = _bt_device_id(hass, entry.entry_id)

    calls = await _arm_automation(
        hass,
        {
            "trigger": f"{DOMAIN}.suspected_open_window_detected",
            CONF_TARGET: {"device_id": device_id},
            CONF_OPTIONS: {"for": {"seconds": 10}},
        },
    )

    # Start and clear before duration elapses -> cancelled.
    _set_climate_anomalies(hass, BT_ENTITY, [AnomalyCode.UNEXPECTED_RAPID_LOSS.value])
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    _set_climate_anomalies(hass, BT_ENTITY, [])
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Start, update unrelated attribute mid-hold, then cross duration -> fires.
    _set_climate_anomalies(hass, BT_ENTITY, [AnomalyCode.UNEXPECTED_RAPID_LOSS.value])
    await hass.async_block_till_done()
    current = hass.states.get(BT_ENTITY)
    assert current is not None
    hass.states.async_set(
        BT_ENTITY, current.state, {**current.attributes, "current_temperature": 18.5}
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    assert await wait_for(hass, lambda: len(calls) == 1)


async def test_behavior_all_and_first_for_area_heat_loss_detected(
    hass: HomeAssistant,
) -> None:
    """``behavior: all`` waits for all rooms without tripping on sibling enum sensors."""
    set_room_sensor(hass, 19.0)
    await build_devices(hass, MPC_V2_VALVE_TRV, SPARE_MPC_V2_TRV)

    entry1 = make_entry(MPC_V2_VALVE_TRV, name="Room One")
    entry2 = make_entry(SPARE_MPC_V2_TRV, name="Room Two")
    await setup_entry(hass, entry1)
    await setup_entry(hass, entry2)
    await wait_for_startup(hass, entry1)
    await wait_for_startup(hass, entry2)

    dev1 = _bt_device_id(hass, entry1.entry_id)
    dev2 = _bt_device_id(hass, entry2.entry_id)
    area = ar.async_get(hass).async_get_or_create("Upstairs")
    device_registry = dr.async_get(hass)
    device_registry.async_update_device(dev1, area_id=area.id)
    device_registry.async_update_device(dev2, area_id=area.id)

    ins1 = _entity_id_for(hass, entry1.entry_id, "insulation")
    ins2 = _entity_id_for(hass, entry2.entry_id, "insulation")
    _set_entity_state(hass, ins1, "good")
    _set_entity_state(hass, ins2, "good")
    await hass.async_block_till_done()

    from homeassistant.setup import async_setup_component

    calls = async_mock_service(hass, "test", "area_behavior")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "area_heat_loss_all_and_first",
                    "triggers": [
                        {
                            "trigger": f"{DOMAIN}.heat_loss_detected",
                            CONF_TARGET: {"area_id": area.id},
                            CONF_OPTIONS: {"behavior": "first"},
                            "id": "first",
                        },
                        {
                            "trigger": f"{DOMAIN}.heat_loss_detected",
                            CONF_TARGET: {"area_id": area.id},
                            CONF_OPTIONS: {"behavior": "all"},
                            "id": "all",
                        },
                    ],
                    "actions": [
                        {
                            "action": "test.area_behavior",
                            "data": {"id": "{{ trigger.id }}"},
                        }
                    ],
                }
            ]
        },
    )
    await hass.async_block_till_done()

    _set_entity_state(hass, ins1, "additional_loss")
    assert await wait_for(hass, lambda: len(calls) == 1)
    assert calls[0].data["id"] == "first"

    _set_entity_state(hass, ins2, "additional_loss")
    assert await wait_for(hass, lambda: len(calls) == 2)
    assert calls[1].data["id"] == "all"


async def test_behavior_all_skips_room_with_anomaly_detection_off(
    hass: HomeAssistant,
) -> None:
    """``behavior: all`` excludes a room whose Anomaly Detection switch is turned off."""
    set_room_sensor(hass, 19.0)
    await build_devices(hass, MPC_V2_VALVE_TRV, SPARE_MPC_V2_TRV)

    entry1 = make_entry(MPC_V2_VALVE_TRV, name="Room One")
    entry2 = make_entry(SPARE_MPC_V2_TRV, name="Room Two")
    await setup_entry(hass, entry1)
    await setup_entry(hass, entry2)
    await wait_for_startup(hass, entry1)
    await wait_for_startup(hass, entry2)

    dev1 = _bt_device_id(hass, entry1.entry_id)
    dev2 = _bt_device_id(hass, entry2.entry_id)
    area = ar.async_get(hass).async_get_or_create("Downstairs")
    device_registry = dr.async_get(hass)
    device_registry.async_update_device(dev1, area_id=area.id)
    device_registry.async_update_device(dev2, area_id=area.id)

    climate1 = _entity_id_for(hass, entry1.entry_id, "better_thermostat")
    switch2 = _entity_id_for(hass, entry2.entry_id, "anomaly_detection")

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch2}, blocking=True
    )
    await hass.async_block_till_done()

    calls = await _arm_automation(
        hass,
        {
            "trigger": f"{DOMAIN}.suspected_open_window_detected",
            CONF_TARGET: {"area_id": area.id},
            CONF_OPTIONS: {"behavior": "all"},
        },
    )

    _set_climate_anomalies(hass, climate1, [AnomalyCode.UNEXPECTED_RAPID_LOSS.value])
    assert await wait_for(hass, lambda: len(calls) == 1)
    assert cast("str", calls[0].data["entity_id"]) == climate1
