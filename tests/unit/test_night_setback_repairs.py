"""Examples at the anomaly repairs: one standing issue names the learned night setback.

``night_setback_detected`` is raised when a window is learned, as a warning
the user can ignore and cannot fix. It stays raised while the window is
learned, and goes with the window, with the Anomaly Detection switch and
with the thermostat (``tests/integration/test_night_setback_issue_lifecycle.py``).
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from homeassistant.core import Event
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
WINDOW = SetbackWindow(
    start=time(2, 55),
    end=time(6, 32),
    last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
)
NOTHING_LEARNED = make_state(anomaly_detection=True)
LEARNED = make_state(
    anomaly_detection=True,
    night_setback=NightSetbackState(window=WINDOW, change=SetbackChange.LEARNED),
)
CONFIRMED = make_state(
    anomaly_detection=True,
    night_setback=NightSetbackState(
        window=SetbackWindow(
            start=time(2, 17),
            end=time(6, 32),
            last_confirmed=datetime(2026, 12, 3, 6, 10, tzinfo=BERLIN),
        )
    ),
)

CONFIRMED_SAME_HOURS = make_state(
    anomaly_detection=True,
    night_setback=NightSetbackState(
        window=SetbackWindow(
            start=time(2, 55),
            end=time(6, 32),
            last_confirmed=datetime(2026, 12, 3, 6, 10, tzinfo=BERLIN),
        )
    ),
)


def _learn(hass):
    bt = _configured_bt(hass)
    sync_anomaly_repairs_and_actions(bt, make_snapshot(), NOTHING_LEARNED, LEARNED)
    return bt


async def test_learning_a_window_raises_a_warning_that_names_the_room_and_the_hours(
    hass,
):
    bt = _learn(hass)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_key == "night_setback_detected"
    assert issue.translation_placeholders == {
        "name": bt.device_name,
        "start": "02:55",
        "end": "06:32",
    }


async def test_an_ignored_issue_stays_ignored_and_a_confirmation_raises_it_not_again(
    hass,
):
    bt = _learn(hass)
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)
    updates: list[Event] = []
    hass.bus.async_listen(ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, updates.append)

    sync_anomaly_repairs_and_actions(bt, make_snapshot(), LEARNED, CONFIRMED_SAME_HOURS)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None
    assert updates == []


async def test_a_window_learned_before_a_restart_raises_the_issue_again(hass):
    """The restored window is in the kernel before the first cycle runs."""
    bt = _configured_bt(hass)

    sync_anomaly_repairs_and_actions(bt, make_snapshot(), CONFIRMED, CONFIRMED)

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None


async def test_forgetting_the_window_withdraws_the_issue(hass):
    bt = _learn(hass)
    forgotten = make_state(
        anomaly_detection=True,
        night_setback=NightSetbackState(change=SetbackChange.FORGOTTEN),
    )

    sync_anomaly_repairs_and_actions(bt, make_snapshot(), LEARNED, forgotten)

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_turning_anomaly_detection_off_withdraws_the_issue(hass):
    bt = _learn(hass)
    switched_off = make_state(anomaly_detection=False)

    sync_anomaly_repairs_and_actions(bt, None, LEARNED, switched_off)

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None
