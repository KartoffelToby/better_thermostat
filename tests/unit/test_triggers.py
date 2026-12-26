"""Unit and schema contract tests for Better Thermostat automation triggers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import cast

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import CONF_OPTIONS, CONF_TARGET, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.trigger.descriptions import _TRIGGERS_DESCRIPTION_SCHEMA
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry
import yaml

from custom_components.better_thermostat import DOMAIN, BetterThermostatData, trigger
from custom_components.better_thermostat.core.decide import KernelState
from custom_components.better_thermostat.core.desired import AnomalyCode
from custom_components.better_thermostat.trigger import (
    CONF_STRENGTH,
    HEAT_SOURCE_STRENGTH_STATES,
    TRIGGERS,
    AdditionalHeatSourceDetectedTrigger,
    HeatLossDetectedTrigger,
    _anomaly_detection_active,
    _has_anomaly,
)
from custom_components.better_thermostat.utils.const import ATTR_STATE_ANOMALIES
from tests.factories import ThermostatStandIn

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPONENT = REPO_ROOT / "custom_components" / "better_thermostat"
TRIGGERS_YAML = COMPONENT / "triggers.yaml"
STRINGS_JSON = COMPONENT / "strings.json"
EN_JSON = COMPONENT / "translations" / "en.json"
ICONS_JSON = COMPONENT / "icons.json"

EXPECTED_TRIGGERS = {
    "airing_finished",
    "heat_loss_detected",
    "suspected_open_window_detected",
    "window_opened",
    "window_closed",
    "additional_heat_source_detected",
    "no_heat_delivery_detected",
    "sustained_heat_loss_detected",
    "degraded_mode_entered",
    "device_error_detected",
    "heating_blocked",
    "target_temperature_reached",
}

_IMPORT_PROBE = """
import importlib, json, sys
importlib.import_module("custom_components.better_thermostat.trigger")
print(json.dumps([name for name in {forbidden!r} if name in sys.modules]))
"""


def _load_triggers_yaml() -> dict[str, dict[str, object]]:
    raw = yaml.safe_load(TRIGGERS_YAML.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return {
        str(key): cast("dict[str, object]", value)
        for key, value in raw.items()
        if not str(key).startswith(".")
    }


def _load_json(path: Path) -> dict[str, object]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast("dict[str, object]", loaded)


def test_triggers_yaml_matches_home_assistant_description_schema() -> None:
    """The trigger descriptions parse under Home Assistant's trigger schema."""
    raw = yaml.safe_load(TRIGGERS_YAML.read_text(encoding="utf-8"))
    validated = _TRIGGERS_DESCRIPTION_SCHEMA(raw)
    assert set(validated) == EXPECTED_TRIGGERS


def test_trigger_keys_match_across_code_yaml_strings_and_icons() -> None:
    """Code, triggers.yaml, strings.json and icons.json declare the same triggers."""
    yaml_triggers = _load_triggers_yaml()
    strings_triggers = _load_json(STRINGS_JSON).get("triggers")
    icons_triggers = _load_json(ICONS_JSON).get("triggers")

    assert isinstance(strings_triggers, dict)
    assert isinstance(icons_triggers, dict)
    assert set(TRIGGERS) == EXPECTED_TRIGGERS
    assert set(yaml_triggers) == EXPECTED_TRIGGERS
    assert set(strings_triggers) == EXPECTED_TRIGGERS
    assert set(icons_triggers) == EXPECTED_TRIGGERS


