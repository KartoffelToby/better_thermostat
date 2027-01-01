"""The Integration Quality Scale rules the repository tracks, and their status.

Home Assistant grades integrations by the rules in its Integration Quality
Scale and records an integration's progress in ``quality_scale.yaml``. Hassfest
validates that file for core integrations only, so here the tests hold it: a
test carries ``@pytest.mark.quality_rule("<rule>")`` for the rule it checks,
a rule marked ``todo`` runs its tests as strict ``xfail``, and
``tests/gates/test_quality_scale.py`` keeps the file and the markers in step.

https://developers.home-assistant.io/docs/core/integration-quality-scale/
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"
TRANSLATIONS = DOCS / "de"
QUALITY_SCALE_FILE = (
    REPO_ROOT / "custom_components" / "better_thermostat" / "quality_scale.yaml"
)

# The Bronze tier as Home Assistant's hassfest lists it.
BRONZE_RULES = frozenset(
    {
        "action-setup",
        "appropriate-polling",
        "brands",
        "common-modules",
        "config-flow",
        "config-flow-test-coverage",
        "dependency-transparency",
        "docs-actions",
        "docs-conditions",
        "docs-high-level-description",
        "docs-installation-instructions",
        "docs-removal-instructions",
        "docs-triggers",
        "entity-event-setup",
        "entity-unique-id",
        "has-entity-name",
        "runtime-data",
        "test-before-configure",
        "test-before-setup",
        "unique-config-entry",
    }
)

# The Silver tier as Home Assistant's hassfest lists it.
SILVER_RULES = frozenset(
    {
        "action-exceptions",
        "config-entry-unloading",
        "docs-configuration-parameters",
        "docs-installation-parameters",
        "entity-unavailable",
        "integration-owner",
        "log-when-unavailable",
        "parallel-updates",
        "reauthentication-flow",
        "test-coverage",
    }
)

# The Gold tier as Home Assistant's hassfest lists it.
GOLD_RULES = frozenset(
    {
        "devices",
        "diagnostics",
        "discovery",
        "discovery-update-info",
        "docs-data-update",
        "docs-examples",
        "docs-known-limitations",
        "docs-supported-devices",
        "docs-supported-functions",
        "docs-troubleshooting",
        "docs-use-cases",
        "dynamic-devices",
        "entity-category",
        "entity-device-class",
        "entity-disabled-by-default",
        "entity-translations",
        "exception-translations",
        "icon-translations",
        "reconfiguration-flow",
        "repair-issues",
        "stale-devices",
    }
)

# The Platinum tier as Home Assistant's hassfest lists it.
PLATINUM_RULES = frozenset({"async-dependency", "inject-websession", "strict-typing"})

STATUSES = frozenset({"done", "todo", "exempt"})


@cache
def recorded_rules() -> dict[str, dict[str, str]]:
    """Return each rule in ``quality_scale.yaml`` as its status and comment.

    A rule is written either as its bare status or as a mapping with
    ``status`` and ``comment``; both come back as the mapping.
    """
    document = yaml.safe_load(QUALITY_SCALE_FILE.read_text(encoding="utf-8"))
    return {
        rule: entry if isinstance(entry, dict) else {"status": entry}
        for rule, entry in document["rules"].items()
    }


def rule_status(rule: str) -> str | None:
    """Return the recorded status of ``rule``, or None for an unknown rule."""
    entry = recorded_rules().get(rule)
    return None if entry is None else entry.get("status")


def english_pages() -> list[Path]:
    """Return the pages the documentation rules read: the English ones.

    The translations name settings and headings in their own language, and a
    term that only a translation mentions is not documented.
    `website/checks/translations.ts` holds the translations to these pages.
    """
    pages = [*DOCS.rglob("*.md"), *DOCS.rglob("*.mdx")]
    return sorted(page for page in pages if not page.is_relative_to(TRANSLATIONS))
