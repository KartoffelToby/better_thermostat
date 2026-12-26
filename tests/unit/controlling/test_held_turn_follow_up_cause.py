"""The cycle a held turn asks for answers the turn, whatever was reported after it.

A setpoint turned while a control cycle runs is read when the cycle ends.
The target it moves is attributed to the report the turn came in. The cycle
that then brings the devices onto that target is the turn's doing as well,
so it names the same report as its cause.
"""

from unittest.mock import MagicMock, patch

from homeassistant.core import Context, State
import pytest

from custom_components.better_thermostat.events.trv import trigger_trv_change
from custom_components.better_thermostat.utils.controlling import (
    read_reports_held_during_cycle,
)

from . import test_trv_mode_cache_refresh as held

ENTITY_ID = held.ENTITY_ID
_CTRL = held._CTRL
reported_states = held.reported_states
thermostat = held.thermostat


def _report(setpoint: float, context: Context, internal: float = 18.0) -> State:
    return State(
        ENTITY_ID,
        "heat",
        attributes={
            "current_temperature": internal,
            "temperature": setpoint,
            "hvac_modes": held.OFFERED_MODES,
        },
        context=context,
    )


async def _held(thermostat, reported_states, report: State) -> None:
    """Let the TRV send ``report`` while a control cycle holds the handler off."""
    event = MagicMock()
    event.data = {
        "old_state": reported_states[ENTITY_ID],
        "new_state": report,
        "entity_id": ENTITY_ID,
    }
    event.context = report.context
    reported_states[ENTITY_ID] = report
    await trigger_trv_change(thermostat, event)


@pytest.mark.asyncio
async def test_a_report_repeating_the_turn_leaves_the_follow_up_to_the_turn(
    thermostat, reported_states
):
    """A later report that changes nothing does not take the cycle from the turn."""
    turn = Context(parent_id="the-automation")
    thermostat.control_queue_task = MagicMock()
    thermostat.ignore_states = True
    await _held(thermostat, reported_states, _report(23.0, turn))
    await _held(thermostat, reported_states, _report(23.0, Context()))
    thermostat.ignore_states = False

    with patch(f"{_CTRL}.request_control_cycle") as request:
        await read_reports_held_during_cycle(thermostat)

    assert thermostat.heat_target_temperature == 23.0
    request.assert_called_once_with(thermostat, origin=turn)


@pytest.mark.asyncio
async def test_a_later_turn_is_the_cause_of_the_follow_up(thermostat, reported_states):
    """The cycle answers the turn the device holds, not one turned over since."""
    later_turn = Context(parent_id="another-automation")
    thermostat.control_queue_task = MagicMock()
    thermostat.ignore_states = True
    await _held(thermostat, reported_states, _report(23.0, Context()))
    await _held(thermostat, reported_states, _report(24.0, later_turn))
    thermostat.ignore_states = False

    with patch(f"{_CTRL}.request_control_cycle") as request:
        await read_reports_held_during_cycle(thermostat)

    assert thermostat.heat_target_temperature == 24.0
    request.assert_called_once_with(thermostat, origin=later_turn)


@pytest.mark.asyncio
async def test_a_turn_under_the_cycles_context_names_no_cause(
    thermostat, reported_states
):
    """A turn reported under the cycle's own context is the device's doing."""
    thermostat.command_contexts.note_origin(Context(user_id="a-user"))
    cycle = thermostat.command_contexts.open()
    thermostat.control_queue_task = MagicMock()
    thermostat.ignore_states = True
    await _held(thermostat, reported_states, _report(23.0, cycle))
    thermostat.ignore_states = False

    with patch(f"{_CTRL}.request_control_cycle") as request:
        await read_reports_held_during_cycle(thermostat)

    assert thermostat.heat_target_temperature == 23.0
    request.assert_called_once_with(thermostat, origin=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("own_context", [True, False], ids=["own", "foreign"])
async def test_a_turn_the_lock_keeps_out_names_only_a_foreign_cause(
    thermostat, reported_states, own_context
):
    """The cycle turning a locked TRV back names no cause of BT's own write."""
    thermostat.command_contexts.note_origin(Context(user_id="a-user"))
    cycle = thermostat.command_contexts.open()
    reported_under = cycle if own_context else Context(parent_id="the-automation")
    trv = thermostat.real_trvs[ENTITY_ID]
    trv.advanced["child_lock"] = True
    trv.commanded_setpoint = 19.0
    thermostat.control_queue_task = MagicMock()
    thermostat.ignore_states = True
    await _held(thermostat, reported_states, _report(23.0, reported_under))
    thermostat.ignore_states = False

    with patch(f"{_CTRL}.request_control_cycle") as request:
        await read_reports_held_during_cycle(thermostat)

    assert thermostat.heat_target_temperature == 19.0
    request.assert_called_once_with(
        thermostat, origin=None if own_context else reported_under
    )
