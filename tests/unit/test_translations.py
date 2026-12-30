"""Consistency checks for the Better Thermostat localization catalogs."""

from __future__ import annotations

import ast
from collections.abc import Mapping
import importlib
import json
from pathlib import Path
import re
from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.data_entry_flow import section
import pytest
import yaml

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.desired import HeatingBlock
from custom_components.better_thermostat.core.fsm.airing import AiringPhase
from custom_components.better_thermostat.utils.automation_state import (
    SELECTABLE_HEATING_BLOCKS,
)
from custom_components.better_thermostat.utils.calibration.pid import PID_GAIN_LIMITS
from custom_components.better_thermostat.utils.const import (
    ATTR_STATE_ACTIVE_OVERRIDES,
    ATTR_STATE_AIRING,
    ATTR_STATE_HEATING_BLOCKED_BY,
    Override,
)

ROOT = Path(__file__).parents[2]
COMPONENT = ROOT / "custom_components" / "better_thermostat"
TRANSLATIONS = COMPONENT / "translations"
PROJECT_INLANG = ROOT / "project.inlang.json"

ALL_LANGUAGES = sorted(path.stem for path in TRANSLATIONS.glob("*.json"))
LANGUAGES = [language for language in ALL_LANGUAGES if language != "en"]

ENTITY_TRANSLATION_KEYS = {
    "climate": {"better_thermostat"},
    "binary_sensor": {
        "suspected_open_window",
        "window_door",
        "no_heat_delivery",
        "valve_stuck_open",
        "valve_at_rest",
    },
    "sensor": {
        "external_temp_ema",
        "external_temp_ema_1h",
        "temp_slope",
        "heating_power",
        "heat_loss",
        "virtual_temp",
        "mpc_gain",
        "mpc_loss",
        "mpc_ka",
        "mpc_v2_virtual_temp",
        "mpc_v2_coupling",
        "mpc_v2_disturbance",
        "mpc_v2_predicted_disturbance",
        "mpc_v2_sleep_correction",
        "mpc_v2_room_time_constant",
        "sustained_heat_loss_detection",
        "insulation",
        "additional_heat_source",
        "pid_output",
        "pid_error",
        "pid_i_term",
        "pid_d_term",
        "target_change",
        "mode_change",
        "trv_status",
        "presence",
        "expected_return",
        "airing",
        "heat_supply",
        "trv_operating_status",
        "trv_operating_status_no_trv",
        "trv_battery",
        "trv_battery_no_trv",
    },
    "number": {
        *(
            f"preset_{preset}{suffix}"
            for preset in (
                "eco",
                "away",
                "boost",
                "comfort",
                "home",
                "sleep",
                "activity",
            )
            for suffix in ("", "_min", "_max")
        ),
        "pid_kp",
        "pid_ki",
        "pid_kd",
        "pid_kp_no_trv",
        "pid_ki_no_trv",
        "pid_kd_no_trv",
        "valve_max_opening",
        "valve_max_opening_no_trv",
        "target_offset",
        "airing_temperature_drop",
        "sleep_valve_tolerance",
    },
    "switch": {
        "release_devices",
        "release_trv",
        "release_trv_no_trv",
        "child_lock",
        "child_lock_no_trv",
        "pause_learning",
        "window_detection",
        "learn_return_times",
        "anomaly_detection",
        "anomaly_suppression",
    },
}


def _flatten(obj: Mapping[str, object], prefix: str = "") -> dict[str, object]:
    """Flatten nested dictionary values into dotted-key paths."""
    flat: dict[str, object] = {}
    for key, value in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value:
            flat.update(_flatten(value, path))
        else:
            flat[path] = value
    return flat


def test_flatten_preserves_empty_object_leaves():
    """Empty catalog objects must remain visible to value validation."""
    assert _flatten({"config": {"name": {}}}) == {"config.name": {}}


def _load_json(path: Path) -> dict[str, object]:
    """Load a JSON object from path."""
    value = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(value, dict), f"{path} must contain a JSON object"
    return value


def _section(value: object, *keys: str) -> dict[str, object]:
    """Return the JSON object at ``keys`` below ``value``."""
    for key in keys:
        assert isinstance(value, dict)
        value = value[key]
    assert isinstance(value, dict)
    return value


