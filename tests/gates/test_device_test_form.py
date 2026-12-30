"""The device test form asks for what the script and the device list need.

``.github/ISSUE_TEMPLATE/device_test.yml`` is how a tester hands in a device test.
The maintainer types its answers into ``scripts/judge_device_test.py`` and into
``website/src/data/devices.yaml``. So a field has the name of the argument it
feeds, the choices are the names of the device list, and what one of the two
needs cannot be left empty. The form also publishes the download, so it says
what the file reveals above the upload field.
"""

import argparse
from collections.abc import Mapping
import copy
import json
from pathlib import Path
import re
from typing import NotRequired, TypedDict

import pytest
import yaml

from scripts.judge_device_test import parser
from tests.device_test_download import judge, sound_download

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / ".github" / "ISSUE_TEMPLATE"
FORM = TEMPLATES / "device_test.yml"
VOCABULARY = ROOT / "website" / "src" / "data" / "device-vocabulary.json"

# Read from the download by the script, and asked so that a person can compare.
ASKED_BESIDE_THE_ARGUMENTS = ("model", "integration", "calibration_type")
# Typed by the maintainer, who knows the number of the issue.
NOT_ASKED = ("help", "issue")
CHOICES = {"integration": "integrations", "calibration_type": "calibration_types"}


class Option(TypedDict):
    """One box of a ``checkboxes`` element."""

    label: str
    required: NotRequired[bool]


class Attributes(TypedDict, total=False):
    """What an element shows."""

    label: str
    description: str
    placeholder: str
    value: str
    options: list[str] | list[Option]


class Validations(TypedDict, total=False):
    """What GitHub demands before the form can be sent."""

    required: bool
    accept: str


class Element(TypedDict):
    """One element of an issue form."""

    type: str
    attributes: Attributes
    id: NotRequired[str]
    validations: NotRequired[Validations]


class Form(TypedDict):
    """An issue form."""

    name: str
    description: str
    body: list[Element]


def _form() -> Form:
    form: Form = yaml.safe_load(FORM.read_text(encoding="utf-8"))
    return form


def _vocabulary() -> dict[str, dict[str, str]]:
    vocabulary: dict[str, dict[str, str]] = json.loads(
        VOCABULARY.read_text(encoding="utf-8")
    )
    return vocabulary


def _is_required(element: Element) -> bool:
    return element.get("validations", {}).get("required") is True


def _findings(
    form: Form,
    vocabulary: Mapping[str, Mapping[str, str]],
    arguments: argparse.ArgumentParser,
) -> list[str]:
    """Return every way in which the form and its two readers disagree."""
    fields = {element["id"]: element for element in form["body"] if "id" in element}
    findings: list[str] = []
    needed = dict.fromkeys(ASKED_BESIDE_THE_ARGUMENTS, True)
    for action in arguments._actions:
        if action.dest not in NOT_ASKED:
            needed[action.dest] = action.required
    for name, required in needed.items():
        if name not in fields:
            findings.append(f"the form has no field {name}")
        elif required and not _is_required(fields[name]):
            findings.append(f"the field {name} can be left empty")
    for name, kind in CHOICES.items():
        field = fields.get(name)
        if field is None:
            continue
        if field["type"] != "dropdown":
            findings.append(f"the field {name} is no dropdown")
        elif field["attributes"].get("options") != list(vocabulary[kind].values()):
            findings.append(f"the choices of {name} are not the {kind} of the list")
    return findings


def test_the_form_agrees_with_the_script_and_the_device_list() -> None:
    """The real form has no finding."""
    findings = _findings(_form(), _vocabulary(), parser())

    assert not findings, (
        "a tester cannot hand in what is needed. Change "
        ".github/ISSUE_TEMPLATE/device_test.yml: give each argument of "
        "scripts/judge_device_test.py a field with the same id, and each "
        "dropdown the labels of device-vocabulary.json:\n" + "\n".join(findings)
    )


@pytest.mark.parametrize("kind", ["integrations", "calibration_types"])
def test_a_new_name_in_the_device_list_is_red(kind: str) -> None:
    """A name the form does not offer cannot be chosen by a tester."""
    vocabulary = _vocabulary()
    vocabulary[kind]["made_up"] = "Made Up"

    assert any(kind in finding for finding in _findings(_form(), vocabulary, parser()))


