"""Validation tests for the bundled automation blueprints.

An optional input that defaults to an empty string and is then used where Home
Assistant requires a valid value at *save* time — a service name
(``<domain>.<name>``) or an ``entity_id`` — makes the whole blueprint unsavable
via the UI. Runtime ``if`` / condition guards do not prevent that validation
error.

For each blueprint every input is substituted with its declared default — the
scenario of a user saving the form untouched — and these checks assert that:

* every ``service`` / ``action`` value is a valid service or a template, and
* every ``entity_id`` (in triggers and service targets) is a valid entity id.

The two fields are validated directly via ``cv.service`` / ``cv.entity_ids``
rather than the full ``cv.SCRIPT_SCHEMA``: full schema validation pulls in Home
Assistant's event-loop / frame guards that are unavailable outside a running
instance.
"""

from ast import literal_eval
import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

from homeassistant.components.automation import config as automation_config
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import ServiceCall
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.validation_errors import ValidationErrors
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import loader as yaml_loader
import jinja2
import probatio as vol
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
import yaml

from custom_components.better_thermostat.device_trigger import TRIGGER_SCHEMA
from custom_components.better_thermostat.utils.const import DOMAIN

BLUEPRINTS_DIR = Path(__file__).resolve().parents[2] / "blueprints"
BLUEPRINT_FILES = sorted(BLUEPRINTS_DIR.glob("*.yaml"))


class _Input:
    """Marker object standing in for a ``!input <name>`` reference."""

    def __init__(self, name: str):
        self.name = name


class _BlueprintLoader(yaml.SafeLoader):
    """SafeLoader that understands the blueprint ``!input`` tag."""


_BlueprintLoader.add_constructor(
    "!input", lambda loader, node: _Input(loader.construct_scalar(node))
)


def _load(path: Path) -> dict[str, object]:
    """Parse a blueprint YAML file, keeping ``!input`` tags as ``_Input``."""
    document = yaml.load(path.read_text(encoding="utf-8"), Loader=_BlueprintLoader)
    assert isinstance(document, dict)
    return document


def _placeholder_for(spec) -> object:
    """Return a valid stand-in value for a required input (one without a default)."""
    selector: Mapping[str, object] = (
        (spec.get("selector") or {}) if isinstance(spec, dict) else {}
    )
    if "target" in selector:
        return {"entity_id": "climate.bt_test"}
    if "device" in selector:
        return "bt_test_device_id"
    if "entity" in selector:
        return "sensor.bt_test"
    if "number" in selector:
        return 1
    if "boolean" in selector:
        return False
    if "time" in selector:
        return "00:00:00"
    return "bt_test"


def _resolve_inputs(blueprint: Mapping[str, object]) -> dict[str, object]:
    """Map every input to its declared default (or a placeholder if required)."""
    metadata = blueprint["blueprint"]
    assert isinstance(metadata, dict)
    declared = metadata["input"]
    assert isinstance(declared, dict)
    resolved: dict[str, object] = {}
    for name, spec in declared.items():
        if isinstance(spec, dict) and "default" in spec:
            resolved[name] = spec["default"]
        else:
            resolved[name] = _placeholder_for(spec)
    return resolved


def _substitute(value: object, inputs: Mapping[str, object]) -> object:
    """Recursively replace every ``_Input`` with its resolved value."""
    if isinstance(value, _Input):
        return inputs[value.name]
    if isinstance(value, dict):
        return {k: _substitute(v, inputs) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, inputs) for v in value]
    return value


def _is_template(value) -> bool:
    """Return True if *value* is a string carrying a Jinja template marker."""
    return isinstance(value, str) and ("{{" in value or "{%" in value)


def _service_problem(value):
    """Return a reason string if *value* is not a savable service, else None."""
    if _is_template(value):
        return None
    if not isinstance(value, str) or value == "":
        return f"empty/invalid service: {value!r}"
    try:
        cv.service(value)
    except vol.Invalid:
        return f"service does not match <domain>.<name>: {value!r}"
    return None


def _entity_problem(value):
    """Return a reason string if *value* is not a valid entity id, else None."""
    if _is_template(value):
        return None
    try:
        cv.entity_ids(value)
    except vol.Invalid:
        return f"invalid entity_id: {value!r}"
    return None


def _collect_problems(config) -> list[str]:
    """Walk the substituted config, flagging bad services and entity ids."""
    problems: list[str] = []

    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                here = f"{path}.{key}"
                if key in ("service", "action") and isinstance(value, str):
                    reason = _service_problem(value)
                    if reason:
                        problems.append(f"{here}: {reason}")
                if key == "entity_id":
                    reason = _entity_problem(value)
                    if reason:
                        problems.append(f"{here}: {reason}")
                walk(value, here)
        elif isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{path}[{i}]")

    walk(config, "")
    return problems


def test_blueprints_present():
    """Sanity check: there are blueprints to validate."""
    assert BLUEPRINT_FILES, f"no blueprints found in {BLUEPRINTS_DIR}"


@pytest.mark.parametrize("path", BLUEPRINT_FILES, ids=lambda p: p.name)
def test_blueprint_saves_with_default_inputs(path):
    """Every blueprint must validate with all inputs left at their defaults."""
    blueprint = _load(path)
    inputs = _resolve_inputs(blueprint)

    relevant = {
        key: _substitute(blueprint[key], inputs)
        for key in ("trigger", "triggers", "action", "actions")
        if key in blueprint
    }

    problems = _collect_problems(relevant)
    assert not problems, f"{path.name} would fail to save:\n" + "\n".join(problems)


# ── Input shapes beyond the declared defaults ────────────────────────────────
#
# Substituting only the declared defaults exercises the one case that was
# already green while #2039 was open. These are the shapes a saved automation
# actually holds once the presence and pause inputs became list selectors,
# including the plain string a config saved before that change still carries.

WEEKLY_SCHEDULE = BLUEPRINTS_DIR / "weekly_heating_schedule.yaml"

_INPUT_SHAPES = [
    pytest.param({}, id="form-untouched"),
    # The shape from #2039: the notification target is optional, but clearing
    # it left `service: !input notify_target` holding '' -- which is not a
    # valid service name, so the whole automation refused to save. Runtime
    # guards cannot help; validation happens before any of them run.
    pytest.param({"notify_target": ""}, id="notification-target-cleared"),
    pytest.param(
        {"notify_target": "", "presence_entity": [], "pause_switch": []},
        id="notification-target-cleared-and-presence-empty",
    ),
    pytest.param(
        {"presence_entity": [], "pause_switch": []}, id="cleared-to-empty-list"
    ),
    pytest.param(
        {"presence_entity": ["person.a"], "pause_switch": ["input_boolean.p"]},
        id="single-item-list",
    ),
    pytest.param(
        {
            "presence_entity": ["person.a", "person.b"],
            "pause_switch": ["input_boolean.p", "input_boolean.q"],
        },
        id="multi-item-list",
    ),
    pytest.param(
        {"presence_entity": "person.a", "pause_switch": "input_boolean.p"},
        id="legacy-plain-entity-id",
    ),
]