def _is_mdi_icon(icon: object) -> bool:
    """Return whether ``icon`` names a Material Design icon."""
    return isinstance(icon, str) and icon.startswith("mdi:")


def _load(path: Path) -> dict[str, object]:
    """Load and flatten a translation catalog."""
    return _flatten(_load_json(path))


def _placeholders(text: object) -> list[str]:
    """Return sorted placeholder tokens found in a translation string."""
    assert isinstance(text, str), f"translation value must be a string, got {text!r}"
    return sorted(re.findall(r"\{[^}]*\}", text))


def test_strings_json_matches_en_json():
    """The authoring source and runtime English catalog must be identical."""
    assert _load(COMPONENT / "strings.json") == _load(TRANSLATIONS / "en.json")


def test_inlang_languages_match_translation_catalogs():
    """Every catalog must be discoverable by the Inlang contributor tooling."""
    project = _load_json(PROJECT_INLANG)

    assert project["sourceLanguageTag"] == "en"
    language_tags = project["languageTags"]
    assert isinstance(language_tags, list)
    assert sorted(language_tags) == ALL_LANGUAGES
    assert (
        _section(project, "plugin.inlang.i18next")["pathPattern"]
        == "./custom_components/better_thermostat/translations/{languageTag}.json"
    )


@pytest.mark.parametrize("lang", ALL_LANGUAGES)
def test_translation_values_are_non_empty_strings(lang: str):
    """Catalog leaves must contain non-empty text rather than nulls or objects."""
    invalid = {
        key: value
        for key, value in _load(TRANSLATIONS / f"{lang}.json").items()
        if not isinstance(value, str) or not value.strip()
    }
    assert not invalid, f"{lang}.json has invalid translation values: {invalid}"


@pytest.mark.parametrize("lang", LANGUAGES)
def test_no_unknown_keys(lang: str):
    """Translation files must not contain keys absent from English."""
    english = _load(TRANSLATIONS / "en.json")
    translated = _load(TRANSLATIONS / f"{lang}.json")
    unknown = sorted(key for key in translated if key not in english)
    assert not unknown, f"{lang}.json has keys unknown to en.json: {unknown}"


@pytest.mark.parametrize("lang", LANGUAGES)
def test_all_keys_translated(lang: str):
    """Every catalog must cover every key of the English one."""
    english = _load(TRANSLATIONS / "en.json")
    translated = _load(TRANSLATIONS / f"{lang}.json")
    missing = sorted(english.keys() - translated.keys())
    assert not missing, f"{lang}.json is missing keys: {missing}"


@pytest.mark.parametrize("lang", LANGUAGES)
def test_placeholders_match(lang: str):
    """Shared keys must preserve exactly the English placeholders."""
    english = _load(TRANSLATIONS / "en.json")
    translated = _load(TRANSLATIONS / f"{lang}.json")
    mismatched = {
        key: (english[key], translated[key])
        for key in english.keys() & translated.keys()
        if _placeholders(english[key]) != _placeholders(translated[key])
    }
    assert not mismatched, f"{lang}.json placeholder mismatch: {mismatched}"


def test_entity_translation_catalog_covers_platform_keys():
    """All stable translation keys used by entity platforms must be cataloged."""
    english_entities = _section(_load_json(TRANSLATIONS / "en.json").get("entity", {}))

    for platform, expected_keys in ENTITY_TRANSLATION_KEYS.items():
        actual_keys = set(_section(english_entities.get(platform, {})))
        missing = expected_keys - actual_keys
        assert not missing, f"entity.{platform} is missing translation keys: {missing}"


@pytest.mark.parametrize("lang", ALL_LANGUAGES)
def test_climate_attribute_values_are_translated(lang: str):
    """Each published word of the closed attribute lists has a label.

    The thermostat's translation key reaches the catalog entry, and the
    entry names exactly the values the code can publish.
    """
    attributes = _section(
        _load_json(TRANSLATIONS / f"{lang}.json"),
        "entity",
        "climate",
        str(object.__new__(BetterThermostat).translation_key),
        "state_attributes",
    )
    assert set(attributes) == {
        ATTR_STATE_HEATING_BLOCKED_BY,
        ATTR_STATE_ACTIVE_OVERRIDES,
        ATTR_STATE_AIRING,
    }
    assert set(_section(attributes, ATTR_STATE_HEATING_BLOCKED_BY, "state")) == {
        block.value for block in HeatingBlock
    }
    assert set(_section(attributes, ATTR_STATE_ACTIVE_OVERRIDES, "state")) == {
        override.value for override in Override
    }
    assert set(_section(attributes, ATTR_STATE_AIRING, "state")) == {
        phase.value for phase in AiringPhase
    }


