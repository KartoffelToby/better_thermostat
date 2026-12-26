"""The 60 minutes before the setback window belong to the night setback too.

A boiler does not stop to the minute. In a measured room the outage began 7
minutes before the learned window and read `failure` until the window
started, so the room reported a heating supply failure for 10 minutes. An
outage that begins at most 60 minutes before the window is explained from its
first moment; one that begins earlier is never explained.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from homeassistant.helpers import issue_registry as ir
from hypothesis import given, settings, strategies as st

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
MINUTE = timedelta(minutes=1)
FAILURE = HeatSupply.FAILURE
NIGHT_SETBACK = HeatSupply.NIGHT_SETBACK


def _at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=BERLIN)


def _learned(start: time, end: time) -> NightSetbackState:
    return NightSetbackState(
        window=SetbackWindow(start=start, end=end, last_confirmed=_at(2, 7, 0))
    )


def _outage(
    region: NightSetbackState, readings: list[datetime]
) -> list[NightSetbackState]:
    """Return the region after each reading of an outage that starts at the first."""
    states = []
    for now in readings:
        region = step(region, now=now, supply_missing=True)
        states.append(region)
    return states


def _supplies(states: list[NightSetbackState]) -> list[HeatSupply]:
    return [heat_supply(state, supply_missing=True) for state in states]


FROM_2_55_TO_6_32 = _learned(time(2, 55), time(6, 32))


def test_an_outage_7_minutes_before_the_window_is_explained_from_its_first_moment():
    readings = [_at(4, 2, 48), _at(4, 2, 54), _at(4, 2, 55), _at(4, 6, 0)]

    assert _supplies(_outage(FROM_2_55_TO_6_32, readings)) == [NIGHT_SETBACK] * 4


def test_the_60_minutes_before_the_window_are_the_limit():
    on_the_limit = [_at(4, 1, 55), _at(4, 2, 30), _at(4, 3, 0)]
    one_minute_earlier = [_at(4, 1, 54), *on_the_limit, _at(4, 6, 40), _at(4, 8, 0)]

    assert _supplies(_outage(FROM_2_55_TO_6_32, on_the_limit)) == [NIGHT_SETBACK] * 3
    assert _supplies(_outage(FROM_2_55_TO_6_32, one_minute_earlier)) == [FAILURE] * 6


def test_an_explained_outage_becomes_a_failure_60_minutes_after_the_window():
    readings = [_at(4, 2, 30), _at(4, 7, 31), _at(4, 7, 32), _at(4, 12, 0)]

    assert _supplies(_outage(FROM_2_55_TO_6_32, readings)) == [
        NIGHT_SETBACK,
        NIGHT_SETBACK,
        FAILURE,
        FAILURE,
    ]


@settings(max_examples=200, deadline=None)
@given(
    window_start=st.integers(min_value=0, max_value=59),
    window_minutes=st.integers(min_value=30, max_value=720),
    lead=st.integers(min_value=0, max_value=600),
    later=st.lists(st.integers(min_value=0, max_value=1300), max_size=8),
)
def test_a_window_shortly_after_midnight_explains_an_outage_of_the_evening_before(
    window_start: int, window_minutes: int, lead: int, later: list[int]
) -> None:
    """The lead decides alone, on whichever side of midnight the outage begins."""
    starts = _at(4, 0, 0) + window_start * MINUTE
    ends = starts + window_minutes * MINUTE
    outage = starts - lead * MINUTE
    readings = [outage, *(outage + minutes * MINUTE for minutes in sorted(later))]

    supplies = _supplies(_outage(_learned(starts.time(), ends.time()), readings))

    assert supplies == [
        NIGHT_SETBACK if lead <= 60 and now < ends + 60 * MINUTE else FAILURE
        for now in readings
    ]


async def test_an_outage_just_before_the_window_raises_no_failure_issue(hass):
    bt = _configured_bt(hass)
    no_heat = AnomalyState(
        no_heat_delivery=FaultSlot(phase=FaultPhase.ACTIVE, since=0.0, active_since=0.0)
    )
    before = make_state(anomaly_detection=True, night_setback=FROM_2_55_TO_6_32)
    states = [
        make_state(anomaly_detection=True, anomaly=no_heat, night_setback=region)
        for region in _outage(
            FROM_2_55_TO_6_32, [_at(4, 2, 48), _at(4, 2, 55), _at(4, 6, 0)]
        )
    ]
    issue_id = entry_issue_id(DEFAULT_CONFIG_ENTRY_ID, "heating_supply_failure")

    raised = []
    with patch(
        "custom_components.better_thermostat.utils.anomaly_repairs.async_fire_logbook_entry",
        new_callable=AsyncMock,
    ) as logbook:
        for pre, post in zip([before, *states], states, strict=False):
            sync_anomaly_repairs_and_actions(bt, make_snapshot(), pre, post)
            await hass.async_block_till_done()
            raised.append(
                ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
            )

    assert raised == [False, False, False]
    logbook.assert_not_called()
