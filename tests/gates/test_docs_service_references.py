"""Consistency checks between the documentation and the names the integration ships.

The published site is built straight from ``docs/``, so a service name that only
exists in prose is a broken instruction for every reader. These checks tie the
documentation to ``services.yaml``, ``triggers.yaml`` and ``conditions.yaml``: a
``better_thermostat.<name>`` token in a doc page or a bundled blueprint has to
name a service, a trigger or a condition the integration offers.

``RETIRED`` holds the names the integration does not register any more. They are
allowed in exactly one file, the migration guide that tells readers what to call
instead, and nowhere in anything the integration ships. That guide is also the
only place a reader can look a retired name up, so every name in ``RETIRED`` has
to appear there.

The general scan matches domain-prefixed tokens only. Bare names are matched for
``RETIRED`` alone, where the list of names is known; a general bare-identifier
scan would match every snake_case word in the prose — entity ids, option keys,
blueprint inputs — and report hundreds of them that are not service names.
"""

from pathlib import Path
import re

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPONENT = REPO / "custom_components" / "better_thermostat"
SERVICES_YAML = COMPONENT / "services.yaml"
TRIGGERS_YAML = COMPONENT / "triggers.yaml"
MIGRATION_PAGE = Path("deep-explanations") / "schedule-and-night-mode.md"
MIGRATION_DOC = REPO / "docs" / MIGRATION_PAGE
MIGRATION_DOCS = (MIGRATION_DOC, REPO / "docs" / "de" / MIGRATION_PAGE)
SCHEDULE_DOC = REPO / "docs" / "schedule.md"
ASTRO_CONFIG = REPO / "website" / "astro.config.mjs"

RETIRED = {
    "save_current_target_temperature",
    "restore_saved_target_temperature",
    "set_temp_target_temperature",
}

SERVICE_REFERENCE = re.compile(r"better_thermostat\.([a-z0-9_]+)")


def _documentation_files() -> list[Path]:
    docs = REPO / "docs"
    files = [*docs.rglob("*.md"), *docs.rglob("*.mdx")]
    files += (REPO / "blueprints").glob("*.yaml")
    return sorted(files)


def _shipped_files() -> list[Path]:
    files = [SERVICES_YAML, COMPONENT / "strings.json"]
    files += (COMPONENT / "translations").glob("*.json")
    files += (REPO / "blueprints").glob("*.yaml")
    files += COMPONENT.rglob("*.py")
    return sorted(files)


def _declared_services() -> set[str]:
    return set(yaml.safe_load(SERVICES_YAML.read_text(encoding="utf-8")))


def _declared_automation_names() -> set[str]:
    """Return the triggers and conditions the integration describes."""
    return {
        name
        for file_name in ("triggers.yaml", "conditions.yaml")
        for name in yaml.safe_load((COMPONENT / file_name).read_text(encoding="utf-8"))
        if not name.startswith(".")
    }


def _referenced_services(path: Path) -> set[str]:
    return set(SERVICE_REFERENCE.findall(path.read_text(encoding="utf-8")))


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def test_docs_reference_only_declared_names():
    allowed = _declared_services() | _declared_automation_names() | RETIRED
    unknown = {
        _rel(path): sorted(_referenced_services(path) - allowed)
        for path in _documentation_files()
        if _referenced_services(path) - allowed
    }
    assert not unknown, (
        "documentation refers to names that are no service, trigger or condition: "
        f"{unknown}"
    )


def test_retired_service_names_appear_only_in_the_migration_doc():
    offenders = {}
    for path in _documentation_files():
        if path in MIGRATION_DOCS:
            continue
        text = path.read_text(encoding="utf-8")
        stale = sorted(name for name in RETIRED if name in text)
        if stale:
            offenders[_rel(path)] = stale
    assert not offenders, (
        "retired service names belong only in "
        f"{_rel(MIGRATION_DOC)}, but were found in: {offenders}"
    )


def test_every_retired_service_name_is_covered_by_the_migration_doc():
    text = MIGRATION_DOC.read_text(encoding="utf-8")
    uncovered = sorted(name for name in RETIRED if name not in text)
    assert not uncovered, (
        f"{_rel(MIGRATION_DOC)} is the only page allowed to name a retired "
        "service, so a reader looking one up finds nothing unless every name in "
        f"RETIRED is covered there; missing: {uncovered}"
    )


def test_retired_service_names_are_not_shipped():
    offenders = {}
    for path in _shipped_files():
        text = path.read_text(encoding="utf-8")
        stale = sorted(name for name in RETIRED if name in text)
        if stale:
            offenders[_rel(path)] = stale
    assert not offenders, f"retired service names are still shipped in: {offenders}"


def test_scanner_finds_a_declared_service_reference():
    declared = _declared_services()
    found: set[str] = set()
    for path in _documentation_files():
        found |= _referenced_services(path)
    assert found & declared, (
        "no documentation page names a service that services.yaml declares, so "
        "test_docs_reference_only_declared_names compares the documentation "
        "against an allow-list that nothing exercises and passes vacuously; "
        f"declared: {sorted(declared)}, found in the docs: {sorted(found)}"
    )


def test_schedule_page_is_absent_and_redirected():
    assert not SCHEDULE_DOC.exists(), (
        f"{_rel(SCHEDULE_DOC)} must not exist; {_rel(MIGRATION_DOC)} covers this topic"
    )
    config = ASTRO_CONFIG.read_text(encoding="utf-8")
    assert '"/schedule": "/deep-explanations/schedule-and-night-mode/"' in config, (
        f"{_rel(ASTRO_CONFIG)} must redirect the retired /schedule URL"
    )