def test_trigger_fields_and_selector_options_are_cataloged() -> None:
    """Every field in triggers.yaml and the strength selector have English labels."""
    yaml_triggers = _load_triggers_yaml()
    strings_triggers = cast("dict[str, object]", _load_json(STRINGS_JSON)["triggers"])

    for trigger_key, spec in yaml_triggers.items():
        fields = spec.get("fields", {})
        assert isinstance(fields, dict)
        catalog_entry = strings_triggers[trigger_key]
        assert isinstance(catalog_entry, dict)
        catalog_fields = catalog_entry.get("fields", {})
        assert isinstance(catalog_fields, dict)
        assert set(catalog_fields) == set(fields), trigger_key
        for field_key in fields:
            field_entry = catalog_fields[field_key]
            assert isinstance(field_entry, dict)
            name = field_entry.get("name")
            assert isinstance(name, str) and bool(name.strip()), (
                trigger_key,
                field_key,
            )

    strength_field = cast(
        "dict[str, object]",
        cast(
            "dict[str, object]",
            yaml_triggers["additional_heat_source_detected"]["fields"],
        )[CONF_STRENGTH],
    )
    select_cfg = cast(
        "dict[str, object]",
        cast("dict[str, object]", strength_field["selector"])["select"],
    )
    yaml_options = select_cfg["options"]
    assert isinstance(yaml_options, list)
    assert set(yaml_options) == {"any", "weak", "strong"}

    en_selectors = cast("dict[str, object]", _load_json(EN_JSON)["selector"])
    strength_selector = cast("dict[str, object]", en_selectors["heat_source_strength"])
    strength_options = strength_selector["options"]
    assert isinstance(strength_options, dict)
    assert set(strength_options) == set(yaml_options)


def test_trigger_icons_use_mdi_trigger_key() -> None:
    """Every trigger icon entry declares a Material Design icon under ``trigger``."""
    icons_triggers = cast("dict[str, object]", _load_json(ICONS_JSON)["triggers"])
    for key, entry in icons_triggers.items():
        assert isinstance(entry, dict), key
        assert set(entry) == {"trigger"}, key
        icon = entry["trigger"]
        assert isinstance(icon, str) and icon.startswith("mdi:"), key


def test_importing_trigger_module_leaves_persistence_and_numpy_unloaded() -> None:
    """Importing the trigger platform leaves state_manager and numpy unloaded."""
    forbidden = ["custom_components.better_thermostat.utils.state_manager", "numpy"]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
    )
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE.format(forbidden=forbidden)],
        capture_output=True,
        check=True,
        cwd=REPO_ROOT,
        env=env,
        text=True,
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


async def test_async_get_triggers_returns_declared_triggers(
    hass: HomeAssistant,
) -> None:
    """``async_get_triggers`` returns the declared trigger classes."""
    assert await trigger.async_get_triggers(hass) == TRIGGERS


async def test_additional_heat_source_trigger_schema_and_options(
    hass: HomeAssistant,
) -> None:
    """Strength option defaults to ``any`` and rejects unsupported values."""
    target = {CONF_TARGET: {"entity_id": "sensor.room_additional_heat_source"}}

    default_config = await AdditionalHeatSourceDetectedTrigger.async_validate_config(
        hass, dict(target)
    )
    assert default_config[CONF_OPTIONS][CONF_STRENGTH] == "any"

    for strength in ("weak", "strong"):
        config = await AdditionalHeatSourceDetectedTrigger.async_validate_config(
            hass, {**target, CONF_OPTIONS: {CONF_STRENGTH: strength}}
        )
        assert config[CONF_OPTIONS][CONF_STRENGTH] == strength

    with pytest.raises(vol.Invalid):
        await AdditionalHeatSourceDetectedTrigger.async_validate_config(
            hass, {**target, CONF_OPTIONS: {CONF_STRENGTH: "extreme"}}
        )

    assert set(HEAT_SOURCE_STRENGTH_STATES) == {"any", "weak", "strong"}