def _is_attr_name_target(target: ast.expr) -> bool:
    """Return whether an assignment target writes Home Assistant's name field."""
    return (isinstance(target, ast.Name) and target.id == "_attr_name") or (
        isinstance(target, ast.Attribute) and target.attr == "_attr_name"
    )


@pytest.mark.parametrize(
    "platform", ["sensor.py", "binary_sensor.py", "number.py", "switch.py"]
)
def test_entity_platforms_do_not_hardcode_natural_language_names(platform: str):
    """Entity names must use translation keys instead of English Python text."""
    source_path = COMPONENT / platform
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    hardcoded: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        line = 0
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
            line = node.lineno
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
            line = node.lineno

        if value is None or not any(_is_attr_name_target(target) for target in targets):
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            hardcoded.append((line, value.value))
        elif isinstance(value, ast.JoinedStr):
            hardcoded.append((line, ast.unparse(value)))

    assert not hardcoded, (
        f"{platform} hardcodes user-facing entity names instead of "
        f"translation_key: {hardcoded}"
    )


def test_services_yaml_covered():
    """Every service and service field in services.yaml has an English string."""
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    english = _load_json(TRANSLATIONS / "en.json")
    translated_services = _section(english.get("services", {}))

    assert set(services) == set(translated_services)
    for name, spec in services.items():
        expected_fields = set(spec.get("fields", {}))
        translated_fields = set(
            _section(_section(translated_services, name).get("fields", {}))
        )
        assert expected_fields == translated_fields, (
            f"service {name}: fields in services.yaml and en.json differ"
        )


@pytest.mark.parametrize("kind", ["trigger", "condition"])
def test_triggers_and_conditions_are_covered(kind: str):
    """Every trigger and condition, and every field of one, has its strings.

    The names in the YAML description, the catalog and the icons are those the
    platform module offers.
    """
    platform = importlib.import_module(f"custom_components.better_thermostat.{kind}")
    offered = set(getattr(platform, f"{kind.upper()}S"))
    described = {
        name: spec
        for name, spec in yaml.safe_load(
            (COMPONENT / f"{kind}s.yaml").read_text(encoding="utf-8")
        ).items()
        if not name.startswith(".")
    }
    catalog = _section(_load_json(TRANSLATIONS / "en.json"), f"{kind}s")
    icons = _section(_load_json(COMPONENT / "icons.json"), f"{kind}s")

    assert set(described) == set(catalog) == set(icons) == offered
    for name, spec in described.items():
        assert set(_section(catalog, name, "fields")) == set(spec["fields"]), name
        assert _is_mdi_icon(_section(icons, name)[kind]), name


@pytest.mark.parametrize(
    ("lang", "phrase"),
    [
        ("ar", "صمام TRV"),
        ("ar", "نقطة الضبط"),
        ("bg", "температура"),
        ("el", "τη θερμοκρασία στόχου"),
        ("es", "un TRV que"),
        ("sk", "TRV, ktorý"),
        ("sk", "cieľovú teplotu"),
        ("sr", "циљну температуру"),
        ("sr-Latn", "ciljnu temperaturu"),
        ("tr", "hedef sıcaklığı"),
        ("zh-Hans", "设定点"),
        ("zh-Hant", "設定點"),
    ],
)
def test_the_device_error_texts_speak_like_their_catalog(lang: str, phrase: str):
    """The device-error texts name the TRV and its setpoint as the catalog does.

    The same fault shows in the TRV status sensor and in a repair issue, so
    the automation editor must not give it a word of its own.
    """
    catalog = _load_json(TRANSLATIONS / f"{lang}.json")
    texts = [
        _section(catalog, "triggers", "device_error_detected")["description"],
        _section(catalog, "conditions", "has_device_error")["description"],
    ]
    elsewhere = json.dumps(
        {
            section: strings
            for section, strings in catalog.items()
            if section not in ("triggers", "conditions")
        },
        ensure_ascii=False,
    )

    assert phrase in elsewhere
    for text in texts:
        assert phrase in str(text)


