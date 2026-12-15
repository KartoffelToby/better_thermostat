"""A turn a control cycle held off does not retire a withdrawn mode command.

The end of a cycle reads a turn the cycle held off from the state the
device reported at the time, which is older than anything the cycle sent.
A dual-role device that was in COOL when it was turned can have left COOL
since, and the cycle's cooling command then withdrew the mode it left. The
turn's COOL is no report of that command taken, so the withdrawn mode
stays on record.
"""

from unittest.mock import patch

from homeassistant.components.climate.const import HVACMode
import pytest

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.events.trv import trigger_trv_change
from custom_components.better_thermostat.trv import WithdrawnHvacMode
from tests.unit.test_trv_events import ENTITY_ID, _make_event, _make_state, mock_bt  # noqa: F401

_EVENTS = "custom_components.better_thermostat.events.trv"


@pytest.mark.asyncio
async def test_a_held_turn_made_in_cool_leaves_the_withdrawn_off_on_record(mock_bt):  # noqa: F811
    """The record the cycle wrote after the turn outlives the reading of the turn."""
    mock_bt.clock = FakeClock()
    trv = mock_bt.real_trvs[ENTITY_ID]
    trv.hvac_mode = HVACMode.OFF
    trv.last_hvac_mode = HVACMode.COOL
    withdrawn = WithdrawnHvacMode(mode=HVACMode.OFF, until=360.0)
    trv.withdrawn_hvac_mode = withdrawn
    turned_from = _make_state("cool", {"temperature": 24.0})
    turned_to = _make_state("cool", {"temperature": 23.0})
    mock_bt.hass.states.get.return_value = _make_state("off", {"temperature": 23.0})

    with (
        patch(f"{_EVENTS}.cooling_owns_dual_role_device", return_value=True),
        patch(f"{_EVENTS}.request_control_cycle"),
    ):
        await trigger_trv_change(
            mock_bt,
            _make_event(mock_bt, new_state=turned_to, old_state=turned_from),
            mode_settled=True,
            request_cycle=False,
            prior_hvac_mode=HVACMode.COOL,
            earlier_turn=True,
            handovers=trv.handovers,
        )

    assert trv.withdrawn_hvac_mode is withdrawn
