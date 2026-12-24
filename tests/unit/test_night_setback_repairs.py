"""Examples at the anomaly repairs: a night setback is no fault, an outage is one.

A learned night setback raises no repair issue, whatever happens to its
window: the sensor "Heat supply" shows it. An outage the window does not
explain still raises the heating supply failure.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from homeassistant.helpers import issue_registry as ir
import pytest

from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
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
NO_HEAT = AnomalyState(
    no_heat_delivery=FaultSlot(phase=FaultPhase.ACTIVE, since=0.0, active_since=0.0)
)


def _window(start: time, confirmed_on: int) -> SetbackWindow:
    return SetbackWindow(
        start=start,
        end=time(6, 32),
        last_confirmed=datetime(2026, 12, confirmed_on, 6, 10, tzinfo=BERLIN),
    )


NOTHING_LEARNED = NightSetbackState()
LEARNED = NightSetbackState(
    window=_window(time(2, 55), 2), change=SetbackChange.LEARNED
)
CONFIRMED = NightSetbackState(window=_window(time(2, 55), 3))
WIDENED = NightSetbackState(window=_window(time(2, 17), 4))


def _issues(hass) -> set[str]:
    return {
        issue_id for domain, issue_id in ir.async_get(hass).issues if domain == DOMAIN
    }


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (NOTHING_LEARNED, LEARNED),
        (LEARNED, CONFIRMED),
        (CONFIRMED, WIDENED),
        (WIDENED, WIDENED),
    ],
    ids=["learned", "confirmed", "widened", "first_cycle_after_a_restart"],
)
async def test_a_night_setback_raises_no_repair_issue(
    hass, before: NightSetbackState, after: NightSetbackState
):
    bt = _configured_bt(hass)

    sync_anomaly_repairs_and_actions(
        bt,
        make_snapshot(),
        make_state(anomaly_detection=True, night_setback=before),
        make_state(anomaly_detection=True, night_setback=after),
    )

    assert _issues(hass) == set()


@pytest.mark.parametrize(
    ("explained", "raised"),
    [
        (True, set()),
        (False, {entry_issue_id(DEFAULT_CONFIG_ENTRY_ID, "heating_supply_failure")}),
    ],
    ids=["inside_the_night_setback", "outside_of_it"],
)
async def test_only_an_outage_the_window_does_not_explain_is_a_failure(
    hass, explained: bool, raised: set[str]
):
    bt = _configured_bt(hass)
    outage = NightSetbackState(
        window=LEARNED.window,
        active_episode_start=datetime(2026, 12, 3, 3, 0, tzinfo=BERLIN),
        explained=explained,
    )

    sync_anomaly_repairs_and_actions(
        bt,
        make_snapshot(),
        make_state(anomaly_detection=True, night_setback=CONFIRMED),
        make_state(anomaly_detection=True, anomaly=NO_HEAT, night_setback=outage),
    )

    assert _issues(hass) == raised
