"""Amazon addresses stay out of the software and its README.

Amazon forbids partner links in software, and a link in the README carries no
mark that it is advertising. The build of the website checks its own pages
(``website/checks/site.ts``). These files never reach that build.
"""

from pathlib import Path
import re

import pytest

REPO = Path(__file__).resolve().parents[2]
READ_SUFFIXES = {".json", ".md", ".py", ".toml", ".yaml", ".yml"}

AMAZON_ADDRESS = re.compile(
    r"""
    //(?:[^\s/@]*@)?(?:[\w-]+\.)*(?:[a-z0-9-]+-)?(?:amazon|amzn)(?:-[a-z0-9-]+)?\.[a-z]{2}
    | \bwww\.(?:amazon|amzn)\.[a-z]{2}
    | (?<![\w-])(?:amazon|amzn)(?:\.[a-z]{2,4}){1,2}[/?\#]
    | (?<![\w-])amzn\.(?:to|eu|com|asia)\b
    | (?<![\w.-])(?:www\.)?a\.co/
    | //(?:[^\s/@]*@)?(?:[\w-]+\.)+amazon(?![\w.-])
    | (?<![\w.-])(?:[\w-]+\.)+amazon/
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _shipped_files() -> list[Path]:
    component = REPO / "custom_components" / "better_thermostat"
    blueprints = REPO / "blueprints"
    files = [REPO / "README.md", REPO / "hacs.json"]
    for directory in (component, blueprints):
        files += [path for path in directory.rglob("*") if path.suffix in READ_SUFFIXES]
    return sorted(files)


def test_the_software_and_its_readme_hold_no_amazon_address():
    """A finding names the file and the line to take the address out of."""
    findings = [
        f"{path.relative_to(REPO)}:{number}: {line.strip()}"
        for path in _shipped_files()
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        )
        if AMAZON_ADDRESS.search(line)
    ]
    assert not findings, (
        "Amazon forbids partner links in software, and here nothing marks them as "
        "advertising. Write the name of the product without a link, or link the "
        "page of its manufacturer:\n" + "\n".join(findings)
    )


def test_the_scan_reads_the_readme_the_code_and_the_translations():
    """An empty file list would pass the scan without reading anything."""
    names = {path.relative_to(REPO).as_posix() for path in _shipped_files()}
    assert {
        "README.md",
        "custom_components/better_thermostat/climate.py",
        "custom_components/better_thermostat/translations/en.json",
    } <= names


@pytest.mark.parametrize(
    "line",
    [
        "[Sensor](https://amzn.to/40jCClw)",
        "https://www.amazon.de/dp/B07D37FKGY?tag=haber01-21",
        "//Amazon.co.uk/dp/B07D37FKGY",
        "HTTPS://WWW.AMAZON.FR/dp/B07D37FKGY",
        "amzn.eu/d/abc",
        "https://a.co/d/abc",
        "https://m.media-amazon.com/images/I/1.jpg",
        "https://link.amazon/abc",
        "link.amazon/abc",
    ],
)
def test_an_amazon_address_is_found(line: str):
    """Stores of other countries, short links and image servers count as well."""
    assert AMAZON_ADDRESS.search(line)


@pytest.mark.parametrize(
    "line",
    [
        "Amazon Alexa",
        "the shop Amazon.de",
        "the river.amazon",
        "https://data.co/x",
        "data.coordinator",
    ],
)
def test_a_name_is_no_address(line: str):
    """Naming Amazon or one of its services stays allowed."""
    assert not AMAZON_ADDRESS.search(line)