_REQUIRED = {"thermostat_target": {"entity_id": "climate.bt_test"}}


async def _validate_weekly_schedule(hass, overrides):
    """Validate the blueprint the way Home Assistant does when saving.

    `_collect_problems` above checks the two fields that are known to break a
    save; this goes through the real path instead -- `async_substitute()` then
    the automation config validator -- so the whole trigger/condition/action
    schema is applied, not just those fields.
    """
    data = await hass.async_add_executor_job(
        yaml_loader.load_yaml, str(WEEKLY_SCHEDULE)
    )
    blueprint = Blueprint(
        data,
        path=WEEKLY_SCHEDULE.name,
        expected_domain="automation",
        schema=BLUEPRINT_SCHEMA,
    )
    inputs = BlueprintInputs(
        blueprint,
        {
            "use_blueprint": {
                "path": WEEKLY_SCHEDULE.name,
                "input": {**_REQUIRED, **overrides},
            }
        },
    )
    inputs.validate()
    return await automation_config.async_validate_config_item(
        hass, "automation", inputs.async_substitute()
    )


@pytest.mark.parametrize("overrides", _INPUT_SHAPES)
async def test_weekly_schedule_validates_for_every_input_shape(hass, overrides):
    """Every shape a stored config can hold has to survive a save."""
    config = await _validate_weekly_schedule(hass, overrides)

    assert config is not None
    assert config.validation_status == "ok", config.validation_error


async def test_weekly_schedule_rejects_an_empty_string_input(hass):
    """A known limitation, pinned so it is not mistaken for a fixed case.

    An empty string is the shape reported in #2039. It cannot be repaired
    inside the blueprint: a trigger `entity_id` accepts no templates, so there
    is nowhere to normalise the value before Home Assistant validates it. It
    is also not reachable through the UI, since saving is what fails.
    """
    with pytest.raises(ValidationErrors, match="neither a valid entity ID"):
        await _validate_weekly_schedule(
            hass, {"presence_entity": "", "pause_switch": ""}
        )


# ── Runtime behaviour of the presence / pause variables ──────────────────────


def _render(
    template_text: str, context: Mapping[str, object], states: Mapping[str, str]
) -> object:
    """Render a blueprint variable the way Home Assistant would.

    Home Assistant strips a rendered `variables:` entry and then runs
    `literal_eval` over the result (`homeassistant.helpers.template.
    _parse_result`), keeping the raw string when that fails. A branch
    rendering the bare word `false` therefore yields the *string* `"false"`,
    which is truthy -- so the value a template produces has to be a Python
    literal, not just look like one.
    """
    template = jinja2.Environment().from_string(
        template_text,
        globals={
            "states": lambda entity: states.get(entity, "unknown"),
            "is_state": lambda entity, value: states.get(entity) == value,
        },
    )
    rendered = template.render(**context).strip()
    try:
        return literal_eval(rendered)
    except ValueError, TypeError, SyntaxError, MemoryError:
        return rendered


@pytest.fixture(name="schedule_variables")
def schedule_variables_fixture():
    """The `variables:` block of the weekly schedule blueprint."""
    return _load(WEEKLY_SCHEDULE)["variables"]


@pytest.mark.parametrize(
    ("selection", "expected"),
    [
        pytest.param(["person.a", "person.b"], ["person.a", "person.b"], id="list"),
        pytest.param(["person.a"], ["person.a"], id="single-item-list"),
        pytest.param("person.a", ["person.a"], id="legacy-plain-entity-id"),
        pytest.param([], [], id="cleared-to-empty-list"),
        pytest.param("", [], id="empty-string"),
    ],
)
def test_presence_selection_normalises_to_a_list(
    schedule_variables, selection, expected
):
    """Every stored shape has to reduce to a list of entity ids."""
    assert (
        _render(
            schedule_variables["presence_entities"],
            {"presence_entity_selection": selection},
            {},
        )
        == expected
    )


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        pytest.param({"person.a": "not_home", "person.b": "home"}, True, id="one-home"),
        pytest.param({"person.a": "home", "person.b": "home"}, True, id="both-home"),
        pytest.param(
            {"person.a": "not_home", "person.b": "not_home"}, False, id="none-home"
        ),
    ],
)
def test_anyone_home_reads_every_selected_entity(schedule_variables, states, expected):
    """Reading only the first entity applied the vacation preset with someone home."""
    result = _render(
        schedule_variables["anyone_home"],
        {"enable_presence_mode": True, "presence_entities": ["person.a", "person.b"]},
        states,
    )

    assert result is expected


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        pytest.param(
            {"input_boolean.p": "off", "input_boolean.q": "on"}, True, id="one-on"
        ),
        pytest.param(
            {"input_boolean.p": "off", "input_boolean.q": "off"}, False, id="none-on"
        ),
    ],
)
def test_schedule_paused_reads_every_selected_entity(
    schedule_variables, states, expected
):
    """Same defect as presence: only the first switch was ever evaluated."""
    result = _render(
        schedule_variables["schedule_paused"],
        {
            "enable_pause_switch": True,
            "pause_switch_entities": ["input_boolean.p", "input_boolean.q"],
        },
        states,
    )

    assert result is expected


@pytest.mark.parametrize(
    ("name", "context", "expected"),
    [
        pytest.param(
            "anyone_home",
            {"enable_presence_mode": False, "presence_entities": []},
            True,
            id="presence-disabled",
        ),
        pytest.param(
            "anyone_home",
            {"enable_presence_mode": True, "presence_entities": []},
            True,
            id="presence-enabled-but-nothing-selected",
        ),
        pytest.param(
            "schedule_paused",
            {"enable_pause_switch": False, "pause_switch_entities": []},
            False,
            id="pause-disabled",
        ),
        pytest.param(
            "schedule_paused",
            {"enable_pause_switch": True, "pause_switch_entities": []},
            False,
            id="pause-enabled-but-nothing-selected",
        ),
    ],
)
def test_disabled_branches_render_real_booleans(
    schedule_variables, name, context, expected
):
    """A bare `false` renders as a truthy string, which gated every slot away.

    `schedule_paused` is the one that bit: with the pause feature off -- the
    default -- it produced the string `"false"`, so the slot condition
    `{{ not schedule_paused }}` evaluated to False and no preset was applied.
    """
    result = _render(schedule_variables[name], context, {})

    assert isinstance(result, bool), f"{name} rendered {result!r}, not a bool"
    assert result is expected