# Sensors whose icon comes from their device class.
DEVICE_CLASS_ICON_KEYS = {
    "external_temp_ema",
    "external_temp_ema_1h",
    "trv_battery",
    "trv_battery_no_trv",
}


def test_icons_json_names_an_icon_for_every_sensor_and_switch():
    """Each sensor and switch key has an icon, and the catalog has no stray key."""
    icons = _section(_load_json(COMPONENT / "icons.json"), "entity")

    assert set(icons) == {"sensor", "binary_sensor", "switch"}
    for platform in icons:
        keys = _section(icons, platform)
        assert set(keys) == ENTITY_TRANSLATION_KEYS[platform] - DEVICE_CLASS_ICON_KEYS
        for key in keys:
            spec = _section(keys, key)
            named = [spec["default"], *_section(spec.get("state", {})).values()]
            assert all(_is_mdi_icon(icon) for icon in named), (platform, key)


def test_icons_json_names_an_icon_for_every_service():
    """The action picker shows an icon for each service in services.yaml."""
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    icons = _section(_load_json(COMPONENT / "icons.json"), "services")

    assert set(icons) == set(services)
    assert all(_is_mdi_icon(_section(icons, name)["service"]) for name in icons)


def test_select_selectors_declare_translation_keys():
    """Config-flow dropdowns must be translatable instead of carrying labels."""
    source_path = COMPONENT / "config_flow.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    offenders: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute) and func.attr == "SelectSelectorConfig"
        ):
            continue
        keywords = {keyword.arg for keyword in node.keywords}
        if "translation_key" not in keywords:
            offenders.append((node.lineno, "missing translation_key"))
        for keyword in node.keywords:
            if keyword.arg != "options":
                continue
            for option in ast.walk(keyword.value):
                if (
                    isinstance(option, ast.Call)
                    and isinstance(option.func, ast.Attribute)
                    and option.func.attr == "SelectOptionDict"
                    and any(inner.arg == "label" for inner in option.keywords)
                ):
                    offenders.append((option.lineno, "hardcoded option label"))

    assert not offenders, f"config_flow.py selectors are not localizable: {offenders}"


def test_selector_catalog_covers_every_option():
    """Every value a dropdown can emit must have an English label."""
    from custom_components.better_thermostat.config_flow import (
        _TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE,
        _TARGET_TEMP_STEP_SELECTOR_TO_VALUE,
    )
    from custom_components.better_thermostat.utils.const import (
        CalibrationMode,
        CalibrationOutput,
        MpcV2PlantPreset,
    )
    from custom_components.better_thermostat.utils.quick_setup_rules import (
        RoomSize,
        RoomType,
    )

    catalog = _section(_load_json(TRANSLATIONS / "en.json"), "selector")
    expected = {
        "heating_block_reason": set(SELECTABLE_HEATING_BLOCKS),
        "calibration_mode": {member.value for member in CalibrationMode},
        "calibration_output": {member.value for member in CalibrationOutput},
        "mpc_v2_plant_preset": {member.value for member in MpcV2PlantPreset},
        "target_temp_min": set(_TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE),
        "target_temp_max": set(_TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE),
        "target_temp_step": set(_TARGET_TEMP_STEP_SELECTOR_TO_VALUE),
        "room_type": {member.value for member in RoomType},
        "room_size": {member.value for member in RoomSize},
    }
    for key, options in expected.items():
        assert set(_section(catalog, key, "options")) == options, (
            f"selector.{key} options and the catalog have drifted apart"
        )


def _labelled_fields(step_catalog: dict[str, Any]) -> set[str]:
    """Return the fields a step's catalog labels, a section's fields as ``section.field``."""
    labelled = set(step_catalog.get("data", {}))
    for key, section_catalog in step_catalog.get("sections", {}).items():
        if "name" in section_catalog:
            labelled.add(key)
        labelled |= {f"{key}.{field}" for field in section_catalog.get("data", {})}
    return labelled