def test_entity_filter_keeps_only_matching_bt_translation_key(
    hass: HomeAssistant,
) -> None:
    """``entity_filter`` keeps only Better Thermostat entities with the trigger's key."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "bt_room")}
    )
    registry = er.async_get(hass)
    insulation = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "bt_1_insulation",
        device_id=device.id,
        config_entry=entry,
        translation_key="insulation",
        original_device_class=SensorDeviceClass.ENUM,
    )
    heat_source = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "bt_1_additional_heat_source",
        device_id=device.id,
        config_entry=entry,
        translation_key="additional_heat_source",
        original_device_class=SensorDeviceClass.ENUM,
    )
    foreign = registry.async_get_or_create(
        "sensor",
        "other_integration",
        "foreign_enum",
        translation_key="insulation",
        original_device_class=SensorDeviceClass.ENUM,
    )
    hass.states.async_set(
        "sensor.not_in_registry", "good", {"device_class": SensorDeviceClass.ENUM}
    )
    trigger_instance = HeatLossDetectedTrigger(
        hass,
        trigger.TriggerConfig(
            key=f"{DOMAIN}.heat_loss_detected",
            target={"device_id": [device.id]},
            options={},
        ),
    )

    filtered = trigger_instance.entity_filter(
        {
            insulation.entity_id,
            heat_source.entity_id,
            foreign.entity_id,
            "sensor.not_in_registry",
        }
    )
    assert filtered == {insulation.entity_id}


def test_anomaly_detection_active_handles_missing_and_loaded_entries(
    hass: HomeAssistant,
) -> None:
    """``_anomaly_detection_active`` reflects the climate kernel flag when loaded."""
    assert _anomaly_detection_active(hass, "climate.unregistered") is True

    orphan_entry = er.async_get(hass).async_get_or_create(
        "climate", DOMAIN, "orphan_bt_climate"
    )
    assert _anomaly_detection_active(hass, orphan_entry.entity_id) is True

    config_entry = MockConfigEntry(domain=DOMAIN, data={})
    config_entry.add_to_hass(hass)
    attached = er.async_get(hass).async_get_or_create(
        "climate", DOMAIN, "attached_bt_climate", config_entry=config_entry
    )
    # Not loaded yet
    assert _anomaly_detection_active(hass, attached.entity_id) is True

    # Loaded with non-BT runtime_data
    config_entry.mock_state(hass, config_entry.state.LOADED)
    config_entry.runtime_data = "unexpected"
    assert _anomaly_detection_active(hass, attached.entity_id) is True

    # Loaded with BetterThermostatData(climate=None)
    config_entry.runtime_data = BetterThermostatData(climate=None)
    assert _anomaly_detection_active(hass, attached.entity_id) is True

    # Loaded with ThermostatStandIn carrying kernel_state
    bt = ThermostatStandIn()
    bt.kernel_state = KernelState(anomaly_detection=False)
    config_entry.runtime_data = BetterThermostatData(climate=bt)
    assert _anomaly_detection_active(hass, attached.entity_id) is False

    bt.kernel_state = KernelState(anomaly_detection=True)
    assert _anomaly_detection_active(hass, attached.entity_id) is True


def test_has_anomaly_narrows_attribute_payload() -> None:
    """``_has_anomaly`` accepts only list payloads containing the target code."""
    code = AnomalyCode.UNEXPECTED_RAPID_LOSS
    assert _has_anomaly(State("climate.room", "heat", {}), code) is False
    assert (
        _has_anomaly(State("climate.room", "heat", {ATTR_STATE_ANOMALIES: "bad"}), code)
        is False
    )
    assert (
        _has_anomaly(
            State(
                "climate.room",
                "heat",
                {ATTR_STATE_ANOMALIES: [AnomalyCode.NO_HEAT_DELIVERY.value]},
            ),
            code,
        )
        is False
    )
    assert (
        _has_anomaly(
            State("climate.room", "heat", {ATTR_STATE_ANOMALIES: [code.value]}), code
        )
        is True
    )
    assert (
        _has_anomaly(
            State(
                "climate.room", STATE_UNAVAILABLE, {ATTR_STATE_ANOMALIES: [code.value]}
            ),
            code,
        )
        is True
    )