_SLOT_TIMES = {
    "slot1_time": "06:30:00",
    "slot2_time": "08:30:00",
    "slot3_time": "17:00:00",
    "slot4_time": "22:30:00",
}


@pytest.mark.parametrize(
    ("clock", "expected_slot"),
    [
        pytest.param("06:30:00", 1, id="start-of-slot1"),
        pytest.param("07:15:00", 1, id="inside-slot1"),
        pytest.param("09:00:00", 2, id="inside-slot2"),
        pytest.param("18:00:00", 3, id="inside-slot3"),
        pytest.param("23:00:00", 4, id="inside-slot4"),
        pytest.param("03:00:00", 4, id="before-slot1-belongs-to-the-night-slot"),
    ],
)
def test_current_schedule_preset_follows_the_active_slot(
    schedule_variables, clock, expected_slot
):
    """Startup recovery, pause resume and arrival apply the current slot's preset.

    `active_slot` renders a bare digit, so `literal_eval` hands it on as an
    integer. A comparison against the strings `'1'`/`'2'`/`'3'` matches
    nothing and sends all three paths to the slot 4 preset.
    """
    active_slot = _render(
        schedule_variables["active_slot"],
        {"now": lambda: datetime.strptime(clock, "%H:%M:%S"), **_SLOT_TIMES},
        {},
    )

    assert active_slot == expected_slot
    assert isinstance(active_slot, int)

    preset = _render(
        schedule_variables["current_schedule_preset"],
        {"active_slot": active_slot}
        | {f"preset_slot{i}": f"preset{i}" for i in range(1, 5)},
        {},
    )

    assert preset == f"preset{expected_slot}"


def _branch_for_trigger(node, trigger_id):
    """Find the `choose` branch guarded by a given trigger id, at any depth."""
    if isinstance(node, dict):
        conditions = node.get("conditions")
        if isinstance(conditions, list) and any(
            isinstance(c, dict)
            and c.get("condition") == "trigger"
            and trigger_id
            in ([c.get("id")] if isinstance(c.get("id"), str) else (c.get("id") or []))
            for c in conditions
        ):
            return node
        for value in node.values():
            if (found := _branch_for_trigger(value, trigger_id)) is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            if (found := _branch_for_trigger(item, trigger_id)) is not None:
                return found
    return None


def test_pause_off_does_not_resume_while_another_switch_holds_the_pause(
    schedule_variables,
):
    """The trigger fires when *any* selected switch goes off.

    With more than one pause switch, turning one off must not resume the
    schedule while another is still on. The branch therefore has to re-check
    `schedule_paused`, which reads the whole selection.
    """
    blueprint = _load(WEEKLY_SCHEDULE)
    branch = _branch_for_trigger(blueprint["action"], "pause_off")
    assert branch is not None, "no branch is guarded by the pause_off trigger"

    guards = [
        c.get("value_template")
        for c in branch["conditions"]
        if isinstance(c, dict) and c.get("condition") == "template"
    ]
    assert any(g and "not schedule_paused" in g for g in guards), (
        f"pause_off branch does not re-check schedule_paused: {guards}"
    )

    # And the guard has to actually block: one switch off, the other still on.
    still_paused = _render(
        schedule_variables["schedule_paused"],
        {
            "enable_pause_switch": True,
            "pause_switch_entities": ["input_boolean.p", "input_boolean.q"],
        },
        {"input_boolean.p": "off", "input_boolean.q": "on"},
    )

    assert still_paused is True


# ── The device triggers the bundled blueprints are built on ──────────────────
#
# The checks above validate service names and entity ids by hand. That says
# nothing about whether Better Thermostat's own trigger platform accepts the
# trigger a blueprint writes: the blueprint picks a device and a trigger type,
# and the platform's schema is the thing that decides whether the automation
# saves at all.


def _bt_device_triggers(blueprint: Mapping[str, object]) -> list[dict[str, object]]:
    """Return the Better Thermostat device triggers a blueprint declares."""
    triggers: object = blueprint.get("trigger") or blueprint.get("triggers") or []
    if isinstance(triggers, dict):
        triggers = [triggers]
    assert isinstance(triggers, list)
    return [
        trigger
        for trigger in triggers
        if isinstance(trigger, dict)
        and trigger.get("platform") == "device"
        and trigger.get("domain") == DOMAIN
    ]


BLUEPRINTS_WITH_DEVICE_TRIGGERS = [
    path for path in BLUEPRINT_FILES if _bt_device_triggers(_load(path))
]


def test_some_blueprint_uses_a_device_trigger():
    """Sanity check: the schema test below has blueprints to run against."""
    assert BLUEPRINTS_WITH_DEVICE_TRIGGERS


@pytest.mark.parametrize("path", BLUEPRINTS_WITH_DEVICE_TRIGGERS, ids=lambda p: p.name)
def test_bundled_device_triggers_pass_the_trigger_schema(path):
    """Every device trigger a blueprint declares validates against the platform.

    A blueprint that picks a device but no entity is the shape these are all
    written in, and it has to be a shape the trigger schema accepts — a
    rejected trigger takes the whole automation down at save time, with the
    blueprint itself looking perfectly fine.
    """
    blueprint = _load(path)
    inputs = _resolve_inputs(blueprint)

    for trigger in _bt_device_triggers(blueprint):
        resolved = _substitute(trigger, inputs)
        assert isinstance(resolved, dict)
        try:
            TRIGGER_SCHEMA(resolved)
        except vol.Invalid as err:
            raise AssertionError(
                f"{path.name}: trigger {resolved.get('type')} is rejected "
                f"by the platform schema: {err}"
            ) from err


# ── Blueprints running as automations ────────────────────────────────────────
#
# The checks above read the YAML. The ones below substitute the inputs the way
# Home Assistant does, set the result up as a real automation and drive it with
# state changes and a moving clock, so the script engine decides which service
# calls happen.

PRESENCE_AWAY = BLUEPRINTS_DIR / "presence_away_preset.yaml"
BATTERY_LOW = BLUEPRINTS_DIR / "battery_low_notify.yaml"
_AUTOMATION_ID = "automation.bt_blueprint_under_test"


