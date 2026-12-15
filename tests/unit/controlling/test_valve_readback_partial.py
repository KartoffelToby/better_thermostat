"""A valve write counts as held only when every number it set reports it.

A TRVZB writes its heating and its idle opening. A write that failed on
one of them leaves the device short of the position, so a matching report
of the other number alone is no proof the valve holds it: the run of
refused writes and the outage of the channel stay on record until both
numbers report the position.
"""

from datetime import UTC, datetime

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.adapters.delegate import (
    VALVE_WRITE_PATHS,
    WriteOutage,
)
from custom_components.better_thermostat.model_fixes.types import ValveReading
from custom_components.better_thermostat.utils.controlling import (
    ValveReadback,
    _valve_readback,
)
from tests.unit.test_reconciler import TestValveReadback as _ReadbackRoom

OPENING = "number.valve_opening_degree"
CLOSING = "number.valve_closing_degree"
TRV = "climate.trv"
OVERRIDE = VALVE_WRITE_PATHS["override"]


def _outage() -> WriteOutage:
    return WriteOutage(since=datetime(2026, 1, 1, tzinfo=UTC), reported_at=0.0)


def _room(closing: State | None):
    """A TRV whose quirk wrote 50 % to both numbers; the opening reports it."""
    readings = [ValveReading(State(OPENING, "50"), 50.0), ValveReading(closing, 50.0)]
    return _ReadbackRoom()._bt({}, method="override", readings=readings)


@pytest.mark.parametrize(
    "closing",
    [
        pytest.param(State(CLOSING, STATE_UNAVAILABLE), id="unavailable"),
        pytest.param(None, id="no-state"),
        pytest.param(State(CLOSING, "50", {"min": 50, "max": 50}), id="no-range"),
    ],
)
def test_a_number_that_cannot_be_read_leaves_the_write_unreadable(closing):
    """One number matching does not stand in for a number that reports nothing."""
    bt = _room(closing)

    assert _valve_readback(bt, bt.real_trvs[TRV], 50) is ValveReadback.UNREADABLE


def test_every_number_reporting_the_position_holds_it():
    """A full match is still a held position."""
    bt = _room(State(CLOSING, "50"))

    assert _valve_readback(bt, bt.real_trvs[TRV], 50) is ValveReadback.HOLDS


@pytest.mark.asyncio
async def test_a_partial_readback_keeps_the_refusals_and_the_outage_on_record():
    """A cycle that repeats the position ends neither record on one number's word."""
    bt = _room(State(CLOSING, STATE_UNAVAILABLE))
    trv = bt.real_trvs[TRV]
    trv.refused_valve_writes = 2
    outage = _outage()
    trv.unreachable_write_channels = {OVERRIDE: outage}

    wrote = await _ReadbackRoom()._cycle_writes(bt)

    assert wrote is False
    assert trv.refused_valve_writes == 2
    assert trv.unreachable_write_channels == {OVERRIDE: outage}


@pytest.mark.asyncio
async def test_a_full_readback_ends_the_refusals_and_the_outage():
    """Both numbers reporting the position end both records without a write."""
    bt = _room(State(CLOSING, "50"))
    trv = bt.real_trvs[TRV]
    trv.refused_valve_writes = 2
    trv.unreachable_write_channels = {OVERRIDE: _outage()}

    wrote = await _ReadbackRoom()._cycle_writes(bt)

    assert wrote is False
    assert trv.refused_valve_writes == 0
    assert OVERRIDE not in trv.unreachable_write_channels