def _published_form_fields() -> dict[tuple[str, str], set[str]]:
    """Return the field keys each flow step shows, keyed by catalog section."""
    from custom_components.better_thermostat.adapters.base import DeviceChannels
    from custom_components.better_thermostat.config_flow import (
        _build_advanced_fields,
        _build_user_fields,
        _quick_confirm_schema,
        _quick_schema,
    )
    from custom_components.better_thermostat.utils.const import CalibrationOutput

    def keys(fields) -> set[str]:
        published: set[str] = set()
        for marker, value in fields.items():
            published.add(str(marker.schema))
            if isinstance(value, section):
                published |= {
                    f"{marker.schema}.{inner.schema}" for inner in value.schema.schema
                }
        return published

    advanced = keys(
        _build_advanced_fields(
            sources=({},),
            default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
            homematic=True,
            has_auto=True,
            channels=DeviceChannels(offset_write=True, valve_write=True),
            system_unit=UnitOfTemperature.CELSIUS,
        )
    )
    return {
        ("config", "user"): keys(
            _build_user_fields(
                mode="create", current={}, system_unit=UnitOfTemperature.CELSIUS
            )
        ),
        ("config", "advanced"): advanced,
        ("config", "quick"): keys(_quick_schema([]).schema),
        ("config", "quick_confirm"): keys(_quick_confirm_schema().schema),
        ("config", "quick_confirm_no_off_mode"): keys(_quick_confirm_schema().schema),
        ("options", "user"): keys(
            _build_user_fields(
                mode="update", current={}, system_unit=UnitOfTemperature.CELSIUS
            )
        ),
        ("options", "advanced"): advanced,
    }


@pytest.mark.parametrize("lang", ALL_LANGUAGES)
def test_every_menu_option_has_a_label(lang: str):
    """Each setup mode the config flow's menu offers is labelled in every language."""
    from custom_components.better_thermostat.config_flow import SetupMode

    menu = _section(_load_json(TRANSLATIONS / f"{lang}.json"), "config", "step", "menu")
    assert set(_section(menu, "menu_options")) == {mode.value for mode in SetupMode}


@pytest.mark.parametrize("lang", ALL_LANGUAGES)
def test_every_form_field_has_a_label(lang: str):
    """Each field a settings form shows is labelled in every language."""
    catalog = _load_json(TRANSLATIONS / f"{lang}.json")
    unlabelled = {
        f"{flow}.step.{step}": sorted(
            published - _labelled_fields(_section(catalog, flow, "step", step))
        )
        for (flow, step), published in _published_form_fields().items()
    }
    assert {step: keys for step, keys in unlabelled.items() if keys} == {}


_USER_FACING_ERRORS = {"HomeAssistantError", "ServiceValidationError"}


def _constructed_user_errors() -> list[tuple[str, int, ast.Call]]:
    """Return every construction of a user-facing Home Assistant error.

    A construction rather than a ``raise``: a helper may build the error and
    leave the raise to its caller.
    """
    found: list[tuple[str, int, ast.Call]] = []
    for path in sorted(COMPONENT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            )
            if name in _USER_FACING_ERRORS:
                found.append((str(path.relative_to(COMPONENT)), node.lineno, node))
    return found


def test_user_errors_name_a_catalog_message():
    """An error the user can see carries a translation key the catalog defines.

    Home Assistant shows the message of a raised error to the user; without
    a translation key it shows the English text the code was written with,
    whatever the user's language. The placeholders the call passes must be
    the ones the English message uses.
    """
    messages = _section(_load_json(TRANSLATIONS / "en.json").get("exceptions", {}))
    raised = _constructed_user_errors()
    assert raised, "the scan found no error construction at all"

    problems: list[str] = []
    for path, line, call in raised:
        kwargs = {kw.arg: kw.value for kw in call.keywords}
        where = f"{path}:{line}"
        if call.args:
            problems.append(f"{where}: passes a message instead of a translation key")
            continue
        domain = kwargs.get("translation_domain")
        if not (isinstance(domain, ast.Name) and domain.id == "DOMAIN"):
            problems.append(f"{where}: translation_domain is not DOMAIN")
        key = kwargs.get("translation_key")
        if not (
            isinstance(key, ast.Constant)
            and isinstance(key.value, str)
            and key.value in messages
        ):
            problems.append(f"{where}: translation_key is missing from en.json")
            continue
        passed = kwargs.get("translation_placeholders")
        names = (
            sorted(f"{{{k.value}}}" for k in passed.keys if isinstance(k, ast.Constant))
            if isinstance(passed, ast.Dict)
            else list[str]()
        )
        if names != _placeholders(_section(messages, key.value)["message"]):
            problems.append(f"{where}: placeholders {names} differ from en.json")
    assert not problems, "\n".join(problems)