async def _set_up_blueprint(hass, path, inputs, *, triggers=None):
    """Substitute *inputs* into the blueprint at *path* and start it.

    *triggers* replaces the blueprint's triggers, for blueprints whose trigger
    needs a Better Thermostat device that the test does not create.
    """
    data = await hass.async_add_executor_job(yaml_loader.load_yaml, str(path))
    blueprint = Blueprint(
        data, path=path.name, expected_domain="automation", schema=BLUEPRINT_SCHEMA
    )
    blueprint_inputs = BlueprintInputs(
        blueprint, {"use_blueprint": {"path": path.name, "input": inputs}}
    )
    blueprint_inputs.validate()
    config = dict(blueprint_inputs.async_substitute())
    config["id"] = "bt_blueprint_under_test"
    config["alias"] = "BT blueprint under test"
    if triggers is not None:
        config.pop("trigger", None)
        config["triggers"] = triggers
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()
    assert hass.states.get(_AUTOMATION_ID) is not None


async def _settle(hass):
    """Let a triggered run proceed as far as it can without the clock moving.

    `async_block_till_done` would wait for a run parked in a `delay` step
    forever, so the loop is only cycled until the pending callbacks are done.
    """
    for _ in range(20):
        await asyncio.sleep(0)


async def _advance(hass, freezer, delta):
    """Move the clock forward and let the timers that fall due run."""
    freezer.tick(delta)
    async_fire_time_changed(hass, dt_util.utcnow())
    await _settle(hass)


def _presets(calls) -> list[str]:
    """Return the preset modes the mocked climate service was called with."""
    return [call.data["preset_mode"] for call in calls]


@pytest.fixture(name="preset_calls")
async def preset_calls_fixture(hass):
    """Capture every `climate.set_preset_mode` call."""
    return async_mock_service(hass, "climate", "set_preset_mode")


async def _set_up_presence_away(
    hass, away_delay=10, *, persons=("person.a",), target=None, home_preset="none"
):
    for person in persons:
        hass.states.async_set(person, "home")
    await _set_up_blueprint(
        hass,
        PRESENCE_AWAY,
        {
            "thermostat_target": target or {"entity_id": "climate.bt_test"},
            "presence_entities": list(persons),
            "away_delay": away_delay,
            "home_preset": home_preset,
        },
    )


def _set_preset(hass, entity_id, preset):
    """Report *preset* as the current preset of the climate entity."""
    hass.states.async_set(entity_id, "heat", {"preset_mode": preset})


def _restored(calls) -> list[tuple[str, list[str]]]:
    """Return each preset call as (preset, targeted entity ids)."""
    return [(call.data["preset_mode"], call.data["entity_id"]) for call in calls]


async def test_presence_away_applies_away_after_the_delay(hass, freezer, preset_calls):
    """Nobody returns: Away is applied once the delay has passed, not before."""
    await _set_up_presence_away(hass)

    hass.states.async_set("person.a", "not_home")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=9))
    assert _presets(preset_calls) == []

    await _advance(hass, freezer, timedelta(minutes=2))
    assert _presets(preset_calls) == ["away"]


async def test_presence_away_without_delay_applies_away_at_once(hass, preset_calls):
    """A zero delay skips the wait but still applies Away."""
    await _set_up_presence_away(hass, away_delay=0)

    hass.states.async_set("person.a", "not_home")
    await _settle(hass)

    assert _presets(preset_calls) == ["away"]


async def test_presence_away_is_not_applied_when_someone_returns_during_the_delay(
    hass, freezer, preset_calls
):
    """A return inside the delay cancels the pending Away.

    The arrival has to be handled while the Away run is still waiting, and
    once the delay expires no Away may follow: the house is occupied. Away
    was never applied, so the arrival has no preset to restore either.
    """
    _set_preset(hass, "climate.bt_test", "none")
    await _set_up_presence_away(hass)

    hass.states.async_set("person.a", "not_home")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=5))

    hass.states.async_set("person.a", "home")
    await _settle(hass)
    assert _presets(preset_calls) == []

    await _advance(hass, freezer, timedelta(minutes=10))
    assert _presets(preset_calls) == []


@pytest.mark.parametrize("left_for", ["not_home", "work", "unavailable"])
async def test_presence_first_arrival_restores_the_home_preset(
    hass, preset_calls, left_for
):
    """The first person back ends Away with the configured home preset.

    Leaving for a zone or dropping out reads as not home, so the return from
    any of them is an arrival.
    """
    _set_preset(hass, "climate.bt_test", "away")
    await _set_up_presence_away(
        hass, persons=("person.a", "person.b"), home_preset="comfort"
    )
    hass.states.async_set("person.a", left_for)
    hass.states.async_set("person.b", "not_home")
    await _settle(hass)
    preset_calls.clear()

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    assert _restored(preset_calls) == [("comfort", ["climate.bt_test"])]


async def test_presence_arrival_while_someone_is_home_changes_nothing(
    hass, freezer, preset_calls
):
    """A second person coming home leaves the preset to whoever set it.

    One person stayed home while the other was out, and the night mode put
    the thermostats into Sleep meanwhile. The return of the other person is
    not the end of an empty house and must not end Sleep.
    """
    await _set_up_presence_away(hass, persons=("person.a", "person.b"))
    hass.states.async_set("person.b", "not_home")
    await _advance(hass, freezer, timedelta(minutes=30))
    _set_preset(hass, "climate.bt_test", "sleep")

    hass.states.async_set("person.b", "home")
    await _settle(hass)

    assert preset_calls == []


async def test_presence_arrival_while_someone_is_home_keeps_a_manual_away(
    hass, freezer, preset_calls
):
    """Only the arrival into an empty house restores the home preset.

    Away set by hand while somebody is home is not the blueprint's to undo
    when another person comes back.
    """
    await _set_up_presence_away(hass, persons=("person.a", "person.b"))
    hass.states.async_set("person.b", "not_home")
    await _advance(hass, freezer, timedelta(minutes=30))
    _set_preset(hass, "climate.bt_test", "away")

    hass.states.async_set("person.b", "home")
    await _settle(hass)

    assert preset_calls == []


