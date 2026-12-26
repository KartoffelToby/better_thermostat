"""Tests for repair-issue cleanup on config-entry unload and removal.

Better Thermostat raises repair issues for runtime conditions (an invalid
sensor reading, a missing entity, degraded mode). Removing the config entry
must remove them, so that none lingers after the thermostat is gone, and
must leave the issues of every other entry standing.
"""

import ast
from asyncio import Lock
from pathlib import Path
from unittest.mock import AsyncMock, patch

from homeassistant.const import CONF_NAME
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components import better_thermostat
from custom_components.better_thermostat import (
    DOMAIN,
    RELOAD_LOCKS,
    async_remove_entry,
    async_unload_entry,
)
from custom_components.better_thermostat.events.contact import CONTACT_ROLES
from custom_components.better_thermostat.utils.const import (
    CONF_HUMIDITY_SENSOR,
    CONF_OUTDOOR_SENSOR,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
)
from custom_components.better_thermostat.utils.helpers import entry_issue_id

TRV_ENTITY_ID = "climate.fritz_kinderzimmer"

# Every issue the runtime raises for one entry: one per condition of the
# thermostat, and the missing-entity issue of each of its TRVs.
ENTRY_WIDE_TRANSLATION_KEYS = (
    "invalid_external_temperature",
    "degraded_mode",
    "heating_supply_failure",
    *(role.issue_translation_key for role in CONTACT_ROLES),
)
TRV_TRANSLATION_KEYS = ("missing_entity", "trv_no_heat_response", "valve_leak_detected")


LINKED_OR_NOT = pytest.mark.parametrize(
    "linked", [pytest.param(True, id="linked"), pytest.param(False, id="unlinked")]
)


def _make_entry(hass, entry_id: str = "abcd1234", **overrides) -> MockConfigEntry:
    data: dict[str, object] = {
        CONF_NAME: "Kinderzimmer",
        CONF_THERMOSTAT: [{"trv": TRV_ENTITY_ID, "advanced": {}}],
        CONF_TEMPERATURE_SENSOR: "sensor.kinderzimmer_temperature",
    }
    data.update(overrides)
    entry = MockConfigEntry(
        domain=DOMAIN, entry_id=entry_id, title="Kinderzimmer", data=data
    )
    entry.add_to_hass(hass)
    return entry


def _raise_every_issue(hass, entry_id: str, *, linked: bool = True) -> set[str]:
    """Raise every issue the runtime can raise for ``entry_id``; return their ids.

    Without ``linked`` they carry no config entry, like the issues Better
    Thermostat 2.0 left in the registry.
    """
    issue_ids = {
        entry_issue_id(entry_id, key) for key in ENTRY_WIDE_TRANSLATION_KEYS
    } | {entry_issue_id(entry_id, key, TRV_ENTITY_ID) for key in TRV_TRANSLATION_KEYS}
    for issue_id in issue_ids:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            config_entry_id=entry_id if linked else None,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="degraded_mode",
        )
    return issue_ids


def _open_issues(hass) -> set[str]:
    return {
        issue_id for (domain, issue_id) in ir.async_get(hass).issues if domain == DOMAIN
    }


@pytest.fixture(autouse=True)
def patched_remove_store():
    """Keep the state store out of the repair-issue assertions.

    Removing the store is a separate concern that reaches for the config
    directory, which these tests do not look at.
    """
    with patch(
        "custom_components.better_thermostat.utils.state_manager"
        ".StateManager.async_remove_store",
        new_callable=AsyncMock,
    ):
        yield