# Step texts whose English wording is also the correct translation.
IDENTICAL_STEP_TEXTS = {
    ("de", "config.step.user.data.name"),
    ("de", "options.step.user.data.name"),
}


@pytest.mark.parametrize("lang", LANGUAGES)
def test_flow_step_texts_are_localized(lang: str):
    """The config and options dialogs show no English copy in another language."""
    english = _load(TRANSLATIONS / "en.json")
    translated = _load(TRANSLATIONS / f"{lang}.json")
    untranslated = sorted(
        key
        for key, value in english.items()
        if key.split(".")[0] in ("config", "options")
        and ".step." in key
        and translated.get(key) == value
        and (lang, key) not in IDENTICAL_STEP_TEXTS
    )
    assert not untranslated, f"{lang}.json shows English step texts: {untranslated}"


# Help texts that explain a dropdown with one ***label*** line per option:
# (flow, step, field) and the selector whose labels the help text names.
OPTION_HELP_TEXTS = {
    ("config", "advanced", "calibration"): "calibration_output",
    ("config", "advanced", "calibration_mode"): "calibration_mode",
    ("options", "advanced", "calibration"): "calibration_output",
    ("options", "advanced", "calibration_mode"): "calibration_mode",
    ("config", "quick", "room_type"): "room_type",
    ("config", "quick", "room_size"): "room_size",
}


@pytest.mark.parametrize("lang", ALL_LANGUAGES)
@pytest.mark.parametrize("help_text_at", sorted(OPTION_HELP_TEXTS))
def test_option_help_text_explains_every_option(
    lang: str, help_text_at: tuple[str, str, str]
):
    """Each dropdown option is explained under the label the dropdown shows."""
    flow, step, field = help_text_at
    catalog = _load_json(TRANSLATIONS / f"{lang}.json")
    help_text = _section(catalog, flow, "step", step, "data_description")[field]
    labels = _section(catalog, "selector", OPTION_HELP_TEXTS[help_text_at], "options")
    assert isinstance(help_text, str)

    assert sorted(re.findall(r"\*\*\*(.+?)\*\*\*", help_text)) == sorted(
        str(label) for label in labels.values()
    )


def test_reset_pid_learnings_gain_selectors_stay_within_the_pid_limits():
    """The action UI offers only gains the store keeps as set.

    A gain outside the limits is read as a poisoned state and goes back to
    its default.
    """
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    fields = services["reset_pid_learnings"]["fields"]

    for gain, (low, high) in PID_GAIN_LIMITS.items():
        number = fields[f"defaults_{gain}"]["selector"]["number"]
        assert low <= number["min"] <= number["max"] <= high, gain


@pytest.mark.parametrize("lang", ALL_LANGUAGES)
def test_every_quick_sensor_field_has_a_help_text(lang: str):
    """Each field of the quick step's sensor section carries a help text."""
    from custom_components.better_thermostat.config_flow import (
        QUICK_SENSORS_SECTION,
        _quick_schema,
    )

    schema = _quick_schema([]).schema
    (sensors,) = [
        value
        for marker, value in schema.items()
        if marker.schema == QUICK_SENSORS_SECTION
    ]
    fields = {str(marker.schema) for marker in sensors.schema.schema}
    quick = _section(
        _load_json(TRANSLATIONS / f"{lang}.json"), "config", "step", "quick"
    )
    catalog = _section(quick, "sections", QUICK_SENSORS_SECTION)
    assert set(_section(catalog, "data_description")) == fields
    assert isinstance(catalog["description"], str)
