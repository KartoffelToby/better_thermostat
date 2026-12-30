"""The device list on the website and the model quirks name the same devices.

``website/src/data/devices.yaml`` is the only source of the page "Works with
Better Thermostat". A model that gets a quirk module or an alias belongs on that
page. An integration without a device test is shown as built-in support, so an
entry whose model IDs all load the default quirks has to have a test under each
of its integrations. Which module a model ID loads is asked of the loader itself,
so the alias table, the cleaned-up name and the fallback count the way they do at
runtime.
"""

import importlib
import json
from pathlib import Path
import pkgutil
from types import ModuleType
from typing import NamedTuple, NotRequired, TypedDict
from unittest.mock import patch

import pytest
import yaml

from custom_components.better_thermostat import model_fixes
from custom_components.better_thermostat.model_fixes import model_quirks
from custom_components.better_thermostat.utils.calibration.modes import (
    CalibrationOutput,
)
from tests.factories import ThermostatStandIn

DATA = Path(__file__).resolve().parents[2] / "website" / "src" / "data"
DEVICE_DATA = DATA / "devices.yaml"
VOCABULARY = DATA / "device-vocabulary.json"
NO_DEVICE = {"default", "model_quirks", "types"}

QUIRK_MODULES = {
    info.name for info in pkgutil.iter_modules(model_fixes.__path__)
} - NO_DEVICE
ALIASES = set(model_quirks._QUIRK_MODULE_ALIASES)


class Record(TypedDict):
    """What the gate reads of a device test."""

    integration: str


class ListedDevice(TypedDict):
    """What the gate reads of a device in the data file."""

    manufacturer: str
    model: str
    model_ids: list[str]
    integrations: list[str]
    tests: NotRequired[list[Record]]


class Entry(NamedTuple):
    """The model IDs of a device and its integrations without a device test."""

    model_ids: list[str]
    untested: list[str]


type Entries = dict[str, Entry]


def _listed(devices: list[ListedDevice]) -> Entries:
    """Key the devices by manufacturer and model."""
    entries: Entries = {}
    for device in devices:
        tested = {test["integration"] for test in device.get("tests", [])}
        entries[f"{device['manufacturer']} {device['model']}"] = Entry(
            device["model_ids"],
            [name for name in device["integrations"] if name not in tested],
        )
    return entries


def _listed_devices() -> Entries:
    """Read the entries of the data file."""
    content = yaml.safe_load(DEVICE_DATA.read_text(encoding="utf-8"))
    return _listed(content["devices"])


async def _loaded_module(model_id: str) -> str:
    """Name the quirk module the loader picks for a model ID."""

    async def _import(_hass: object, name: str) -> ModuleType:
        return importlib.import_module(name)

    host = ThermostatStandIn()
    host.device_name = "device list"
    with patch.object(model_quirks, "async_import_module", side_effect=_import):
        loaded = await model_quirks.load_model_quirks(host, model_id, "climate.trv")
    assert isinstance(loaded, ModuleType)
    return loaded.__name__.rpartition(".")[2]


async def _findings(devices: Entries) -> list[str]:
    """Compare the entries with the quirk modules and aliases, in both directions."""
    modules = {
        name: {await _loaded_module(model_id) for model_id in entry.model_ids}
        for name, entry in devices.items()
    }
    listed_modules = set[str]().union(*modules.values())
    listed_ids = {
        model_id for entry in devices.values() for model_id in entry.model_ids
    }
    return [
        *(
            f"quirk module {module} has no entry: a buyer cannot find a model the code"
            f" handles. Add the model to {DEVICE_DATA.name} with the model ID it reports."
            for module in sorted(QUIRK_MODULES - listed_modules)
        ),
        *(
            f"alias {alias!r} has no entry: a user cannot find the model ID Home"
            f" Assistant shows. Add it to model_ids of its model in {DEVICE_DATA.name}."
            for alias in sorted(ALIASES - listed_ids)
        ),
        *(
            f"entry {name} has no handling: each of its model IDs loads the default"
            " quirks, and it has no device test under"
            f" {', '.join(devices[name].untested)}. The page would claim built-in"
            " support that is not there. Correct the model IDs, add the quirk module"
            " or alias, or keep under integrations only those with a device test."
            for name, loaded in modules.items()
            if loaded <= NO_DEVICE and devices[name].untested
        ),
    ]


async def test_the_device_list_and_the_model_quirks_agree() -> None:
    """Each module and alias has an entry, and each entry a module or an alias."""
    findings = await _findings(_listed_devices())
    assert not findings, "\n".join(findings)


def test_the_scan_sees_the_modules_and_the_aliases() -> None:
    """An empty scan would let the comparison pass on nothing."""
    assert {"TRVZB", "Eve_Thermo", "SEA801-Zigbee_SEA802-Zigbee"} <= QUIRK_MODULES
    assert {"Spirit", "BHT-002/BHT-006"} <= ALIASES


@pytest.mark.parametrize(
    ("model_id", "finding"),
    [
        ("TRVZB", "quirk module TRVZB has no entry"),
        ("Eve Thermo", "quirk module Eve_Thermo has no entry"),
        (
            "SEA801-Zigbee/SEA802-Zigbee",
            "entry Saswell SEA801 / SEA802 has no handling",
        ),
        ("WT-A03E", "alias 'WT-A03E' has no entry"),
    ],
)
async def test_a_misspelt_model_id_is_found(model_id: str, finding: str) -> None:
    """The ID that no longer matches leaves its module, alias or entry alone."""
    devices = {
        name: entry._replace(
            model_ids=[
                f"{known}-typo" if known == model_id else known
                for known in entry.model_ids
            ]
        )
        for name, entry in _listed_devices().items()
    }
    assert finding in "\n".join(await _findings(devices))


async def test_an_entry_without_handling_is_found() -> None:
    """A made-up model loads the default quirks, and so does the default's own name."""
    made_up = {
        "Acme Valve": Entry(["ACME-1"], ["mqtt"]),
        "Acme Generic": Entry(["default"], ["mqtt"]),
    }
    findings = await _findings(_listed_devices() | made_up)
    assert [finding.partition(":")[0] for finding in findings] == [
        "entry Acme Valve has no handling",
        "entry Acme Generic has no handling",
    ]


def _cloud_head(*tested: str) -> ListedDevice:
    """Make up a head on two integrations whose model no quirk module handles."""
    return {
        "manufacturer": "Acme",
        "model": "Cloud Head",
        "model_ids": ["ACME-CLOUD"],
        "integrations": ["tado", "matter"],
        "tests": [{"integration": integration} for integration in tested],
    }


async def test_a_tested_model_needs_no_quirk_module() -> None:
    """A device test lists a model that the code has no handling for."""
    cloud_head = _listed([_cloud_head("tado", "matter")])
    assert await _findings(_listed_devices() | cloud_head) == []


async def test_an_integration_without_handling_and_test_is_found() -> None:
    """The page would show the untested integration as built-in support."""
    findings = await _findings(_listed_devices() | _listed([_cloud_head("tado")]))
    assert [finding.partition(".")[0] for finding in findings] == [
        "entry Acme Cloud Head has no handling: each of its model IDs loads the"
        " default quirks, and it has no device test under matter"
    ]


def test_the_website_names_the_calibration_types_better_thermostat_stores() -> None:
    """A record of a device test holds the value the diagnostics download shows."""
    vocabulary = json.loads(VOCABULARY.read_text(encoding="utf-8"))
    assert set(vocabulary["calibration_types"]) == {
        kind.value for kind in CalibrationOutput
    }
