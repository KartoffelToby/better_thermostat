"""A confirmation that widens the window updates the hours the issue names.

The issue keeps its id, so Home Assistant keeps the user's choice: a raised
issue shows the new hours, an ignored one stays ignored.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from homeassistant.helpers import issue_registry as ir

from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackChange,
    SetbackWindow,
)
from custom_components.better_thermostat.utils.anomaly_repairs import (
    sync_anomaly_repairs_and_actions,
)
from custom_components.better_thermostat.utils.const import DOMAIN
from custom_components.better_thermostat.utils.helpers import entry_issue_id
from tests.factories import DEFAULT_CONFIG_ENTRY_ID, make_snapshot, make_state
from tests.unit.test_anomaly_repairs import _configured_bt

BERLIN = ZoneInfo("Europe/Berlin")
ISSUE_ID = entry_issue_id(DEFAULT_CONFIG_ENTRY_ID, "night_setback_detected")
LEARNED = make_state(
    anomaly_detection=True,
    night_setback=NightSetbackState(
        window=SetbackWindow(
            start=time(2, 55),
            end=time(6, 32),
            last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
        ),
        change=SetbackChange.LEARNED,
    ),
)
WIDENED = make_state(
    anomaly_detection=True,
    night_setback=NightSetbackState(
        window=SetbackWindow(
            start=time(2, 17),
            end=time(6, 32),
            last_confirmed=datetime(2026, 12, 3, 6, 10, tzinfo=BERLIN),
        )
    ),
)


def _hours(hass) -> tuple[str, str]:
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_placeholders is not None
    return issue.translation_placeholders["start"], issue.translation_placeholders[
        "end"
    ]


async def test_a_widening_confirmation_updates_the_hours_of_a_raised_issue(hass):
    bt = _configured_bt(hass)
    sync_anomaly_repairs_and_actions(bt, make_snapshot(), make_state(), LEARNED)

    sync_anomaly_repairs_and_actions(bt, make_snapshot(), LEARNED, WIDENED)

    assert _hours(hass) == ("02:17", "06:32")


async def test_a_widening_confirmation_keeps_an_ignored_issue_ignored(hass):
    bt = _configured_bt(hass)
    sync_anomaly_repairs_and_actions(bt, make_snapshot(), make_state(), LEARNED)
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)

    sync_anomaly_repairs_and_actions(bt, make_snapshot(), LEARNED, WIDENED)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None
    assert _hours(hass) == ("02:17", "06:32")