def test_a_new_required_argument_is_red() -> None:
    """The maintainer would have nothing to type in for it."""
    arguments = parser()
    arguments.add_argument("--room-size", required=True)

    assert _findings(_form(), _vocabulary(), arguments) == [
        "the form has no field room_size"
    ]


def test_a_new_optional_argument_is_red() -> None:
    """Someone has to decide whether the tester or the maintainer types it."""
    arguments = parser()
    arguments.add_argument("--room-size")

    assert _findings(_form(), _vocabulary(), arguments) == [
        "the form has no field room_size"
    ]


@pytest.mark.parametrize(
    "name",
    [
        "model",
        "integration",
        "calibration_type",
        "firmware",
        "disconnected_from",
        "disconnected_until",
        "download",
    ],
)
def test_a_field_that_stops_being_required_is_red(name: str) -> None:
    """A form without that answer cannot be judged."""
    form = copy.deepcopy(_form())
    (field,) = [element for element in form["body"] if element.get("id") == name]
    field["validations"] = {"required": False}

    assert _findings(form, _vocabulary(), parser()) == [
        f"the field {name} can be left empty"
    ]


def _upload(form: Form) -> int:
    (position,) = [
        position
        for position, element in enumerate(form["body"])
        if element["type"] == "upload"
    ]
    return position


def test_the_download_is_a_json_upload() -> None:
    """The diagnostics download is one ``.json`` file."""
    upload = _form()["body"][_upload(_form())]

    assert upload.get("id") == "download"
    assert upload.get("validations", {}).get("accept") == ".json"


def test_the_form_says_above_the_upload_what_the_download_reveals() -> None:
    """A tester reads this before the file is on GitHub."""
    form = _form()
    above = " ".join(
        element["attributes"].get("value", "")
        for element in form["body"][: _upload(form)]
        if element["type"] == "markdown"
    )
    note = " ".join(above.split())

    for statement in (
        "This issue is public",
        "entity and room names",
        "the times of target changes",
        "when somebody was at home",
        "as soon as you add it",
        "look into the file",
    ):
        assert statement in note


def test_the_form_cannot_be_sent_without_the_confirmation() -> None:
    """One box stands above the upload, and it has to be ticked."""
    form = _form()
    boxes = [
        option
        for element in form["body"][: _upload(form)]
        if element["type"] == "checkboxes"
        for option in element["attributes"].get("options", [])
        if isinstance(option, dict)
    ]

    assert len(boxes) == 1
    assert boxes[0].get("required") is True
    assert "at home" in boxes[0]["label"]


@pytest.mark.parametrize(
    ("name", "option"),
    [
        ("disconnected_from", "--disconnected-from"),
        ("disconnected_until", "--disconnected-until"),
    ],
)
def test_the_example_of_a_time_is_one_the_script_takes(name: str, option: str) -> None:
    """The tester copies the form of the example."""
    (field,) = [element for element in _form()["body"] if element.get("id") == name]
    example = field["attributes"].get("placeholder", "")
    (action,) = [a for a in parser()._actions if option in a.option_strings]

    assert example
    assert example in field["attributes"].get("description", "")
    assert callable(action.type)
    action.type(example)


def test_every_template_keeps_a_name_of_its_own() -> None:
    """GitHub drops a template whose name another one has."""
    names = [
        line.removeprefix("name:").strip()
        for template in sorted(TEMPLATES.iterdir())
        if template.name != "config.yml"
        for line in template.read_text(encoding="utf-8").splitlines()
        if line.startswith("name:")
    ]

    assert len(names) == 3
    assert len(set(names)) == len(names)


def test_the_script_takes_what_the_guide_tells_a_tester_to_write_without_a_firmware(
    tmp_path: Path,
) -> None:
    """Some thermostats show none, and the test must not end at that."""
    guide = (ROOT / "docs" / "working-devices" / "device-test.md").read_text("utf-8")
    firmware_section = guide.partition("## Where to read the firmware")[2]
    told = re.findall(r"write `([^`]+)`", firmware_section)

    assert told
    for firmware in told:
        judged = judge(tmp_path, sound_download(), {"--firmware": firmware})
        assert judged.exit_code == 0, judged.output