class TestAsyncRemoveEntryCleansRepairIssues:
    """Removing an entry deletes its repair issues and no others."""

    @LINKED_OR_NOT
    async def test_deletes_every_issue_the_entry_raised(self, hass, linked):
        """No repair issue of a removed thermostat outlives it."""
        entry = _make_entry(hass)
        raised = _raise_every_issue(hass, entry.entry_id, linked=linked)
        assert raised == _open_issues(hass)

        assert await hass.config_entries.async_remove(entry.entry_id)

        assert _open_issues(hass) == set()

    async def test_keeps_the_issues_of_an_entry_with_the_same_name(self, hass):
        """Two thermostats of one name keep their issues apart.

        The issues are told apart by the config entry, not by the name the
        user gave both thermostats.
        """
        removed = _make_entry(hass, "removed_entry")
        kept = _make_entry(hass, "kept_entry")
        _raise_every_issue(hass, removed.entry_id)
        kept_issues = _raise_every_issue(hass, kept.entry_id)

        assert await hass.config_entries.async_remove(removed.entry_id)

        assert _open_issues(hass) == kept_issues

    @pytest.mark.parametrize(
        "stored",
        [
            pytest.param({CONF_THERMOSTAT: "climate.trv_one"}, id="bare-string"),
            pytest.param(
                {
                    CONF_THERMOSTAT: 3,
                    CONF_HUMIDITY_SENSOR: ["sensor.not_an_entity_id"],
                    CONF_OUTDOOR_SENSOR: 5,
                },
                id="unparsable",
            ),
            pytest.param({CONF_NAME: None}, id="name-none"),
        ],
    )
    async def test_an_entry_with_settings_setup_refuses_is_cleaned_up(
        self, hass, stored
    ):
        """Settings setup refuses do not stop the removal's cleanup.

        The callback is awaited directly: Home Assistant logs an error it
        raises and deletes the linked issues regardless.
        """
        entry = _make_entry(hass, **stored)
        _raise_every_issue(hass, entry.entry_id)

        await async_remove_entry(hass, entry)

        assert _open_issues(hass) == set()

    async def test_drops_the_reload_lock_of_the_removed_entry(self, hass):
        """The lock an entry reloads on is dropped with the entry.

        The locks outlive the per-entry data on purpose, so that a reload can
        hold one across the unload it drives. Removal is therefore the only
        point at which one can be let go.
        """
        entry = _make_entry(hass)
        hass.data[RELOAD_LOCKS] = {entry.entry_id: Lock(), "other_entry": Lock()}

        await async_remove_entry(hass, entry)

        assert list(hass.data[RELOAD_LOCKS]) == ["other_entry"]


class TestAsyncUnloadEntryCleansRepairIssues:
    """``async_unload_entry`` deletes the entry's issues once it has unloaded."""

    @LINKED_OR_NOT
    @pytest.mark.parametrize(("unloaded", "left_open"), [(True, False), (False, True)])
    async def test_the_issues_go_with_the_unload(
        self, hass, unloaded, left_open, linked
    ):
        """An entry whose platforms stay loaded keeps reporting what it raised."""
        entry = _make_entry(hass)
        raised = _raise_every_issue(hass, entry.entry_id, linked=linked)

        with patch.object(
            hass.config_entries,
            "async_unload_platforms",
            AsyncMock(return_value=unloaded),
        ):
            assert await async_unload_entry(hass, entry) is unloaded

        assert _open_issues(hass) == (raised if left_open else set())


# Neither belongs to one entry: one is about Home Assistant, the other names
# every entry that shares a thermostat.
UNLINKED_TRANSLATION_KEYS = {"unsupported_home_assistant", "shared_trv"}


def test_every_issue_of_one_entry_is_linked_to_it():
    """Home Assistant finds the issues of a config entry by this link alone."""
    linked: list[str] = []
    unlinked: set[str] = set()
    package = Path(better_thermostat.__file__).parent
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "async_create_issue"
            ):
                keywords = {kw.arg: ast.unparse(kw.value) for kw in node.keywords}
                if "config_entry_id" in keywords:
                    linked.append(keywords["config_entry_id"])
                else:
                    unlinked.add(keywords["translation_key"].strip("'"))

    assert linked
    assert set(linked) == {"self._config_entry_id"}
    assert unlinked == UNLINKED_TRANSLATION_KEYS