@pytest.mark.parametrize("apart", [timedelta(0), timedelta(minutes=4)])
async def test_presence_arrivals_close_together_restore_the_home_preset(
    hass, freezer, preset_calls, apart
):
    """People who come back together end Away.

    Each arrival's run may see the other person already home, so each run
    on its own ends Away. An arrival counts as joining somebody at home only
    once that person has been home for more than five minutes.
    """
    await _set_up_presence_away(hass, away_delay=0, persons=("person.a", "person.b"))
    hass.states.async_set("person.a", "not_home")
    hass.states.async_set("person.b", "not_home")
    await _advance(hass, freezer, timedelta(hours=2))
    _set_preset(hass, "climate.bt_test", "away")
    preset_calls.clear()

    hass.states.async_set("person.a", "home")
    await _advance(hass, freezer, apart)
    # The second run alone has to end Away, as when it finds the first
    # person home before that person's run got to look.
    _set_preset(hass, "climate.bt_test", "away")
    preset_calls.clear()
    hass.states.async_set("person.b", "home")
    await _settle(hass)

    assert _restored(preset_calls) == [("none", ["climate.bt_test"])]


async def test_presence_departure_while_a_newcomer_is_home_changes_nothing(
    hass, freezer, preset_calls
):
    """Somebody leaving is no arrival, however briefly the others are home."""
    await _set_up_presence_away(hass, away_delay=0, persons=("person.a", "person.b"))
    hass.states.async_set("person.b", "not_home")
    await _advance(hass, freezer, timedelta(minutes=30))
    hass.states.async_set("person.b", "home")
    await _advance(hass, freezer, timedelta(minutes=2))
    _set_preset(hass, "climate.bt_test", "away")
    preset_calls.clear()

    hass.states.async_set("person.a", "not_home")
    await _settle(hass)

    assert preset_calls == []


async def test_presence_arrival_after_someone_settled_in_changes_nothing(
    hass, freezer, preset_calls
):
    """Somebody home for more than five minutes makes the next arrival a joiner."""
    await _set_up_presence_away(hass, away_delay=0, persons=("person.a", "person.b"))
    hass.states.async_set("person.a", "not_home")
    hass.states.async_set("person.b", "not_home")
    await _advance(hass, freezer, timedelta(hours=2))
    hass.states.async_set("person.a", "home")
    await _advance(hass, freezer, timedelta(minutes=6))
    _set_preset(hass, "climate.bt_test", "away")
    preset_calls.clear()

    hass.states.async_set("person.b", "home")
    await _settle(hass)

    assert preset_calls == []


async def test_presence_first_arrival_keeps_a_preset_set_while_away(
    hass, freezer, preset_calls
):
    """A preset that replaced Away while the house was empty stays.

    The night mode switching to Sleep after everybody left is not undone by
    the first arrival.
    """
    await _set_up_presence_away(hass, away_delay=0)
    hass.states.async_set("person.a", "not_home")
    await _settle(hass)
    assert _presets(preset_calls) == ["away"]
    _set_preset(hass, "climate.bt_test", "sleep")

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    assert _presets(preset_calls) == ["away"]


async def test_presence_first_arrival_restores_only_the_thermostats_in_away(
    hass, preset_calls
):
    """A device target is resolved to its thermostats, and only Away ends.

    The thermostat that left Away while the house was empty keeps its preset.
    An entity of the device outside the climate domain is not targeted,
    although it reports the same preset.
    """
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    device_ids = []
    for object_id in ("living_room", "bedroom"):
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, object_id)}
        )
        for domain in ("climate", "fan"):
            er.async_get(hass).async_get_or_create(
                domain,
                DOMAIN,
                f"{object_id}_{domain}",
                suggested_object_id=object_id,
                config_entry=entry,
                device_id=device.id,
            )
        device_ids.append(device.id)
    _set_preset(hass, "climate.living_room", "away")
    _set_preset(hass, "climate.bedroom", "sleep")
    hass.states.async_set("fan.living_room", "on", {"preset_mode": "away"})
    await _set_up_presence_away(hass, target={"device_id": device_ids})
    hass.states.async_set("person.a", "not_home")

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    assert _restored(preset_calls) == [("none", ["climate.living_room"])]


@pytest.mark.parametrize("kind", ["area_id", "floor_id", "label_id"])
async def test_presence_first_arrival_resolves_area_floor_and_label_targets(
    hass, preset_calls, kind
):
    """The thermostats in Away are found behind every kind of target.

    The living room thermostat is in the area through its device; the
    bedroom thermostat is assigned to the area and carries the label itself.
    """
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    floor = fr.async_get(hass).async_create("Ground floor")
    area = ar.async_get(hass).async_create("Living room", floor_id=floor.floor_id)
    label = lr.async_get(hass).async_create("Heating")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "living_room")}
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area.id)
    er.async_get(hass).async_get_or_create(
        "climate",
        DOMAIN,
        "living_room",
        suggested_object_id="living_room",
        config_entry=entry,
        device_id=device.id,
    )
    bedroom = er.async_get(hass).async_get_or_create(
        "climate", DOMAIN, "bedroom", suggested_object_id="bedroom", config_entry=entry
    )
    er.async_get(hass).async_update_entity(
        bedroom.entity_id, area_id=area.id, labels={label.label_id}
    )
    _set_preset(hass, "climate.living_room", "away")
    _set_preset(hass, "climate.bedroom", "away")
    target = {
        "area_id": [area.id],
        "floor_id": [floor.floor_id],
        "label_id": [label.label_id],
    }
    expected = {
        "area_id": ["climate.bedroom", "climate.living_room"],
        "floor_id": ["climate.bedroom", "climate.living_room"],
        "label_id": ["climate.bedroom"],
    }
    await _set_up_presence_away(hass, target={kind: target[kind]})
    hass.states.async_set("person.a", "not_home")

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    [(preset, entity_ids)] = _restored(preset_calls)
    assert preset == "none"
    assert sorted(entity_ids) == expected[kind]


