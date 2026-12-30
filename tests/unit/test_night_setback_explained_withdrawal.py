"""An episode the night setback comes to explain withdraws the issue quietly.

The heating supply failure raised for the episode goes, because the learned
window explains it. The heat is still missing, so the logbook gets no
"resolved" entry. An episode that ends writes one, as before.
"""

from __future__ import annotations

from datetime import datetime, time
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from homeassistant.helpers import issue_registry as ir

from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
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
WINDOW = SetbackWindow(
    start=time(2, 55),
    end=time(6, 32),
    last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
)
EPISODE_START = datetime(2026, 12, 3, 2, 30, tzinfo=BERLIN)
NO_HEAT = AnomalyState(
    no_heat_delivery=FaultSlot(phase=FaultPhase.ACTIVE, since=0.0, active_since=0.0)
)
SUPPLY_ISSUE_ID = entry_issue_id(DEFAULT_CONFIG_ENTRY_ID, "heating_supply_failure")
FAILURE = make_state(
    anomaly_detection=True,
    anomaly=NO_HEAT,
    night_setback=NightSetbackState(
        window=WINDOW, active_episode_start=EPISODE_START, explained=False
    ),
)
EXPLAINED = make_state(
    anomaly_detection=True,
    anomaly=NO_HEAT,
    night_setback=NightSetbackState(
        window=WINDOW, active_episode_start=EPISODE_START, explained=True
    ),
)
ENDED = make_state(
    anomaly_detection=True, night_setback=NightSetbackState(window=WINDOW)
)


async def _logbook_keys(hass, pre, post) -> list[str]:
    bt = _configured_bt(hass)
    with patch(
        "custom_components.better_thermostat.utils.anomaly_repairs.async_fire_logbook_entry",
        new_callable=AsyncMock,
    ) as logbook:
        sync_anomaly_repairs_and_actions(bt, make_snapshot(), make_state(), pre)
        sync_anomaly_repairs_and_actions(bt, make_snapshot(), pre, post)
        await hass.async_block_till_done()
    return [call.args[1] for call in logbook.call_args_list]


async def test_an_episode_that_becomes_explained_withdraws_the_issue_without_resolved(
    hass,
):
    keys = await _logbook_keys(hass, FAILURE, EXPLAINED)

    assert ir.async_get(hass).async_get_issue(DOMAIN, SUPPLY_ISSUE_ID) is None
    assert keys == ["anomaly_heating_supply_failure"]


async def test_an_episode_that_ends_writes_the_resolved_entry(hass):
    keys = await _logbook_keys(hass, FAILURE, ENDED)

    assert ir.async_get(hass).async_get_issue(DOMAIN, SUPPLY_ISSUE_ID) is None
    assert keys == [
        "anomaly_heating_supply_failure",
        "anomaly_heating_supply_failure_resolved",
    ]
