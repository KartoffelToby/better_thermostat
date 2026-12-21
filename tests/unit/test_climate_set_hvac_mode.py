"""Branch coverage for BetterThermostat.async_set_hvac_mode.

Pins the supported-mode handling, the rejection of unsupported modes, and the
maintenance defer that must not enqueue a control action mid-exercise.
"""

from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.core import Context, State
from homeassistant.exceptions import ServiceValidationError
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.trv import Trv, UnreadReport
from tests.factories import ThermostatStandIn, trv_record

_CLIMATE = "custom_components.better_thermostat.climate"


@pytest.fixture
def bt():
    """Minimal BetterThermostat mock for setting the HVAC mode."""
    mock = ThermostatStandIn()
    mock.device_name = "Test BT"
    mock.bt_hvac_mode = HVACMode.HEAT
    mock.hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    mock.in_maintenance = False
    mock._control_needed_after_maintenance = False
    mock.clock = FakeClock()
    mock.real_trvs = dict[str, Trv]()
    mock.async_write_ha_state = MagicMock()
    mock.control_queue_task = MagicMock()
    return mock


def _identity_mode():
    """get_hvac_bt_mode stand-in: return the requested mode unchanged."""
    return MagicMock(side_effect=lambda _self, mode: mode)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "held"),
    [
        (HVACMode.HEAT, HVACMode.HEAT),
        (HVACMode.HEAT_COOL, HVACMode.HEAT),
        (HVACMode.OFF, HVACMode.OFF),
    ],
)
async def test_supported_mode_is_applied_and_queued(bt, mode, held):
    """A supported mode is stored as the room's intent, and control is queued.

    Both spellings of "on" are held as HEAT.
    """
    await BetterThermostat.async_set_hvac_mode(bt, mode)
    assert bt.bt_hvac_mode == held
    bt.async_write_ha_state.assert_called_once()
    bt.control_queue_task.put_nowait.assert_called_once_with(bt)


@pytest.mark.asyncio
async def test_unsupported_mode_is_rejected(bt):
    """An unsupported mode raises to the service caller and changes nothing.

    No state write, no control cycle.
    """
    with patch(f"{_CLIMATE}.get_hvac_bt_mode", _identity_mode()) as mapper:
        with pytest.raises(ServiceValidationError):
            await BetterThermostat.async_set_hvac_mode(bt, HVACMode.COOL)
    assert bt.bt_hvac_mode == HVACMode.HEAT  # unchanged
    mapper.assert_not_called()
    bt.async_write_ha_state.assert_not_called()
    bt.control_queue_task.put_nowait.assert_not_called()


@pytest.mark.asyncio
async def test_maintenance_defers_control(bt):
    """During maintenance the control queue is not touched; a flag is set instead."""
    bt.in_maintenance = True
    with patch(f"{_CLIMATE}.get_hvac_bt_mode", _identity_mode()):
        await BetterThermostat.async_set_hvac_mode(bt, HVACMode.HEAT)
    assert bt._control_needed_after_maintenance is True
    bt.control_queue_task.put_nowait.assert_not_called()


@pytest.mark.asyncio
async def test_the_call_deferred_by_maintenance_is_the_next_cycles_cause(bt):
    """The cycle after maintenance writes under the call it answers."""
    bt.in_maintenance = True
    call = Context(user_id="a-user")
    with (
        patch(f"{_CLIMATE}.get_hvac_bt_mode", _identity_mode()),
        patch(f"{_CLIMATE}.call_context", return_value=call),
    ):
        await BetterThermostat.async_set_hvac_mode(bt, HVACMode.HEAT)
    assert bt.command_contexts.open().parent_id == call.id


@pytest.mark.asyncio
async def test_a_mode_change_is_stamped_as_a_user_change(bt):
    """Switching the mode marks the moment as the user's change of the room."""
    bt.clock = FakeClock(monotonic_value=123.0)
    with patch(f"{_CLIMATE}.get_hvac_bt_mode", _identity_mode()):
        await BetterThermostat.async_set_hvac_mode(bt, HVACMode.HEAT)
    assert bt.last_user_change_monotonic == 123.0


@pytest.mark.asyncio
async def test_mode_change_discards_held_trv_reports(bt):
    """A mode command discards held reports from controlled TRVs."""
    controlled = trv_record(
        entity_id="climate.controlled",
        unread_report=UnreadReport(
            state_before=State(
                "climate.controlled", HVACMode.HEAT, {"temperature": 21.0}
            ),
            hvac_mode_before=HVACMode.HEAT,
        ),
        held_turn=(
            State("climate.controlled", HVACMode.HEAT, {"temperature": 21.0}),
            State("climate.controlled", HVACMode.HEAT, {"temperature": 22.0}),
        ),
        switched_on_during_cycle=True,
    )
    released_report = UnreadReport(
        state_before=State("climate.released", HVACMode.HEAT, {"temperature": 21.0}),
        hvac_mode_before=HVACMode.HEAT,
    )
    released = trv_record(
        entity_id="climate.released",
        unread_report=released_report,
        switched_on_during_cycle=True,
    )
    bt.real_trvs = {"climate.controlled": controlled, "climate.released": released}
    bt.released_trvs = {"climate.released"}

    with patch(f"{_CLIMATE}.get_hvac_bt_mode", _identity_mode()):
        await BetterThermostat.async_set_hvac_mode(bt, HVACMode.OFF)

    assert controlled.unread_report is None
    assert controlled.held_turn is None
    assert controlled.switched_on_during_cycle is False
    assert released.unread_report is released_report
    assert released.switched_on_during_cycle is True