def _bt_device_with_thermostats(hass, object_ids, *, hidden=()):
    """Register one device carrying a climate entity per object id."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "room")}
    )
    for object_id in object_ids:
        er.async_get(hass).async_get_or_create(
            "climate",
            DOMAIN,
            object_id,
            suggested_object_id=object_id,
            config_entry=entry,
            device_id=device.id,
            hidden_by=er.RegistryEntryHider.USER if object_id in hidden else None,
        )
        _set_preset(hass, f"climate.{object_id}", "away")
    return device.id


async def test_presence_first_arrival_leaves_out_the_excluded_thermostats(
    hass, preset_calls
):
    """A thermostat in the target's exclude block keeps Away.

    Home Assistant subtracts the exclude block from the target, so the
    departure never set Away on it through this blueprint.
    """
    device_id = _bt_device_with_thermostats(hass, ("living_room", "bedroom"))
    await _set_up_presence_away(
        hass,
        target={
            "device_id": [device_id],
            "exclude": {"entity_id": ["climate.bedroom"]},
        },
    )
    hass.states.async_set("person.a", "not_home")

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    assert _restored(preset_calls) == [("none", ["climate.living_room"])]


async def test_presence_first_arrival_leaves_out_hidden_entities_of_a_device(
    hass, preset_calls
):
    """A hidden thermostat comes along with a device only when named itself.

    Home Assistant leaves hidden entities out of a device, area or label
    target, but targets a hidden entity listed by its id.
    """
    device_id = _bt_device_with_thermostats(
        hass, ("living_room", "spare", "named"), hidden=("spare", "named")
    )
    await _set_up_presence_away(
        hass, target={"device_id": [device_id], "entity_id": ["climate.named"]}
    )
    hass.states.async_set("person.a", "not_home")

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    [(preset, entity_ids)] = _restored(preset_calls)
    assert preset == "none"
    assert sorted(entity_ids) == ["climate.living_room", "climate.named"]


async def test_presence_first_arrival_expands_the_all_target(hass, preset_calls):
    """``entity_id: all`` stands for every climate entity in Away."""
    _set_preset(hass, "climate.living_room", "away")
    _set_preset(hass, "climate.bedroom", "comfort")
    await _set_up_presence_away(hass, target={"entity_id": "all"})
    hass.states.async_set("person.a", "not_home")

    hass.states.async_set("person.a", "home")
    await _settle(hass)

    assert _restored(preset_calls) == [("none", ["climate.living_room"])]


def _resolver(path: Path, variable: str) -> str:
    """Return the template a blueprint resolves its thermostats with."""
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            variables = node.get("variables")
            if isinstance(variables, dict) and variable in variables:
                found.append(variables[variable])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(yaml.load(path.read_text(encoding="utf-8"), Loader=_BlueprintLoader))
    assert len(found) == 1, found
    return found[0]


def test_both_blueprints_resolve_their_target_alike():
    """The night mode and the presence blueprint share one target resolver.

    The two copies differ in the preset they look for and nothing else, so
    a fix to how a target is resolved reaches both.
    """
    night = _resolver(NIGHT_MODE, "sleep_thermostats")
    presence = _resolver(PRESENCE_AWAY, "away_thermostats")

    assert night.replace("'sleep'", "'away'") == presence


# ── Night mode ───────────────────────────────────────────────────────────────

NIGHT_MODE = BLUEPRINTS_DIR / "night_mode.yaml"


async def _set_up_night_mode(hass, schedule_state):
    hass.states.async_set("schedule.night", schedule_state)
    await _set_up_blueprint(
        hass,
        NIGHT_MODE,
        {
            "night_times_schedule": "schedule.night",
            "thermostat_target": {
                "entity_id": ["climate.living_room", "climate.bedroom"]
            },
        },
    )


async def test_night_mode_starts_sleep_on_every_thermostat(hass, preset_calls):
    """The start of the night window sets Sleep on the whole target."""
    await _set_up_night_mode(hass, "off")

    hass.states.async_set("schedule.night", "on")
    await _settle(hass)

    assert _restored(preset_calls) == [
        ("sleep", ["climate.living_room", "climate.bedroom"])
    ]


async def test_night_mode_end_restores_only_the_thermostats_in_sleep(
    hass, preset_calls
):
    """The end of the night window undoes Sleep and nothing else.

    A thermostat the presence blueprint switched to Away during the night
    stays in Away.
    """
    await _set_up_night_mode(hass, "on")
    _set_preset(hass, "climate.living_room", "sleep")
    _set_preset(hass, "climate.bedroom", "away")

    hass.states.async_set("schedule.night", "off")
    await _settle(hass)

    assert _restored(preset_calls) == [("none", ["climate.living_room"])]


async def test_night_mode_end_without_a_thermostat_in_sleep_changes_nothing(
    hass, preset_calls
):
    """With no thermostat left in Sleep the end of the night calls nothing."""
    await _set_up_night_mode(hass, "on")
    _set_preset(hass, "climate.living_room", "away")
    _set_preset(hass, "climate.bedroom", "comfort")

    hass.states.async_set("schedule.night", "off")
    await _settle(hass)

    assert preset_calls == []


async def test_presence_away_delay_is_not_restarted_by_attribute_updates(
    hass, freezer, preset_calls
):
    """A location update without a state change does not postpone Away."""
    await _set_up_presence_away(hass)

    hass.states.async_set("person.a", "not_home", {"latitude": 1.0})
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=5))
    hass.states.async_set("person.a", "not_home", {"latitude": 2.0})
    await _settle(hass)

    await _advance(hass, freezer, timedelta(minutes=6))
    assert _presets(preset_calls) == ["away"]


def _last_triggered(hass):
    return hass.states.get(_AUTOMATION_ID).attributes["last_triggered"]


async def test_battery_low_notification_is_throttled_to_once_a_day(hass, freezer):
    """A second low-battery report within 24 hours does not run the actions.

    The throttle is the condition block, so whether a report got through is
    read from `last_triggered`, which Home Assistant only moves once the
    conditions have passed.
    """
    async_mock_service(hass, "notify", "notify")
    await _set_up_blueprint(
        hass,
        BATTERY_LOW,
        {"thermostat_device": "bt_test_device_id"},
        triggers=[{"platform": "event", "event_type": "bt_test_battery_low"}],
    )

    hass.bus.async_fire("bt_test_battery_low")
    await hass.async_block_till_done()
    first_run = _last_triggered(hass)
    assert first_run is not None

    await _advance(hass, freezer, timedelta(hours=23))
    hass.bus.async_fire("bt_test_battery_low")
    await hass.async_block_till_done()
    assert _last_triggered(hass) == first_run

    await _advance(hass, freezer, timedelta(hours=2))
    hass.bus.async_fire("bt_test_battery_low")
    await hass.async_block_till_done()
    assert _last_triggered(hass) > first_run


def _sequence_calling_preset(node, preset):
    """Find the step list that calls `climate.set_preset_mode` with *preset*."""
    if isinstance(node, list):
        for step in node:
            if (
                isinstance(step, dict)
                and step.get("service", step.get("action")) == "climate.set_preset_mode"
                and (step.get("data") or {}).get("preset_mode") == preset
            ):
                return node
        for step in node:
            if (found := _sequence_calling_preset(step, preset)) is not None:
                return found
    elif isinstance(node, dict):
        for value in node.values():
            if (found := _sequence_calling_preset(value, preset)) is not None:
                return found
    return None


def test_presence_away_recheck_guards_the_away_call():
    """The post-delay re-check has to stop the Away call itself.

    A condition only ends the step list it sits in. Inside the `then` of the
    delay's `if`, a failing re-check ends that nested list and the Away call
    after the `if` still runs. The runtime tests cannot show this on their
    own: `mode: restart` already cancels the run on an arrival, so this pins
    the second line of defence.
    """
    sequence = _sequence_calling_preset(_load(PRESENCE_AWAY)["action"], "away")
    assert sequence is not None, "no step list applies the away preset"

    away_call = next(
        i
        for i, step in enumerate(sequence)
        if isinstance(step, dict)
        and (step.get("data") or {}).get("preset_mode") == "away"
    )
    rechecks = [
        i
        for i, step in enumerate(sequence[:away_call])
        if isinstance(step, dict)
        and step.get("condition") == "template"
        and "not anyone_home_recheck" in str(step.get("value_template"))
    ]
    assert rechecks, "the away call is not guarded by the re-check in its own list"


# ── Pause Learning blueprints ────────────────────────────────────────────────

HEAT_SOURCE = BLUEPRINTS_DIR / "pause_learning_heat_source.yaml"
FIREPLACE = BLUEPRINTS_DIR / "pause_learning_fireplace.yaml"
_PAUSE_SWITCHES = ["switch.living_room_pause_learning", "switch.bedroom_pause_learning"]


@pytest.fixture(name="switch_calls")
async def switch_calls_fixture(hass):
    """Capture every `switch.turn_on` and `switch.turn_off` call, in order."""
    calls: list[tuple[str, list[str]]] = []

    async def record(call: ServiceCall) -> None:
        calls.append((call.service, list(call.data["entity_id"])))

    for service in ("turn_on", "turn_off"):
        hass.services.async_register("switch", service, record)
    return calls


async def _set_up_heat_source(hass, initial_state="on", **inputs):
    hass.states.async_set("binary_sensor.boiler_heats_radiators", initial_state)
    await _set_up_blueprint(
        hass,
        HEAT_SOURCE,
        {
            "heat_source_entity": "binary_sensor.boiler_heats_radiators",
            "pause_learning_switches": _PAUSE_SWITCHES,
            **inputs,
        },
    )


async def test_heat_source_pauses_learning_while_no_heat_flows(hass, switch_calls):
    """Learning stops when the heat goes away and resumes when it is back."""
    await _set_up_heat_source(hass)

    hass.states.async_set("binary_sensor.boiler_heats_radiators", "off")
    await hass.async_block_till_done()
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES)]

    hass.states.async_set("binary_sensor.boiler_heats_radiators", "on")
    await hass.async_block_till_done()
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES), ("turn_off", _PAUSE_SWITCHES)]


async def test_heat_source_entity_reporting_the_outage_pauses_on_on(hass, switch_calls):
    """A hot water indicator is on while the radiators get nothing."""
    await _set_up_heat_source(hass, pause_state="on")

    hass.states.async_set("binary_sensor.boiler_heats_radiators", "off")
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.boiler_heats_radiators", "on")
    await hass.async_block_till_done()

    assert switch_calls == [("turn_off", _PAUSE_SWITCHES), ("turn_on", _PAUSE_SWITCHES)]


async def test_heat_source_going_unavailable_leaves_the_switches_alone(
    hass, switch_calls
):
    """A sensor that drops out says nothing about the heat source."""
    await _set_up_heat_source(hass)

    hass.states.async_set("binary_sensor.boiler_heats_radiators", "unavailable")
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.boiler_heats_radiators", "unknown")
    await hass.async_block_till_done()

    assert switch_calls == []


@pytest.mark.parametrize("event", [EVENT_HOMEASSISTANT_STARTED, "automation_reloaded"])
@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("off", [("turn_on", _PAUSE_SWITCHES)]),
        ("on", [("turn_off", _PAUSE_SWITCHES)]),
        ("unavailable", []),
        ("unknown", []),
    ],
)
async def test_heat_source_state_is_applied_on_start_and_reload(
    hass, switch_calls, event, state, expected
):
    """A heat source that is already off pauses learning without changing."""
    await _set_up_heat_source(hass, initial_state=state)

    hass.bus.async_fire(event)
    await hass.async_block_till_done()

    assert switch_calls == expected


async def _set_up_fireplace(hass, unit=None, temperature="20", **inputs):
    attributes: dict[str, str] = {} if unit is None else {"unit_of_measurement": unit}
    hass.states.async_set("sensor.fireplace_temperature", temperature, attributes)
    await _set_up_blueprint(
        hass,
        FIREPLACE,
        {
            "fireplace_sensor": "sensor.fireplace_temperature",
            "pause_learning_switches": _PAUSE_SWITCHES,
            **inputs,
        },
    )


async def test_fireplace_pauses_learning_until_it_has_cooled_down(
    hass, freezer, switch_calls, preset_calls
):
    """Learning resumes only after the cool-down, and no preset is touched."""
    await _set_up_fireplace(hass)

    hass.states.async_set("sensor.fireplace_temperature", "120")
    await _settle(hass)
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES)]

    hass.states.async_set("sensor.fireplace_temperature", "30")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=29))
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES)]

    await _advance(hass, freezer, timedelta(minutes=2))
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES), ("turn_off", _PAUSE_SWITCHES)]
    assert _presets(preset_calls) == []


async def test_fireplace_flaring_up_during_the_cool_down_keeps_the_pause(
    hass, freezer, switch_calls
):
    """Wood added before the cool-down ends restarts it."""
    await _set_up_fireplace(hass)

    hass.states.async_set("sensor.fireplace_temperature", "120")
    await _settle(hass)
    hass.states.async_set("sensor.fireplace_temperature", "30")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=20))
    hass.states.async_set("sensor.fireplace_temperature", "38")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=20))

    assert switch_calls == [("turn_on", _PAUSE_SWITCHES)]


async def test_fireplace_sets_the_chosen_preset_and_none_afterwards(
    hass, freezer, switch_calls, preset_calls
):
    """The preset follows the fire, and the pause comes with it."""
    await _set_up_fireplace(
        hass,
        fire_preset="eco",
        thermostat_target={"entity_id": "climate.living_room"},
        cool_down_minutes=0,
    )

    hass.states.async_set("sensor.fireplace_temperature", "120")
    await _settle(hass)
    assert _presets(preset_calls) == ["eco"]
    assert preset_calls[0].data["entity_id"] == ["climate.living_room"]

    hass.states.async_set("sensor.fireplace_temperature", "30")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(seconds=1))

    assert _presets(preset_calls) == ["eco", "none"]
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES), ("turn_off", _PAUSE_SWITCHES)]


@pytest.mark.parametrize(
    ("unit", "room", "burning", "cooling"),
    [("°F", "70", "150", "90"), ("K", "294", "340", "305")],
)
async def test_fireplace_thresholds_are_in_celsius_for_any_sensor_unit(
    hass, freezer, switch_calls, unit, room, burning, cooling
):
    """Room temperature is not a fire, and a cooling stove counts as out."""
    await _set_up_fireplace(hass, unit=unit)
    attributes = {"unit_of_measurement": unit}

    hass.states.async_set("sensor.fireplace_temperature", room, attributes)
    await _settle(hass)
    assert switch_calls == []

    hass.states.async_set("sensor.fireplace_temperature", burning, attributes)
    await _settle(hass)
    hass.states.async_set("sensor.fireplace_temperature", cooling, attributes)
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=31))

    assert switch_calls == [("turn_on", _PAUSE_SWITCHES), ("turn_off", _PAUSE_SWITCHES)]


async def test_fireplace_sensor_dropping_out_keeps_the_pause(
    hass, freezer, switch_calls
):
    """An unavailable sensor says nothing about the fire."""
    await _set_up_fireplace(hass, unit="°F")

    hass.states.async_set(
        "sensor.fireplace_temperature", "150", {"unit_of_measurement": "°F"}
    )
    await _settle(hass)
    hass.states.async_set("sensor.fireplace_temperature", "unavailable")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=31))

    assert switch_calls == [("turn_on", _PAUSE_SWITCHES)]


async def test_fireplace_preset_without_thermostats_goes_to_the_paused_devices(
    hass, freezer, switch_calls, preset_calls
):
    """Left empty, the preset target is the devices of the Pause Learning switches."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    device_ids = []
    for switch in _PAUSE_SWITCHES:
        object_id = switch.split(".")[1]
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, object_id)}
        )
        er.async_get(hass).async_get_or_create(
            "switch",
            DOMAIN,
            object_id,
            suggested_object_id=object_id,
            config_entry=entry,
            device_id=device.id,
        )
        device_ids.append(device.id)
    await _set_up_fireplace(hass, fire_preset="eco", cool_down_minutes=0)

    hass.states.async_set("sensor.fireplace_temperature", "120")
    await _settle(hass)
    hass.states.async_set("sensor.fireplace_temperature", "30")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(seconds=1))

    assert _presets(preset_calls) == ["eco", "none"]
    assert [call.data["device_id"] for call in preset_calls] == [device_ids] * 2
    assert switch_calls == [("turn_on", _PAUSE_SWITCHES), ("turn_off", _PAUSE_SWITCHES)]


