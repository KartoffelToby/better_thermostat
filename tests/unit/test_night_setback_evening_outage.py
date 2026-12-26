"""An outage that began long before the setback window stays a failure through it.

Measured on the review's probe: with a window of 02:55 to 06:32 an outage from
20:00 read `failure` at 20:00, `night_setback` at 03:00 and `failure` again at
07:40, and the heating supply failure was withdrawn at 02:55 and raised again
at 07:33. An episode counts as explained only when it began inside the window
or at most 60 minutes before its start.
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
    HeatSupply,
    NightSetbackState,
    SetbackWindow,
    heat_supply,
    step,
)
from custom_components.better_thermostat.utils.anomaly_repairs import (
    sync_anomaly_repairs_and_actions,
)
from custom_components.better_thermostat.utils.const import DOMAIN
from custom_components.better_thermostat.utils.helpers import entry_issue_id
from tests.factories import DEFAULT_CONFIG_ENTRY_ID, make_snapshot, make_state
from tests.unit.test_anomaly_repairs import _configured_bt

BERLIN = ZoneInfo("Europe/Berlin")
LEARNED = NightSetbackState(
    window=SetbackWindow(
        start=time(2, 55),
        end=time(6, 32),
        last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
    )
)
SUPPLY_ISSUE_ID = entry_issue_id(DEFAULT_CONFIG_ENTRY_ID, "heating_supply_failure")
NO_HEAT = AnomalyState(
    no_heat_delivery=FaultSlot(phase=FaultPhase.ACTIVE, since=0.0, active_since=0.0)
)


def _at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=BERLIN)


def _outage(start: datetime, readings: list[datetime]) -> list[NightSetbackState]:
    """Step the region through one outage and return it after each reading."""
    region = step(LEARNED, now=start, supply_missing=True)
    states = []
    for now in readings:
        region = step(region, now=now, supply_missing=True)
        states.append(region)
    return states


def _supply(region: NightSetbackState) -> HeatSupply:
    return heat_supply(region, supply_missing=True)


def test_an_outage_from_20_00_reads_failure_through_the_window():
    readings = [_at(3, 20, 30), _at(4, 2, 55), _at(4, 3, 0), _at(4, 6, 0)]

    states = _outage(_at(3, 20, 0), readings)

    assert [_supply(region) for region in states] == [HeatSupply.FAILURE] * 4


def test_an_outage_that_began_60_minutes_before_the_window_is_explained_in_it():
    at_three = _at(4, 3, 0)

    on_the_limit = _outage(_at(4, 1, 55), [at_three])[-1]
    one_minute_earlier = _outage(_at(4, 1, 54), [at_three])[-1]

    assert _supply(on_the_limit) is HeatSupply.NIGHT_SETBACK
    assert _supply(one_minute_earlier) is HeatSupply.FAILURE


async def test_an_outage_from_20_00_keeps_the_heating_supply_failure_raised(hass):
    bt = _configured_bt(hass)
    before = make_state(anomaly_detection=True, night_setback=LEARNED)
    readings = [_at(3, 20, 0), _at(4, 2, 55), _at(4, 3, 0), _at(4, 6, 0)]
    states = [
        make_state(anomaly_detection=True, anomaly=NO_HEAT, night_setback=region)
        for region in _outage(_at(3, 20, 0), readings)
    ]

    open_after_each_cycle = []
    with patch(
        "custom_components.better_thermostat.utils.anomaly_repairs.async_fire_logbook_entry",
        new_callable=AsyncMock,
    ):
        for pre, post in zip([before, *states], states, strict=False):
            sync_anomaly_repairs_and_actions(bt, make_snapshot(), pre, post)
            await hass.async_block_till_done()
            open_after_each_cycle.append(
                ir.async_get(hass).async_get_issue(DOMAIN, SUPPLY_ISSUE_ID) is not None
            )

    assert open_after_each_cycle == [True, True, True, True]
