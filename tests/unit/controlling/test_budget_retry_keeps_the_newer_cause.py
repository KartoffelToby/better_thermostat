"""A pending budget retry keeps the newer of two causes.

A room's cycle covers every TRV. A cycle that answers an older call can
defer the write of a TRV whose pending retry already answers a newer call,
because another TRV's retry of the older call started it. The deferred
write is the newer call's, so the retry keeps that call whichever timer
stays.
"""

from unittest.mock import AsyncMock, patch

from homeassistant.core import Context
from homeassistant.util.ulid import ulid
import pytest

from custom_components.better_thermostat.utils.controlling import _schedule_budget_retry
from tests.factories import ThermostatStandIn

from .test_retry_answers_the_cycles_cause import _room_in_a_cycle_answering

_CTRL = "custom_components.better_thermostat.utils.controlling"
_TRV = "climate.trv1"


def _call_made_at(timestamp: float) -> Context:
    """Return a user's call whose context was created at ``timestamp``."""
    return Context(user_id="a-user", id=ulid(timestamp))


def _a_cycle_answers(bt: ThermostatStandIn, call: Context) -> None:
    bt.command_contexts.note_origin(call)
    bt.context = bt.command_contexts.open()


@pytest.mark.asyncio
async def test_an_older_cause_does_not_take_over_a_retry_that_covers_its_cycle():
    """A retry due first keeps the newer call when an older call's cycle defers again."""
    older = _call_made_at(1_000.0)
    newer = _call_made_at(2_000.0)
    bt = _room_in_a_cycle_answering(newer)

    with patch(f"{_CTRL}.wait_for_ha_timer", AsyncMock()):
        _schedule_budget_retry(bt, _TRV, 5.0)
        _a_cycle_answers(bt, older)
        _schedule_budget_retry(bt, _TRV, 5.0)
        retry = bt.real_trvs[_TRV].budget_retry
        assert retry is not None
        assert retry.origin is newer
        await retry.task

    assert bt.command_contexts.open().parent_id == newer.id


@pytest.mark.asyncio
async def test_an_older_cause_does_not_take_over_the_retry_that_replaces_a_later_one():
    """An earlier timer replaces the later one and still answers the newer call."""
    older = _call_made_at(1_000.0)
    newer = _call_made_at(2_000.0)
    bt = _room_in_a_cycle_answering(newer)

    with patch(f"{_CTRL}.wait_for_ha_timer", AsyncMock()):
        _schedule_budget_retry(bt, _TRV, 50.0)
        later_due = bt.real_trvs[_TRV].budget_retry
        assert later_due is not None
        _a_cycle_answers(bt, older)
        _schedule_budget_retry(bt, _TRV, 5.0)
        retry = bt.real_trvs[_TRV].budget_retry
        assert retry is not None
        assert retry.due_at < later_due.due_at
        assert retry.origin is newer
        await retry.task

    assert bt.command_contexts.open().parent_id == newer.id


@pytest.mark.asyncio
async def test_a_newer_cause_takes_over_the_retry_that_replaces_a_later_one():
    """The replacing retry answers the call of the cycle that asked for it when that is newer."""
    older = _call_made_at(1_000.0)
    newer = _call_made_at(2_000.0)
    bt = _room_in_a_cycle_answering(older)

    with patch(f"{_CTRL}.wait_for_ha_timer", AsyncMock()):
        _schedule_budget_retry(bt, _TRV, 50.0)
        _a_cycle_answers(bt, newer)
        _schedule_budget_retry(bt, _TRV, 5.0)
        retry = bt.real_trvs[_TRV].budget_retry
        assert retry is not None
        assert retry.origin is newer
        await retry.task

    assert bt.command_contexts.open().parent_id == newer.id