def _set_pause_switches(hass, state):
    for switch in _PAUSE_SWITCHES:
        hass.states.async_set(switch, state)


@pytest.mark.parametrize("event", [EVENT_HOMEASSISTANT_STARTED, "automation_reloaded"])
@pytest.mark.parametrize(
    ("temperature", "switch_state", "expected"),
    [
        ("120", "off", [("turn_on", _PAUSE_SWITCHES)]),
        ("120", "on", [("turn_on", _PAUSE_SWITCHES)]),
        ("30", "on", [("turn_off", _PAUSE_SWITCHES)]),
        ("30", "off", []),
        ("37", "on", []),
        ("unavailable", "on", []),
        ("unknown", "off", []),
    ],
)
async def test_fireplace_reconciles_on_start_and_reload(
    hass, freezer, switch_calls, event, temperature, switch_state, expected
):
    """A burning fire pauses at once; a pause left from a cold one ends."""
    _set_pause_switches(hass, switch_state)
    await _set_up_fireplace(hass, temperature=temperature)

    hass.bus.async_fire(event)
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=31))

    assert switch_calls == expected


@pytest.mark.parametrize("switch_state", ["off", "on"])
async def test_fireplace_burning_at_start_sets_the_preset_whatever_the_switches(
    hass, switch_calls, preset_calls, switch_state
):
    """A pause already on at start still gets the fire's preset."""
    _set_pause_switches(hass, switch_state)
    await _set_up_fireplace(
        hass,
        temperature="120",
        fire_preset="eco",
        thermostat_target={"entity_id": "climate.living_room"},
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await _settle(hass)

    assert switch_calls == [("turn_on", _PAUSE_SWITCHES)]
    assert _presets(preset_calls) == ["eco"]


async def test_fireplace_pause_left_at_start_waits_for_the_cool_down(
    hass, freezer, switch_calls, preset_calls
):
    """The cool-down runs in full from the start before the pause ends."""
    _set_pause_switches(hass, "on")
    await _set_up_fireplace(
        hass,
        temperature="30",
        fire_preset="eco",
        thermostat_target={"entity_id": "climate.living_room"},
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=29))
    assert switch_calls == []

    await _advance(hass, freezer, timedelta(minutes=2))
    assert switch_calls == [("turn_off", _PAUSE_SWITCHES)]
    assert _presets(preset_calls) == ["none"]


async def test_fireplace_warming_up_during_the_start_cool_down_keeps_the_pause(
    hass, freezer, switch_calls
):
    """Wood added after a restart restarts the cool-down."""
    _set_pause_switches(hass, "on")
    await _set_up_fireplace(hass, temperature="30")

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=20))
    hass.states.async_set("sensor.fireplace_temperature", "38")
    await _settle(hass)
    hass.states.async_set("sensor.fireplace_temperature", "30")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=20))
    assert switch_calls == []

    await _advance(hass, freezer, timedelta(minutes=11))
    assert switch_calls == [("turn_off", _PAUSE_SWITCHES)]


async def test_fireplace_cooling_through_the_band_at_start_gets_the_full_cool_down(
    hass, freezer, switch_calls
):
    """A fire between the thresholds at start ends through its own cool-down."""
    _set_pause_switches(hass, "on")
    await _set_up_fireplace(hass, temperature="37")

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=5))
    hass.states.async_set("sensor.fireplace_temperature", "30")
    await _settle(hass)
    await _advance(hass, freezer, timedelta(minutes=26))
    assert switch_calls == []

    await _advance(hass, freezer, timedelta(minutes=5))
    assert switch_calls == [("turn_off", _PAUSE_SWITCHES)]
