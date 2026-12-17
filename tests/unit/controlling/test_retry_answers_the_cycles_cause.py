"""A retried cycle writes under the cause of the cycle it retries.

Home Assistant's logbook finds the user behind a write through the parent of
the write's context, one step up. A cycle's own context names its cause as
that parent. A retry that named the cycle's context instead would put the
cause two steps up, and the write that finally reaches the device would no
longer lead back to the user who asked for it.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.core import Context
import pytest

from custom_components.better_thermostat.utils.command_context import CommandContexts
from custom_components.better_thermostat.utils.controlling import (
    _pace_failed_cycle,
    _schedule_budget_retry,
)
from tests.factories import ThermostatStandIn, trv_record

_CTRL = "custom_components.better_thermostat.utils.controlling"
_TRV = "climate.trv1"


def _room_in_a_cycle_answering(call: Context | None) -> ThermostatStandIn:
    """Build a room whose running cycle answers ``call``."""
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.hass = MagicMock()
    bt.real_trvs = {_TRV: trv_record(entity_id=_TRV)}
    bt.control_queue_task = MagicMock()
    bt.control_queue_task.empty.return_value = True
    bt.heat_target_temperature = 21.0
    bt.cool_target_temperature = None
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.command_contexts.note_origin(call)
    bt.context = bt.command_contexts.open()
    return bt


class TestTheCauseAContextAnswers:
    def test_the_open_cycles_context_answers_the_cause_it_was_derived_from(self):
        contexts = CommandContexts()
        call = Context(user_id="a-user")
        contexts.note_origin(call)

        cycle = contexts.open()

        assert contexts.cause_of(cycle) is call

    def test_the_context_of_a_cycle_nothing_asked_for_answers_no_cause(self):
        contexts = CommandContexts()

        cycle = contexts.open()

        assert contexts.cause_of(cycle) is None

    def test_the_context_of_a_write_between_cycles_answers_no_cause(self):
        contexts = CommandContexts()
        contexts.note_origin(Context(user_id="a-user"))
        contexts.open()

        between = contexts.open_unrelated()

        assert contexts.cause_of(between) is None

    def test_the_context_of_an_earlier_cycle_answers_no_cause_any_more(self):
        contexts = CommandContexts()
        contexts.note_origin(Context(user_id="a-user"))
        earlier = contexts.open()

        contexts.open()

        assert contexts.cause_of(earlier) is None

    def test_a_context_better_thermostat_did_not_open_is_a_cause_itself(self):
        call = Context(user_id="a-user")

        assert CommandContexts().cause_of(call) is call


@pytest.mark.asyncio
async def test_a_budget_retry_writes_under_the_call_the_deferred_cycle_answered():
    """The write the budget deferred still names the user's call as its parent."""
    call = Context(user_id="a-user")
    bt = _room_in_a_cycle_answering(call)

    with patch(f"{_CTRL}.wait_for_ha_timer", AsyncMock()):
        _schedule_budget_retry(bt, _TRV, 5.0)
        retry = bt.real_trvs[_TRV].budget_retry
        assert retry is not None
        await retry.task

    bt.control_queue_task.put_nowait.assert_called_once()
    assert bt.command_contexts.open().parent_id == call.id


@pytest.mark.asyncio
async def test_a_later_cycle_without_a_cause_leaves_the_retry_its_call():
    """A tick that is deferred too does not take the call from the pending retry."""
    call = Context(user_id="a-user")
    bt = _room_in_a_cycle_answering(call)

    with patch(f"{_CTRL}.wait_for_ha_timer", AsyncMock()):
        _schedule_budget_retry(bt, _TRV, 5.0)
        bt.context = bt.command_contexts.open()
        _schedule_budget_retry(bt, _TRV, 5.0)
        retry = bt.real_trvs[_TRV].budget_retry
        assert retry is not None
        await retry.task

    assert bt.command_contexts.open().parent_id == call.id


@pytest.mark.asyncio
async def test_a_failed_cycles_retry_writes_under_the_call_the_cycle_answered():
    """The retry of a refused write still names the user's call as its parent."""
    call = Context(user_id="a-user")
    bt = _room_in_a_cycle_answering(call)

    with patch(f"{_CTRL}.wait_for_ha_timer", AsyncMock()):
        run = _pace_failed_cycle(
            bt, None, [(_TRV, RuntimeError("refused"))], [_TRV], None, True
        )
        assert run is not None
        await run.retry

    bt.control_queue_task.put_nowait.assert_called_once()
    assert bt.command_contexts.open().parent_id == call.id
