"""Tests for events/trv.py – TRV event handlers and conversion helpers.

Covers guard clauses, internal temperature changes, HVAC action/valve caching,
mode synchronisation, target-temperature adoption, control-queue triggering,
and the convert_inbound_states / convert_outbound_states helpers.
"""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import replace
from datetime import datetime, timedelta
import logging
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, PropertyMock, patch

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import Context, State
from homeassistant.util import dt as dt_util
from homeassistant.util.async_ import create_eager_task
import pytest

from custom_components.better_thermostat.adapters import shelly
from custom_components.better_thermostat.adapters.delegate import (
    setpoint_on_device_grid,
)
from custom_components.better_thermostat.calibration import effective_room_temperature
from custom_components.better_thermostat.climate import (
    BetterThermostat,
    _heating_bounds,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import running_kernel_state
from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.events.trv import (
    _read_internal_temperature_later,
    convert_inbound_states,
    convert_outbound_states,
    reports_written_setpoint,
    trigger_trv_change,
)
from custom_components.better_thermostat.trv import Trv, UnreadReport, WithdrawnHvacMode
from custom_components.better_thermostat.utils import controlling
from custom_components.better_thermostat.utils.const import (
    CONF_HOMEMATICIP,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    WRITE_CONFIRM_TIMEOUT_S,
    TaskManager,
    check_target_temperature,
    read_reports_held_during_cycle,
)
from custom_components.better_thermostat.utils.entry_schema import TrvAdvanced
from custom_components.better_thermostat.utils.helpers import (
    CoolerSendCache,
    SentCommand,
    mode_remap,
)
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    release_device,
    trv_record,
)

ENTITY_ID = "climate.test_trv"
PEER_ID = "climate.test_trv_peer"

# A timer the reread armed: its delay in seconds and the callback it runs.
type _ArmedTimer = tuple[float, Callable[[datetime], object]]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _close_coro(coro, **kwargs):
    """Close a coroutine handed to the task manager instead of running it."""
    coro.close()
    return MagicMock()


@pytest.fixture
def mock_bt():
    """Create a mock BetterThermostat instance with sensible defaults."""
    bt = ThermostatStandIn()
    bt.kernel_state = running_kernel_state()
    bt.hass = MagicMock()
    # climate entities publish no unit attribute, so every temperature read off
    # a TRV state resolves through the system unit.
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.device_name = "Test Thermostat"
    # No model configured for the room, so detection asks the registry alone.
    bt.model = None
    bt.entity_id = "climate.test_thermostat"
    bt.available = True
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.hvac_mode = HVACMode.HEAT
    # A room without a cooler spells its heat demand HEAT; ``_bind_cooler_hvac_mode``
    # replaces this with HEAT_COOL for a room that has one.
    bt.map_on_hvac_mode = HVACMode.HEAT
    bt.heat_target_temperature = 19.0
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.cool_min_temperature = None
    bt.cool_max_temperature = None
    bt.cool_target_temperature = 25.0
    bt.bt_target_temperature_step = 0.5
    bt.room_temperature = 18.0
    bt.window_open = False
    bt.door_open = False
    bt.contact_open = False
    bt.tolerance = 0.3
    bt.startup_running = False
    bt.control_queue_task = MagicMock()
    # Background work the handler schedules is not run here.
    bt.task_manager = MagicMock(create_task=MagicMock(side_effect=_close_coro))
    bt.bt_update_lock = False
    bt.cooler_entity_id = None
    bt.ignore_states = False
    bt.context = MagicMock()  # unique context so != event.context
    bt.async_write_ha_state = MagicMock()
    bt._enforce_cool_above_heat = lambda **kwargs: (
        BetterThermostat._enforce_cool_above_heat(bt, **kwargs)
    )
    bt._clamp_inbound_heat_target = lambda v: (
        BetterThermostat._clamp_inbound_heat_target(bt, v)
    )

    bt.all_trvs = [{"advanced": {CONF_HOMEMATICIP: False}}]

    bt.real_trvs = {
        ENTITY_ID: trv_record(
            entity_id=ENTITY_ID,
            hvac_mode=HVACMode.HEAT,
            hvac_modes=[HVACMode.OFF, HVACMode.HEAT],
            min_temp=5.0,
            max_temp=30.0,
            current_temperature=18.0,
            commanded_setpoint=19.0,
            last_hvac_mode="heat",
            target_temperature_received=True,
            system_mode_received=True,
            calibration_received=True,
            calibration=None,
            last_calibration=0.0,
            ignore_trv_states=False,
            model="SomeModel",
            hvac_action=HVACAction.HEATING,
            valve_position=50,
            advanced={
                "calibration": CalibrationOutput.LOCAL_BASED,
                "calibration_mode": CalibrationMode.DEFAULT,
                "no_off_system_mode": False,
                "heat_auto_swapped": False,
                "child_lock": False,
            },
        )
    }
    return bt


def _set_control_mode(bt, mode):
    """Put the control-mode region of ``bt`` on ``mode``."""
    bt.kernel_state = replace(bt.kernel_state, control_mode=ControlModeState(mode=mode))


def _make_state(state_str="heat", attributes=None):
    """Build a minimal HA State object."""
    attrs = {"current_temperature": 18.0, "temperature": 19.0}
    if attributes is not None:
        attrs.update(attributes)
    return State(ENTITY_ID, state_str, attributes=attrs)


def _make_event(bt, new_state=None, old_state=None, entity_id=ENTITY_ID):
    """Build a mock event whose context differs from bt.context."""
    if old_state is None:
        old_state = _make_state()
    if new_state is None:
        new_state = _make_state()

    event = MagicMock()
    event.data = {
        "old_state": old_state,
        "new_state": new_state,
        "entity_id": entity_id,
    }
    event.context = MagicMock()  # differs from bt.context
    return event


@pytest.mark.parametrize("request_cycle", [True, False])
@pytest.mark.parametrize("devices_released", [True, False])
async def test_valve_only_temperature_report_preserves_room_settings(
    mock_bt, request_cycle, devices_released
):
    """Device temperature keeps BLU regulation current without adopting its settings."""
    trv = mock_bt.real_trvs[ENTITY_ID]
    trv.adapter = shelly
    trv.valve_position_entity = "number.test_trv_valve"
    trv.valve_position_writable = True
    trv.advanced["calibration"] = CalibrationOutput.DIRECT_VALVE_BASED
    mock_bt.devices_released = devices_released
    state = _make_state("off", {"current_temperature": 20.5, "temperature": 15.0})
    mock_bt.hass.states.get.return_value = state
    event = _make_event(mock_bt, new_state=state)
    with patch(
        "custom_components.better_thermostat.events.trv.request_control_cycle"
    ) as schedule:
        await trigger_trv_change(mock_bt, event, request_cycle=request_cycle)
    assert trv.current_temperature == 20.5
    assert trv.hvac_mode == HVACMode.OFF
    assert mock_bt.heat_target_temperature == 19.0
    assert mock_bt.bt_hvac_mode == HVACMode.HEAT
    if request_cycle and not devices_released:
        schedule.assert_called_once_with(mock_bt, origin=event.context)
    else:
        schedule.assert_not_called()


def _room_with_a_copying_peer(bt):
    """Give the room a peer BT writes 25.0 and this TRV a confirmed 22.0.

    Returns the peer's record, for the caller to move its write on.
    """
    _add_homematicip_peer(bt)
    peer = bt.real_trvs[PEER_ID]
    peer.commanded_setpoint = 25.0
    trv = bt.real_trvs[ENTITY_ID]
    trv.commanded_setpoint = 22.0
    trv.last_hvac_mode = "heat"
    trv.remember_setpoint_confirmed(22.0, trv.remember_setpoint_written(22.0))
    bt.hass.states.get.side_effect = None
    return peer


async def _report_setpoint(
    bt,
    old: dict[str, float | None],
    new: dict[str, float | None],
    *,
    under_bt_context: bool = False,
) -> None:
    """Hand the TRV handler one report of this TRV, in heat on both sides."""
    new_state = _make_state(attributes=new)
    bt.hass.states.get.return_value = new_state
    event = _make_event(bt, new_state=new_state, old_state=_make_state(attributes=old))
    if under_bt_context:
        event.context = bt.context
    with patch(
        "custom_components.better_thermostat.events.trv.convert_inbound_states",
        return_value=HVACMode.HEAT,
    ) as convert:
        await trigger_trv_change(bt, event)
    if under_bt_context:
        convert.assert_not_called()
    else:
        convert.assert_called_once_with(bt, ENTITY_ID, new_state)


def _add_homematicip_peer(bt):
    """Put a second, HomematicIP-flagged valve into the same room.

    Returns the state the peer reports, so a caller can route
    ``hass.states.get`` to the right state per entity.
    """
    peer = trv_record(
        entity_id=PEER_ID,
        hvac_mode=HVACMode.HEAT,
        hvac_modes=[HVACMode.OFF, HVACMode.HEAT],
        min_temp=5.0,
        max_temp=30.0,
        current_temperature=18.0,
        commanded_setpoint=19.0,
        last_hvac_mode="heat",
        target_temperature_received=True,
        system_mode_received=True,
        calibration_received=True,
        calibration=None,
        last_calibration=0.0,
        ignore_trv_states=False,
        model="SomeModel",
        hvac_action=HVACAction.HEATING,
        valve_position=50,
        advanced={
            "calibration": CalibrationOutput.LOCAL_BASED,
            "calibration_mode": CalibrationMode.DEFAULT,
            "no_off_system_mode": False,
            "heat_auto_swapped": False,
            "child_lock": False,
            CONF_HOMEMATICIP: True,
        },
    )
    bt.real_trvs[PEER_ID] = peer
    bt.all_trvs = [
        {"advanced": {CONF_HOMEMATICIP: False}},
        {"advanced": {CONF_HOMEMATICIP: True}},
    ]
    peer_state = State(
        PEER_ID, "heat", attributes={"current_temperature": 20.0, "temperature": 19.0}
    )

    def _state_for(entity_id):
        return (
            peer_state
            if entity_id == PEER_ID
            else _make_state(attributes={"current_temperature": 20.0})
        )

    bt.hass.states.get.side_effect = _state_for
    return peer_state


def _bind_cooler_hvac_mode(bt):
    """Let ``bt.hvac_mode`` follow the real property of a cooler setup.

    With a cooler configured the mode list carries HEAT_COOL in place of HEAT,
    so the property reports HEAT_COOL for a ``bt_hvac_mode`` of HEAT. That
    mapping decides whether the ordering check between the two targets applies,
    so a handler that changes ``bt_hvac_mode`` needs the derived value, not a
    fixed one.
    """
    bt._hvac_list = [HVACMode.OFF, HVACMode.HEAT_COOL]
    bt.map_on_hvac_mode = HVACMode.HEAT_COOL
    type(bt).hvac_mode = BetterThermostat.hvac_mode


# ---------------------------------------------------------------------------
# 1. Guard clauses
# ---------------------------------------------------------------------------


class TestTriggerTrvChangeGuards:
    """Guard-clause tests for trigger_trv_change()."""

    @pytest.mark.asyncio
    async def test_returns_early_during_startup(self, mock_bt):
        """Return early when startup is still running."""
        mock_bt.startup_running = True
        event = _make_event(mock_bt)
        await trigger_trv_change(mock_bt, event)
        mock_bt.async_write_ha_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_early_update_lock(self, mock_bt):
        """Return early when bt_update_lock is True."""
        mock_bt.bt_update_lock = True
        event = _make_event(mock_bt)
        await trigger_trv_change(mock_bt, event)
        mock_bt.async_write_ha_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_early_new_state_none(self, mock_bt):
        """Return early when new_state is None."""
        event = _make_event(mock_bt)
        event.data["new_state"] = None
        await trigger_trv_change(mock_bt, event)
        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_early_old_state_none(self, mock_bt):
        """Return early when old_state is None."""
        event = _make_event(mock_bt)
        event.data["old_state"] = None
        await trigger_trv_change(mock_bt, event)
        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_its_own_write_under_its_own_context(self, mock_bt):
        """A report under BT's context that carries BT's write is not read."""
        new_state = _make_state(attributes={"temperature": 19.0})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(
            mock_bt,
            new_state=new_state,
            old_state=_make_state(attributes={"temperature": 18.0}),
        )
        event.context = mock_bt.context
        await trigger_trv_change(mock_bt, event)
        mock_bt.async_write_ha_state.assert_not_called()
        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_superseded_setpoint_under_its_own_context_asks_for_the_command(
        self, mock_bt
    ):
        """A setpoint a confirmation replaced, reported under BT's context, is written over.

        The report is BT's own, so the room keeps its target, and the cycle
        it asks for writes the command back over the value.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.commanded_setpoint = 20.0
        trv.remember_setpoint_written(5.0)
        trv.remember_setpoint_written(20.0)
        trv.remember_setpoint_confirmed(
            20.0, trv.last_setpoint_write_id, superseded_until=60.0
        )
        new_state = _make_state(attributes={"temperature": 5.0})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(
            mock_bt,
            new_state=new_state,
            old_state=_make_state(attributes={"temperature": 20.0}),
        )
        event.context = mock_bt.context
        target = mock_bt.heat_target_temperature
        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await trigger_trv_change(mock_bt, event)
        assert mock_bt.heat_target_temperature == target
        request.assert_called_once_with(mock_bt)

    @pytest.mark.asyncio
    async def test_skips_its_own_write_confirmed_after_its_cycle_ended(self, mock_bt):
        """A report under an earlier cycle's context that carries BT's write is not read.

        A device confirms a write a few seconds after the cycle that sent it
        has ended, under that cycle's context, by which time BT's context has
        moved on.
        """
        earlier_cycle = mock_bt.command_contexts.open()
        mock_bt.context = mock_bt.command_contexts.open_unrelated()
        new_state = _make_state(attributes={"temperature": 19.0})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(
            mock_bt,
            new_state=new_state,
            old_state=_make_state(attributes={"temperature": 18.0}),
        )
        event.context = earlier_cycle
        await trigger_trv_change(mock_bt, event)
        mock_bt.async_write_ha_state.assert_not_called()
        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_turn_names_the_report_as_the_cycles_cause(self, mock_bt):
        """The cycle a turn at the TRV asks for answers the TRV's report."""
        new_state = _make_state(attributes={"temperature": 23.0})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state)
        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.request_control_cycle"
            ) as request,
        ):
            await trigger_trv_change(mock_bt, event)
        assert mock_bt.heat_target_temperature == 23.0
        request.assert_called_once_with(mock_bt, origin=event.context)

    @pytest.mark.asyncio
    async def test_reads_a_turn_under_its_own_context(self, mock_bt):
        """A setpoint BT did not write is a turn, whatever context it carries.

        Home Assistant stamps a device's states with the context of BT's last
        service call for a few seconds, so a knob turned in that time reaches
        the handler under BT's context.
        """
        new_state = _make_state(attributes={"temperature": 23.0})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state)
        event.context = mock_bt.context
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)
        assert mock_bt.heat_target_temperature == 23.0
        mock_bt.control_queue_task.put_nowait.assert_called()

    @pytest.mark.asyncio
    async def test_a_turn_under_a_cycles_context_names_no_cause(self, mock_bt):
        """A turn reported under a cycle's context is the device's, not the cycle's cause."""
        mock_bt.command_contexts.note_origin(Context(user_id="a-user"))
        cycle = mock_bt.command_contexts.open()
        new_state = _make_state(attributes={"temperature": 23.0})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state)
        event.context = cycle
        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.request_control_cycle"
            ) as request,
        ):
            await trigger_trv_change(mock_bt, event)
        assert mock_bt.heat_target_temperature == 23.0
        request.assert_called_once_with(mock_bt, origin=None)

    @pytest.mark.asyncio
    async def test_reads_a_mode_switch_under_its_own_context(self, mock_bt):
        """A mode BT did not send is read, whatever context it carries."""
        new_state = _make_state("off")
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state)
        event.context = mock_bt.context
        await trigger_trv_change(mock_bt, event)
        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_org_trv_state_none_returns_early(self, mock_bt):
        """Return early when hass.states.get() returns None (no crash)."""
        mock_bt.hass.states.get.return_value = None
        event = _make_event(mock_bt)

        await trigger_trv_change(mock_bt, event)
        mock_bt.control_queue_task.put_nowait.assert_not_called()


class TestReportsWrittenSetpoint:
    """Tests for reports_written_setpoint()."""

    @pytest.mark.parametrize(
        ("reported", "expected"),
        [
            pytest.param(19.0, True, id="the_write"),
            pytest.param(19.2, True, id="within_a_step_of_the_write"),
            pytest.param(19.5, False, id="a_step_away"),
        ],
    )
    def test_compares_against_the_writes(self, mock_bt, reported, expected):
        """A setpoint within a step of a write is that write."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        state = _make_state(attributes={"temperature": reported})
        assert reports_written_setpoint(mock_bt, ENTITY_ID, trv, state) is expected

    def test_a_write_to_another_trv_of_the_room_counts(self, mock_bt):
        """A setpoint BT wrote to the room's other TRV is one of BT's writes."""
        _add_homematicip_peer(mock_bt)
        mock_bt.real_trvs[PEER_ID].commanded_setpoint = 25.0
        trv = mock_bt.real_trvs[ENTITY_ID]
        state = _make_state(attributes={"temperature": 25.0})
        assert reports_written_setpoint(mock_bt, ENTITY_ID, trv, state) is True

    @pytest.mark.parametrize(
        ("own_step", "peer_step", "peer_write", "reported", "expected"),
        [
            pytest.param(1.0, 1.0, 25.0, 25.0, True, id="copy_on_a_shared_grid"),
            pytest.param(
                1.0, 0.5, 25.5, 25.0, False, id="whole_degree_next_to_a_half_degree"
            ),
            pytest.param(
                0.5, 1.0, 25.0, 25.5, False, id="half_degree_next_to_a_whole_degree"
            ),
        ],
    )
    def test_another_trvs_write_counts_on_the_finer_grid(
        self, mock_bt, own_step, peer_step, peer_write, reported, expected
    ):
        """A neighbour's write matches within the window of the finer step.

        A system that keeps one setpoint per room holds one value both TRVs
        can show. A whole-degree TRV reporting 25.0 next to a half-degree
        neighbour written 25.5 holds a setpoint of its own.
        """
        _add_homematicip_peer(mock_bt)
        peer = mock_bt.real_trvs[PEER_ID]
        peer.target_temp_step = peer_step
        peer.commanded_setpoint = peer_write
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.target_temp_step = own_step
        state = _make_state(attributes={"temperature": reported})
        assert reports_written_setpoint(mock_bt, ENTITY_ID, trv, state) is expected

    def test_a_state_without_a_setpoint_answers_nothing(self, mock_bt):
        """A state that carries no setpoint is neither a write nor a turn."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        state = State(ENTITY_ID, "heat", attributes={"current_temperature": 18.0})
        assert reports_written_setpoint(mock_bt, ENTITY_ID, trv, state) is None

    def test_nothing_written_answers_nothing(self, mock_bt):
        """Without a write to compare with, a setpoint is neither."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.commanded_setpoint = None
        trv.confirmed_setpoint = None
        assert trv.echo_setpoint_values() == []
        state = _make_state(attributes={"temperature": 23.0})
        assert reports_written_setpoint(mock_bt, ENTITY_ID, trv, state) is None


# ---------------------------------------------------------------------------
# 2. Internal temperature change
# ---------------------------------------------------------------------------


class TestInternalTemperatureChange:
    """Tests for TRV internal-temperature-sensor updates."""

    @pytest.mark.asyncio
    async def test_temperature_change_updates_cache(self, mock_bt):
        """A new TRV temperature reading should update the cache."""
        new_temperature = 20.0
        trv_state = _make_state(attributes={"current_temperature": new_temperature})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == new_temperature

    @pytest.mark.asyncio
    async def test_unavailable_trv_invalidates_internal_temperature(self, mock_bt):
        """An unavailable TRV's stored internal temperature is cleared.

        SENSOR_FALLBACK and the ladder must stop treating it as live.
        """
        unavailable = State(ENTITY_ID, "unavailable")
        mock_bt.hass.states.get.return_value = unavailable

        event = _make_event(mock_bt, new_state=unavailable)
        await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature is None

    @pytest.mark.asyncio
    async def test_unknown_trv_invalidates_internal_temperature(self, mock_bt):
        """An entity saying nothing leaves its device unaccounted for."""
        unknown = State(ENTITY_ID, "unknown")
        mock_bt.hass.states.get.return_value = unknown

        await trigger_trv_change(mock_bt, _make_event(mock_bt, new_state=unknown))

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature is None

    @pytest.mark.asyncio
    async def test_a_model_reporting_unknown_while_driven_keeps_its_reading(
        self, mock_bt
    ):
        """A device that is taking commands has not gone anywhere.

        A TRV driven through a mode its climate entity does not describe
        reports ``unknown`` for as long as that mode holds. Discarding its
        reading would drop the room off the sensor fallback for a device
        that never left.
        """
        from custom_components.better_thermostat.model_fixes import ZWA021

        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.model_quirks = ZWA021
        trv.advanced = {
            **trv.advanced,
            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
        }
        unknown = _make_state("unknown")
        mock_bt.hass.states.get.return_value = unknown

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=unknown, old_state=unknown)
            )

        assert trv.current_temperature == 18.0

    @pytest.mark.asyncio
    async def test_first_reading_after_recovery_bypasses_debounce(self, mock_bt):
        """The first valid reading after an outage repopulates the cache at once."""
        unavailable = State(ENTITY_ID, "unavailable")
        mock_bt.hass.states.get.return_value = unavailable
        await trigger_trv_change(mock_bt, _make_event(mock_bt, new_state=unavailable))
        assert mock_bt.real_trvs[ENTITY_ID].current_temperature is None

        # The TRV recovers well inside the 5 s debounce window.
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now()
        trv_state = _make_state(attributes={"current_temperature": 18.0})
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 18.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "attributes",
        [
            {"current_temperature": "unknown", "temperature": 19.0},
            {"current_temperature": None, "temperature": 19.0},
            {"temperature": 19.0},
        ],
        ids=["unknown", "none", "missing"],
    )
    async def test_report_without_internal_temperature_invalidates_it(
        self, mock_bt, attributes
    ):
        """A TRV that stops reporting its internal temperature has no live one.

        The device stays reachable, but a stored reading it no longer
        confirms must not keep feeding SENSOR_FALLBACK and the ladder.
        """
        trv_state = State(ENTITY_ID, "heat", attributes=attributes)
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(minutes=10)
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=trv_state, old_state=trv_state)
            )

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature is None

    @pytest.mark.asyncio
    async def test_first_reading_after_a_gap_in_internal_temperature_is_taken(
        self, mock_bt
    ):
        """The first reading after a report without one repopulates the cache at once."""
        gap_state = State(ENTITY_ID, "heat", attributes={"temperature": 19.0})
        mock_bt.hass.states.get.return_value = gap_state
        # The last accepted reading is recent, well inside the 5 s debounce
        # window.
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now()

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=gap_state, old_state=gap_state)
            )
            assert mock_bt.real_trvs[ENTITY_ID].current_temperature is None

            trv_state = _make_state(attributes={"current_temperature": 18.5})
            mock_bt.hass.states.get.return_value = trv_state
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=trv_state, old_state=trv_state)
            )

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 18.5

    @pytest.mark.asyncio
    async def test_fahrenheit_current_temperature_without_unit_attr(self, mock_bt):
        """A Fahrenheit TRV with no unit attribute is read via the system unit.

        HA climate entities report in the system unit and expose no
        ``temperature_unit`` attribute. With a Fahrenheit system, a raw
        64 reading is 64 °F (≈17.8 °C) — a plausible indoor value. Without the
        system-unit fallback it is mistaken for 64 °C, rejected as implausible
        and dropped.
        """
        mock_bt.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        trv_state = _make_state(attributes={"current_temperature": 64.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        # 64 °F -> ~17.78 °C, accepted and cached (not dropped as implausible).
        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == pytest.approx(
            17.78, abs=0.05
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marker_temperature", [126.5, 127.0])
    async def test_implausible_trv_temperature_ignored(
        self, mock_bt, marker_temperature
    ):
        """AVM marker values (126.5 °C OFF, 127.0 °C ON) must not overwrite the cache."""
        trv_state = _make_state(attributes={"current_temperature": marker_temperature})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 20.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 20.0

    @pytest.mark.asyncio
    async def test_temperature_change_respects_time_diff(self, mock_bt):
        """A reading arriving inside the head's debounce window is discarded.

        The window exists because a head that has just been calibrated
        reports the value it was told, not the one it measured.
        """
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(seconds=2)
        )
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True
        mock_bt.real_trvs[ENTITY_ID].calibration = None

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        # Temperature NOT updated because <5 s elapsed and calibration_received=True
        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 18.0

    @pytest.mark.asyncio
    async def test_temperature_change_homematicip_600s(self, mock_bt):
        """A HomematicIP head debounces on its own duty cycle, not the generic one.

        Its radio reports far less often, so a reading that would be inside
        the generic window is already the head's newest word.
        """
        mock_bt.real_trvs[ENTITY_ID].advanced[CONF_HOMEMATICIP] = True
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(seconds=30)
        )
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True
        mock_bt.real_trvs[ENTITY_ID].calibration = None

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        # 30 s elapsed < 600 s → blocked
        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 18.0

    @pytest.mark.asyncio
    async def test_homematicip_peer_does_not_hold_back_the_other_trv(self, mock_bt):
        """A HomematicIP valve does not stretch its room mates' debounce window.

        The 600 s window belongs to the HomematicIP radio, so the Zigbee valve
        of the same room keeps the 5 s window: its reading is taken 30 s after
        its own last one, while the HomematicIP valve reported a moment ago.
        """
        _add_homematicip_peer(mock_bt)
        mock_bt.real_trvs[PEER_ID].last_internal_sensor_change = dt_util.now()
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(seconds=30)
        )
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True
        mock_bt.real_trvs[ENTITY_ID].calibration = None

        trv_state = _make_state(attributes={"current_temperature": 20.0})
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 20.0

    @pytest.mark.asyncio
    async def test_homematicip_trv_keeps_its_own_600s_window(self, mock_bt):
        """The HomematicIP valve of a mixed room still waits out its own window.

        A room mate on another radio does not shorten the duty-cycle window,
        just as the window does not lengthen the room mate's.
        """
        peer_state = _add_homematicip_peer(mock_bt)
        mock_bt.real_trvs[PEER_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(seconds=30)
        )
        mock_bt.real_trvs[PEER_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(seconds=30)
        )
        event = _make_event(
            mock_bt, new_state=peer_state, old_state=peer_state, entity_id=PEER_ID
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[PEER_ID].current_temperature == 18.0

    @pytest.mark.asyncio
    async def test_calibration_received_flag_set(self, mock_bt):
        """calibration_received should be set True on first temperature change."""
        mock_bt.real_trvs[ENTITY_ID].calibration_received = False
        mock_bt.real_trvs[ENTITY_ID].calibration = None
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.calibration_received is True

    @pytest.mark.asyncio
    async def test_calibration_received_resets_main_change(self, mock_bt):
        """When calibration is first received, _main_change should become False."""
        mock_bt.real_trvs[ENTITY_ID].calibration_received = False
        mock_bt.real_trvs[ENTITY_ID].calibration = None
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cycle_running", [False, True])
    async def test_calibration_received_under_sensor_fallback_still_controls(
        self, mock_bt, cycle_running
    ):
        """A confirmation that moves the fallback room temperature requests a cycle.

        Under SENSOR_FALLBACK the TRV readings are the room temperature, so a
        new reading changes what the next cycle controls on even when it also
        confirms an offset write.
        """
        _set_control_mode(mock_bt, ControlMode.SENSOR_FALLBACK)
        mock_bt.ignore_states = cycle_running
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.calibration_received = False
        trv.calibration = None
        trv.current_temperature = 18.0
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.calibration_received is True
        assert trv.current_temperature == 20.0
        if cycle_running:
            assert trv.temperature_moved_while_held is True
        else:
            mock_bt.control_queue_task.put_nowait.assert_called_once_with(mock_bt)

    @pytest.mark.parametrize(
        ("calibration", "reads_offset"),
        [
            (CalibrationOutput.LOCAL_BASED, True),
            (CalibrationOutput.TARGET_TEMP_BASED, False),
            (CalibrationOutput.DIRECT_VALVE_BASED, False),
        ],
    )
    @pytest.mark.asyncio
    async def test_confirmed_calibration_reads_the_offset_back_only_on_offset_trvs(
        self, mock_bt, calibration, reads_offset
    ):
        """A confirmed offset write refreshes the offset BT last saw on the TRV.

        Only a TRV calibrated through its offset has one BT wrote; on any
        other TRV the recorded offset is left as it is.
        """
        mock_bt.real_trvs[ENTITY_ID].calibration_received = False
        mock_bt.real_trvs[ENTITY_ID].calibration = calibration
        mock_bt.real_trvs[ENTITY_ID].last_calibration = 0.0
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with (
            patch(
                "custom_components.better_thermostat.events.trv.get_calibration_offset",
                autospec=True,
                return_value=2.5,
            ) as mock_offset,
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.calibration_received is True
        if reads_offset:
            mock_offset.assert_awaited_once_with(mock_bt, ENTITY_ID)
            assert mock_bt.real_trvs[ENTITY_ID].last_calibration == 2.5
        else:
            mock_offset.assert_not_awaited()
            assert mock_bt.real_trvs[ENTITY_ID].last_calibration == 0.0

    @pytest.mark.parametrize(
        ("calibration", "taken"),
        [
            (CalibrationOutput.LOCAL_BASED, True),
            (CalibrationOutput.TARGET_TEMP_BASED, False),
            (CalibrationOutput.DIRECT_VALVE_BASED, False),
            (None, False),
        ],
    )
    @pytest.mark.asyncio
    async def test_only_an_unconfirmed_offset_lets_a_reading_past_the_debounce(
        self, mock_bt, calibration, taken
    ):
        """An offset write awaiting confirmation takes the next reading at once.

        The reading is how an offset TRV confirms the write, so it is not
        held back by the debounce. A TRV that is not calibrated through its
        offset has no such write to confirm, and its reading inside the
        debounce window is turned away like any other.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.calibration_received = False
        trv.calibration = calibration
        trv.current_temperature = 18.0
        # The last accepted reading is recent, well inside the 5 s debounce
        # window.
        trv.last_internal_sensor_change = dt_util.now()
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with (
            patch(
                "custom_components.better_thermostat.events.trv.get_calibration_offset",
                autospec=True,
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch(
                "custom_components.better_thermostat.events.trv."
                "_read_internal_temperature_later"
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        assert trv.current_temperature == (20.0 if taken else 18.0)
        assert trv.calibration_received is taken

    @pytest.mark.asyncio
    async def test_entry_removed_during_await_completes(self, mock_bt):
        """The handler survives the entry vanishing mid-flight.

        A reconfigure/unload can remove the real_trvs entry while the
        handler awaits get_calibration_offset; the handler keeps working on
        its local Trv object and completes without raising.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.calibration_received = False
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        trv.current_temperature = 18.0

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        detached: list[Trv] = []

        async def pop_entry_and_return_offset(bt, entity_id):
            detached.append(bt.real_trvs.pop(entity_id))
            return 2.5

        with (
            patch(
                "custom_components.better_thermostat.events.trv.get_calibration_offset",
                autospec=True,
                side_effect=pop_entry_and_return_offset,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs == {}
        # Writes landed on the detached Trv object.
        (left_behind,) = detached
        assert left_behind is trv
        assert left_behind.calibration_received is True
        assert left_behind.last_calibration == 2.5
        assert left_behind.current_temperature == 20.0


# ---------------------------------------------------------------------------
# 3. HVAC action and valve position
# ---------------------------------------------------------------------------


class _UnprintableValvePosition:
    """A valve reading that cannot be rendered as text."""

    def __str__(self):
        raise RuntimeError("boom")


class TestSensorFallbackOnReportsWithoutAUsableTemperature:
    """The fallback room temperature follows what the TRVs report."""

    @pytest.mark.asyncio
    async def test_unchanged_reading_after_unknown_is_taken(self, mock_bt):
        """A reading equal to the one held before the gap is live again."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = 21.0
        trv.last_internal_sensor_change = dt_util.now()
        gap = _make_state(attributes={"current_temperature": "unknown"})
        report = _make_state(attributes={"current_temperature": 21.0})

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            mock_bt.hass.states.get.return_value = gap
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=gap, old_state=report)
            )
            assert trv.current_temperature is None

            mock_bt.hass.states.get.return_value = report
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=report, old_state=gap)
            )

        assert trv.current_temperature == 21.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cycle_running", [False, True])
    async def test_a_reading_turning_implausible_controls_the_room_anew(
        self, mock_bt, cycle_running
    ):
        """A TRV whose report turns into a marker value drops out of the mean."""
        _set_control_mode(mock_bt, ControlMode.SENSOR_FALLBACK)
        mock_bt.ignore_states = cycle_running
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = 21.0
        live = _make_state(attributes={"current_temperature": 21.0})
        marker = _make_state(attributes={"current_temperature": 127.0})
        mock_bt.hass.states.get.return_value = marker

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=marker, old_state=live)
            )

        if cycle_running:
            assert trv.temperature_moved_while_held is True
        else:
            mock_bt.control_queue_task.put_nowait.assert_called_once_with(mock_bt)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("mode", "previous"),
        [
            pytest.param(ControlMode.SENSOR_FALLBACK, 127.0, id="marker_repeated"),
            pytest.param(ControlMode.OPTIMAL, 21.0, id="room_sensor_in_charge"),
        ],
    )
    async def test_a_marker_that_changes_nothing_requests_no_cycle(
        self, mock_bt, mode, previous
    ):
        """Only the report that takes the reading out of the mean moves the room."""
        _set_control_mode(mock_bt, mode)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = 21.0
        before = _make_state(attributes={"current_temperature": previous})
        marker = _make_state(attributes={"current_temperature": 127.0})
        mock_bt.hass.states.get.return_value = marker

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=marker, old_state=before)
            )

        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "recovered",
        [
            pytest.param(21.0, id="same_as_stored"),
            pytest.param(21.5, id="inside_debounce_window"),
        ],
    )
    async def test_a_reading_turning_plausible_again_controls_the_room_anew(
        self, mock_bt, recovered
    ):
        """A TRV whose marker report turns usable again rejoins the mean."""
        _set_control_mode(mock_bt, ControlMode.SENSOR_FALLBACK)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = 21.0
        trv.last_internal_sensor_change = dt_util.now()
        mock_bt.real_trvs[PEER_ID] = replace(
            trv, entity_id=PEER_ID, current_temperature=19.0
        )
        peer_state = State(
            PEER_ID,
            "heat",
            attributes={"current_temperature": 19.0, "temperature": 19.0},
        )
        live = _make_state(attributes={"current_temperature": 21.0})
        marker = _make_state(attributes={"current_temperature": 127.0})
        back = _make_state(attributes={"current_temperature": recovered})
        reported = {PEER_ID: peer_state, ENTITY_ID: live}
        mock_bt.hass.states.get.side_effect = reported.get
        put_nowait = mock_bt.control_queue_task.put_nowait

        async def report(new_state, old_state):
            reported[ENTITY_ID] = new_state
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=new_state, old_state=old_state)
            )

        assert effective_room_temperature(mock_bt) == 20.0
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await report(marker, live)
            assert put_nowait.call_count == 1
            assert effective_room_temperature(mock_bt) == 19.0

            await report(back, marker)
            assert put_nowait.call_count == 2
            assert effective_room_temperature(mock_bt) == 20.0

            await report(back, back)
            assert put_nowait.call_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outage", ["unavailable", "unknown"])
    async def test_a_trv_going_off_the_air_controls_the_room_on_the_others(
        self, mock_bt, outage
    ):
        """A TRV outage moves the room onto the TRVs that still report.

        The room temperature under SENSOR_FALLBACK is the mean of the TRVs
        that report one, so the outage moves it, and the room is controlled
        on the new value at once rather than on the next unrelated report.
        """
        _set_control_mode(mock_bt, ControlMode.SENSOR_FALLBACK)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = 21.0
        mock_bt.real_trvs[PEER_ID] = replace(
            trv, entity_id=PEER_ID, current_temperature=19.0
        )
        peer_state = State(
            PEER_ID,
            "heat",
            attributes={"current_temperature": 19.0, "temperature": 19.0},
        )
        live = _make_state(attributes={"current_temperature": 21.0})
        gone = State(ENTITY_ID, outage)
        reported = {PEER_ID: peer_state, ENTITY_ID: live}
        mock_bt.hass.states.get.side_effect = reported.get
        put_nowait = mock_bt.control_queue_task.put_nowait

        assert effective_room_temperature(mock_bt) == 20.0
        reported[ENTITY_ID] = gone
        await trigger_trv_change(
            mock_bt, _make_event(mock_bt, new_state=gone, old_state=live)
        )

        assert effective_room_temperature(mock_bt) == 19.0
        put_nowait.assert_called_once()


class TestHvacActionAndValvePosition:
    """Tests for hvac_action / valve_position cache updates."""

    @pytest.mark.asyncio
    async def test_unreadable_valve_position_propagates(self, mock_bt):
        """A valve reading that cannot be rendered as text reaches the caller."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "valve_position": _UnprintableValvePosition(),
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            pytest.raises(RuntimeError),
        ):
            await trigger_trv_change(mock_bt, event)

    @pytest.mark.asyncio
    async def test_valve_position_cached_from_attribute(self, mock_bt):
        """A numeric valve reading is cached on the TRV."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "valve_position": "42",
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)
        mock_bt.real_trvs[ENTITY_ID].valve_report_answered = True

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].valve_position == 42.0
        # A fresh report is open to a close again.
        assert not mock_bt.real_trvs[ENTITY_ID].valve_report_answered

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reported", "still_sent"),
        [
            pytest.param(HVACMode.HEAT, None, id="holds_the_mode_sent"),
            pytest.param(HVACMode.OFF, HVACMode.HEAT, id="holds_another_mode"),
        ],
    )
    async def test_a_report_of_the_mode_sent_ends_its_repeat(
        self, mock_bt, reported, still_sent
    ):
        """A device seen holding the mode last sent has taken that write."""
        trv_state = _make_state(reported)
        # The registry has moved on to a later report than the event's.
        mock_bt.hass.states.get.return_value = _make_state(
            HVACMode.OFF if reported == HVACMode.HEAT else HVACMode.HEAT
        )
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)
        mock_bt.real_trvs[ENTITY_ID].last_hvac_mode_sent = HVACMode.HEAT

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=reported,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].last_hvac_mode_sent == still_sent

    @pytest.mark.asyncio
    async def test_hvac_action_updated_from_attribute(self, mock_bt):
        """Cache hvac_action from the TRV state attribute."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_action": "idle",
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_action = HVACAction.HEATING

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_action == HVACAction.IDLE

    @pytest.mark.asyncio
    async def test_hvac_action_fallback_to_action(self, mock_bt):
        """Fallback: use 'action' attribute when 'hvac_action' is absent."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "action": "Heating",
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_action = HVACAction.IDLE

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_action == HVACAction.HEATING

    @pytest.mark.asyncio
    async def test_hvac_action_change_triggers_main_change(self, mock_bt):
        """A changed hvac_action value should trigger _main_change."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_action": "idle",
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_action = HVACAction.HEATING

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        mock_bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_valve_position_updated(self, mock_bt):
        """Cache valve_position converted to float from TRV state."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "valve_position": "75",
            }
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].valve_position == 75.0


class TestHvacModesCache:
    """Tests for the cached list of HVAC modes the device offers."""

    @pytest.mark.asyncio
    async def test_hvac_modes_cached_from_attribute(self, mock_bt):
        """Cache the offered mode list so a runtime change is picked up."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": ["off", "heat"],
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.OFF, HVACMode.AUTO]

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_modes == ["off", "heat"]

    @pytest.mark.asyncio
    async def test_missing_hvac_modes_keeps_the_cached_list(self, mock_bt):
        """A state without the attribute leaves the cached mode list intact."""
        trv_state = _make_state(
            attributes={"current_temperature": 18.0, "temperature": 19.0}
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.OFF, HVACMode.HEAT]

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_modes == [HVACMode.OFF, HVACMode.HEAT]

    @pytest.mark.asyncio
    async def test_changed_mode_list_clears_the_annunciation_set(self, mock_bt):
        """A genuine capability change lets the unsupported-mode error re-fire."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": ["off", "heat"],
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.OFF, HVACMode.AUTO]
        mock_bt.real_trvs[ENTITY_ID].unsupported_modes_logged = {"heat"}

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].unsupported_modes_logged == set()

    @pytest.mark.asyncio
    async def test_empty_hvac_modes_keeps_the_cached_list(self, mock_bt):
        """An empty list means "nothing reported", not "no modes offered"."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": [],
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.OFF, HVACMode.HEAT]

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_modes == [HVACMode.OFF, HVACMode.HEAT]

    @pytest.mark.asyncio
    async def test_unchanged_mode_list_keeps_the_annunciation_set(self, mock_bt):
        """Repeating the same list keeps the error suppressed across cycles."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": ["off", "heat"],
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = ["off", "heat"]
        mock_bt.real_trvs[ENTITY_ID].unsupported_modes_logged = {"heat_cool"}

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].unsupported_modes_logged == {"heat_cool"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "republished",
        [
            ["cool", "off", "auto"],
            [HVACMode.AUTO, HVACMode.COOL, HVACMode.OFF],
            ["HVACMode.AUTO", "HVACMode.COOL", "HVACMode.OFF"],
            ["AUTO", "Cool", "OFF"],
        ],
        ids=["reordered", "enum_members", "prefixed", "mixed_case"],
    )
    async def test_same_capabilities_keep_the_annunciation_set(
        self, mock_bt, republished
    ):
        """The same offered modes in another spelling are not a change."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": republished,
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = ["auto", "cool", "off"]
        mock_bt.real_trvs[ENTITY_ID].unsupported_modes_logged = {"heat_cool"}

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].unsupported_modes_logged == {"heat_cool"}

    @pytest.mark.asyncio
    async def test_reordered_republication_does_not_repeat_the_error(
        self, mock_bt, caplog
    ):
        """A flapping mode list keeps the annunciation at once per mode."""
        helpers_logger = "custom_components.better_thermostat.utils.helpers"
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = ["auto", "cool", "off"]

        def _errors():
            return [
                record
                for record in caplog.records
                if "does not offer HVAC mode" in record.getMessage()
            ]

        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": ["cool", "off", "auto"],
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with caplog.at_level(logging.ERROR, logger=helpers_logger):
            assert (
                mode_remap(mock_bt, ENTITY_ID, HVACMode.HEAT_COOL, inbound=False)
                is None
            )
            assert len(_errors()) == 1

            with patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ):
                await trigger_trv_change(mock_bt, event)

            assert (
                mode_remap(mock_bt, ENTITY_ID, HVACMode.HEAT_COOL, inbound=False)
                is None
            )
            assert len(_errors()) == 1

    @pytest.mark.asyncio
    async def test_a_capability_change_decodes_the_state_that_carried_it(self, mock_bt):
        """A device switching to HEAT_COOL is decoded against its new list.

        The reported state belongs to the capabilities reported alongside it,
        so the mode the entity takes over is the one the new list translates
        to and not the one the previous list would have produced.
        """
        mock_bt.bt_hvac_mode = HVACMode.OFF
        trv_state = _make_state(
            state_str="heat_cool",
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": [HVACMode.OFF, HVACMode.HEAT_COOL],
            },
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=trv_state, old_state=_make_state())

        await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_modes == [
            HVACMode.OFF,
            HVACMode.HEAT_COOL,
        ]
        assert mock_bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_modes_cached_in_the_device_spelling_still_translate(self, mock_bt):
        """A mode list reported as ``HVACMode.HEAT`` reaches the translation."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": ["HVACMode.OFF", "HVACMode.HEAT"],
            }
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_modes == [
            "HVACMode.OFF",
            "HVACMode.HEAT",
        ]
        assert (
            mode_remap(mock_bt, ENTITY_ID, HVACMode.HEAT_COOL, inbound=False)
            == HVACMode.HEAT
        )


# ---------------------------------------------------------------------------
# 4. HVAC mode update
# ---------------------------------------------------------------------------


class TestHvacModeUpdate:
    """Tests for HVAC mode synchronisation."""

    @pytest.mark.asyncio
    async def test_mode_change_updates_cache(self, mock_bt):
        """New mode from TRV is written to real_trvs cache."""
        trv_state = _make_state(
            state_str="off",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"

        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == "off"

    @pytest.mark.asyncio
    async def test_mode_change_blocked_by_child_lock(self, mock_bt):
        """Child lock prevents mode cache update."""
        mock_bt.real_trvs[ENTITY_ID].advanced["child_lock"] = True
        trv_state = _make_state(
            state_str="off",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"

        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == "heat"

    @pytest.mark.parametrize(
        ("previous", "reported", "commanded", "cycle"),
        [
            ("heat", "off", "heat", True),
            ("off", "heat", "off", True),
            ("heat", "cool", "heat", True),
            ("heat", "dry", "heat", True),
            ("heat", "off", "off", False),
            ("off", "off", "heat", False),
            ("cool", "cool", "heat", False),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_mode_switched_at_a_locked_device_requests_a_cycle(
        self, mock_bt, previous, reported, commanded, cycle
    ):
        """A locked device leaving the commanded mode is driven back at once.

        That holds for any mode the device reports, including one the room
        never adopts. The device's own report of the commanded mode landing,
        and a report that repeats the mode it held, request nothing.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["child_lock"] = True
        trv.hvac_mode = previous
        trv.last_hvac_mode = commanded
        mock_bt.bt_hvac_mode = HVACMode(commanded)
        trv_state = _make_state(state_str=reported)
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str=previous)
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode(reported) if reported in ("heat", "off") else None,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode(commanded)
        assert mock_bt.control_queue_task.put_nowait.called is cycle

    @pytest.mark.parametrize(
        ("previous", "reported", "cycle"),
        [(19.0, 22.0, True), (19.0, 17.5, True), (19.0, 19.0, False)],
    )
    @pytest.mark.asyncio
    async def test_a_setpoint_turned_at_a_locked_device_requests_a_cycle(
        self, mock_bt, previous, reported, cycle
    ):
        """A turn at a locked device is driven back at once, not adopted.

        A report that repeats the setpoint the device held requests nothing,
        so a device that keeps a turned setpoint is not written on every
        report it sends.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["child_lock"] = True
        trv.commanded_setpoint = 21.0
        mock_bt.heat_target_temperature = 21.0
        new_state = _make_state(attributes={"temperature": reported})
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(
            mock_bt,
            new_state=new_state,
            old_state=_make_state(attributes={"temperature": previous}),
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.0
        assert mock_bt.control_queue_task.put_nowait.called is cycle

    @pytest.mark.asyncio
    async def test_mode_propagates_to_bt_hvac_mode(self, mock_bt):
        """Mode change propagates to bt_hvac_mode when conditions are met."""
        trv_state = _make_state(
            state_str="off",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"
        mock_bt.real_trvs[ENTITY_ID].system_mode_received = True
        mock_bt.real_trvs[ENTITY_ID].last_hvac_mode = "heat"
        mock_bt.real_trvs[ENTITY_ID].advanced["child_lock"] = False

        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_mode_not_propagated_before_system_mode_received(self, mock_bt):
        """No propagation to bt_hvac_mode if system_mode_received is False."""
        trv_state = _make_state(
            state_str="off",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"
        mock_bt.real_trvs[ENTITY_ID].system_mode_received = False

        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_unmapped_mode_ignored(self, mock_bt):
        """Mode outside (OFF, HEAT, HEAT_COOL) doesn't update cache."""
        trv_state = _make_state(
            state_str="cool",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"

        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=None,  # unmapped
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == "heat"

    @pytest.mark.parametrize(
        "bt_hvac_mode", [HVACMode.HEAT, HVACMode.OFF], ids=["heating", "off"]
    )
    @pytest.mark.asyncio
    async def test_an_unswapped_device_reporting_auto_leaves_the_room_mode(
        self, mock_bt, bt_hvac_mode
    ):
        """A reported AUTO without the swap option changes neither room mode.

        The report is ambiguous: a heating room must not be switched off by
        it, and a room that is off must not be switched on.
        """
        mock_bt.bt_hvac_mode = bt_hvac_mode
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
        trv.hvac_mode = "heat"
        trv_state = _make_state(
            state_str="auto",
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_modes": ["off", "heat", "auto"],
            },
        )
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == bt_hvac_mode

    @pytest.mark.parametrize(
        ("bt_hvac_mode", "no_off"),
        [(HVACMode.HEAT, False), (HVACMode.OFF, True)],
        ids=["heating", "no_off_device_room_off"],
    )
    @pytest.mark.asyncio
    async def test_an_unswapped_device_reporting_auto_leaves_the_room_target(
        self, mock_bt, bt_hvac_mode, no_off
    ):
        """A reported AUTO without the swap option carries no setpoint either.

        The setpoint belongs to the ambiguous report, typically the device's
        own schedule, so it must not become the room target, and on a
        no_off_system_mode device it must not switch a room that is off on.
        """
        mock_bt.bt_hvac_mode = bt_hvac_mode
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = no_off
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
        trv.hvac_mode = "heat"
        trv_state = _make_state(
            state_str="auto",
            attributes={
                "current_temperature": 18.0,
                "temperature": 16.0,
                "hvac_modes": ["off", "heat", "auto"],
            },
        )
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        await trigger_trv_change(mock_bt, event)

        assert (mock_bt.bt_hvac_mode, mock_bt.heat_target_temperature) == (
            bt_hvac_mode,
            19.0,
        )

    @pytest.mark.parametrize(
        ("event_mode", "registry_mode", "expected_target"),
        [
            pytest.param("auto", "heat", 19.0, id="auto_event_heat_registry"),
            pytest.param("heat", "auto", 16.0, id="heat_event_auto_registry"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_report_carrying_the_setpoint_decides_whether_it_is_ignored(
        self, mock_bt, event_mode, registry_mode, expected_target
    ):
        """The mode of the event whose setpoint is read decides, not the registry.

        A queued event can be handled after the device has already reported
        again, so the registry may hold a different mode than the event.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
        trv.hvac_mode = "heat"
        attributes = {
            "current_temperature": 18.0,
            "temperature": 16.0,
            "hvac_modes": ["off", "heat", "auto"],
        }
        mock_bt.hass.states.get.return_value = _make_state(
            state_str=registry_mode, attributes=attributes
        )
        event = _make_event(
            mock_bt,
            new_state=_make_state(state_str=event_mode, attributes=attributes),
            old_state=_make_state(state_str="heat"),
        )

        await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == expected_target

    @pytest.mark.asyncio
    async def test_a_swapped_device_reporting_auto_sets_the_room_target(self, mock_bt):
        """A reported AUTO with the swap option is heating and carries a setpoint.

        On such a device AUTO is the heating mode, so a press on its own
        controls reaches the room target like one reported in HEAT.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["heat_auto_swapped"] = True
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
        trv.hvac_mode = "auto"
        trv_state = _make_state(
            state_str="auto",
            attributes={
                "current_temperature": 18.0,
                "temperature": 16.0,
                "hvac_modes": ["off", "heat", "auto"],
            },
        )
        mock_bt.hass.states.get.return_value = trv_state
        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="auto")
        )

        await trigger_trv_change(mock_bt, event)

        assert (mock_bt.bt_hvac_mode, mock_bt.heat_target_temperature) == (
            HVACMode.HEAT,
            16.0,
        )

    @pytest.mark.asyncio
    async def test_a_missing_child_lock_flag_counts_as_unlocked(self, mock_bt):
        """A TRV whose config carries no child lock flag is not locked.

        A config entry written before the option existed has no flag at all,
        and no migration adds one, so ``advanced`` is missing the key rather
        than holding ``False``. Everything else that reads the flag — the
        mode cache in this same handler, the setpoint adoption below it, the
        child lock switch — takes that as unlocked, so a dial turned on such
        a device has to reach Better Thermostat like on any other.
        """
        mock_bt.real_trvs[ENTITY_ID].advanced.pop("child_lock", None)
        trv_state = _make_state(
            state_str="off",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"
        mock_bt.real_trvs[ENTITY_ID].system_mode_received = True
        mock_bt.real_trvs[ENTITY_ID].last_hvac_mode = "heat"

        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == "off"
        assert mock_bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_a_missing_and_a_false_child_lock_flag_behave_alike(self, mock_bt):
        """The two ways of not being locked are one behaviour, not two.

        The guard is asked three times in this handler, and a flag that is
        absent rather than ``False`` used to answer one of them differently:
        the device's new mode was recorded but never adopted, while a
        setpoint turned on the same device was. What that looks like from
        the outside is a dial that works for temperature and not for mode.
        """
        outcomes = []
        flags: tuple[TrvAdvanced, ...] = ({}, {"child_lock": False})
        for flag in flags:
            trv = mock_bt.real_trvs[ENTITY_ID]
            trv.advanced.pop("child_lock", None)
            trv.advanced.update(flag)
            trv.hvac_mode = "heat"
            trv.system_mode_received = True
            trv.last_hvac_mode = "heat"
            mock_bt.bt_hvac_mode = HVACMode.HEAT
            trv_state = _make_state(
                state_str="off",
                attributes={"current_temperature": 18.0, "temperature": 19.0},
            )
            mock_bt.hass.states.get.return_value = trv_state

            event = _make_event(
                mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
            )
            with patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.OFF,
            ):
                await trigger_trv_change(mock_bt, event)
            outcomes.append((trv.hvac_mode, mock_bt.bt_hvac_mode))

        assert outcomes[0] == outcomes[1]


class TestKnobOperatedMode:
    """A user turning the device off and on again at its own knob."""

    @staticmethod
    async def _report(bt, mode):
        """Route one reported device mode through the event handler.

        The remap is not patched out here: the decoding of the device's own
        spelling is what these tests are about.
        """
        previous = bt.real_trvs[ENTITY_ID].hvac_mode
        trv_state = _make_state(state_str=mode)
        bt.hass.states.get.return_value = trv_state
        event = _make_event(
            bt, new_state=trv_state, old_state=_make_state(state_str=previous)
        )
        await trigger_trv_change(bt, event)

    @staticmethod
    def _stamp_written_mode(bt, mode):
        """Record the mode a control cycle put on the wire.

        ``last_hvac_mode`` is written by the control cycle, and the handler
        reads it to tell a device echoing Better Thermostat's own command
        from a device a user has just operated.
        """
        bt.real_trvs[ENTITY_ID].last_hvac_mode = mode

    @pytest.mark.asyncio
    async def test_a_heat_only_device_switched_off_and_on_ends_on_heat(self, mock_bt):
        """Both directions of the knob reach the cache and the entity.

        The device offers off and heat only, the overwhelmingly common shape.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.hvac_modes == [HVACMode.OFF, HVACMode.HEAT]
        trv.hvac_mode = "heat"
        self._stamp_written_mode(mock_bt, "heat")

        await self._report(mock_bt, "off")

        assert trv.hvac_mode == "off"
        assert mock_bt.bt_hvac_mode == HVACMode.OFF

        self._stamp_written_mode(mock_bt, "off")

        await self._report(mock_bt, "heat")

        assert trv.hvac_mode == "heat"
        assert mock_bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_a_room_with_a_cooler_holds_the_knob_press_as_on(self, mock_bt):
        """A knob press into heat holds the room on and publishes HEAT_COOL.

        The room holds its intent as HEAT whatever device or spelling set it;
        the entity publishes it in the spelling its own list carries.
        """
        _bind_cooler_hvac_mode(mock_bt)
        mock_bt.cooler_entity_id = "climate.cooler"
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.hvac_mode = "heat"
        self._stamp_written_mode(mock_bt, "heat")

        await self._report(mock_bt, "off")

        assert mock_bt.bt_hvac_mode == HVACMode.OFF
        assert mock_bt.hvac_mode == HVACMode.OFF

        self._stamp_written_mode(mock_bt, "off")

        await self._report(mock_bt, "heat")

        assert trv.hvac_mode == "heat"
        assert mock_bt.bt_hvac_mode == HVACMode.HEAT
        assert mock_bt.hvac_mode == HVACMode.HEAT_COOL


# ---------------------------------------------------------------------------
# 5. Target temperature adoption
# ---------------------------------------------------------------------------


class TestTargetTempAdoption:
    """Tests for setpoint adoption from TRV events."""

    @pytest.mark.asyncio
    async def test_new_setpoint_adopted(self, mock_bt):
        """A new TRV setpoint should be adopted as heat_target_temperature."""
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reported", "peer_released", "expected_target"),
        [
            pytest.param(25.0, False, 19.0, id="the_peers_write_is_no_press"),
            pytest.param(25.0, True, 25.0, id="a_released_peer_wrote_nothing"),
            pytest.param(23.0, False, 23.0, id="a_value_nobody_wrote_is_a_press"),
        ],
    )
    async def test_a_setpoint_written_to_another_trv_of_the_room(
        self, mock_bt, reported, peer_released, expected_target
    ):
        """A TRV reporting what BT wrote to its neighbour has not been turned.

        Tado copies the setpoint of one TRV in a Tado room onto the others.
        BT writes 25.0 to the peer and 22.0 to this TRV, which confirms
        22.0 and then reports the peer's 25.0. The room target stays 19.0.
        """
        _add_homematicip_peer(mock_bt)
        mock_bt.real_trvs[PEER_ID].commanded_setpoint = 25.0
        if peer_released:
            mock_bt.released_trvs = {PEER_ID}
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.commanded_setpoint = 22.0
        trv.remember_setpoint_confirmed(22.0, trv.remember_setpoint_written(22.0))
        old_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": reported, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.side_effect = None
        mock_bt.hass.states.get.return_value = new_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == expected_target

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("peer_step", "peer_write", "expected_target"),
        [
            pytest.param(1.0, 25.0, 19.0, id="the_peers_write_on_a_shared_grid"),
            pytest.param(0.5, 25.5, 25.0, id="a_half_degree_away_from_the_peers"),
        ],
    )
    async def test_a_turn_next_to_a_neighbours_write_on_a_finer_grid(
        self, mock_bt, peer_step, peer_write, expected_target
    ):
        """A whole-degree TRV turned next to a half-degree neighbour's write is turned.

        BT writes this whole-degree TRV 22.0, which it confirms. The user turns
        it to 25.0. With the neighbour on the same grid and written 25.0, the
        report is that write copied over and the room target stays 19.0. With
        the neighbour on a half-degree grid and written 25.5, no system that
        keeps one setpoint for both holds 25.0 for it, so the turn is adopted.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        peer.target_temp_step = peer_step
        peer.commanded_setpoint = peer_write
        mock_bt.real_trvs[ENTITY_ID].target_temp_step = 1.0

        await _report_setpoint(mock_bt, {"temperature": 22.0}, {"temperature": 25.0})

        assert mock_bt.heat_target_temperature == expected_target

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "peer_state",
        [
            pytest.param("confirms", id="peer_confirms_the_new_setpoint"),
            pytest.param("pending", id="peer_has_not_confirmed_it_yet"),
            pytest.param("unavailable", id="peer_dropped_out_before_the_write"),
            pytest.param("unknown", id="peer_reads_unknown_before_the_write"),
        ],
    )
    async def test_a_turn_back_to_the_previous_room_setpoint_is_a_press(
        self, mock_bt, peer_state
    ):
        """A turn back to the setpoint a neighbour still holds is adopted.

        Both TRVs hold 21.0 and a turn at this TRV moves the room to 22.0.
        The peer either confirms 22.0, still has the write on the wire, or
        dropped out before BT could write it and holds its 21.0 command. A
        turn back to 21.0 at this TRV moves the room target back each time.
        """
        _add_homematicip_peer(mock_bt)
        mock_bt.heat_target_temperature = 21.0
        peer = mock_bt.real_trvs[PEER_ID]
        trv = mock_bt.real_trvs[ENTITY_ID]
        for each in (trv, peer):
            each.commanded_setpoint = 21.0
            each.remember_setpoint_confirmed(21.0, each.remember_setpoint_written(21.0))
        mock_bt.hass.states.get.side_effect = None
        await _report_setpoint(mock_bt, {"temperature": 21.0}, {"temperature": 22.0})
        assert mock_bt.heat_target_temperature == 22.0

        trv.commanded_setpoint = 22.0
        trv.remember_setpoint_confirmed(22.0, trv.remember_setpoint_written(22.0))
        if peer_state not in ("unavailable", "unknown"):
            peer.commanded_setpoint = 22.0
            write_id = peer.remember_setpoint_written(22.0)
            if peer_state == "confirms":
                peer.remember_setpoint_confirmed(22.0, write_id)
        reported = _make_state(attributes={"temperature": 21.0})
        mock_bt.hass.states.get.side_effect = lambda entity_id: (
            _make_state(peer_state, attributes={"temperature": 21.0})
            if entity_id == PEER_ID and peer_state in ("unavailable", "unknown")
            else reported
        )
        event = _make_event(
            mock_bt,
            new_state=reported,
            old_state=_make_state(attributes={"temperature": 22.0}),
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("operates_while_unknown", "expected_target"),
        [
            pytest.param(True, 19.0, id="model_operates_while_unknown"),
            pytest.param(False, 25.0, id="model_is_gone_while_unknown"),
        ],
    )
    async def test_a_peer_reading_unknown_counts_by_its_model(
        self, mock_bt, operates_while_unknown, expected_target
    ):
        """A peer reading ``unknown`` keeps its writes when its model operates so.

        BT writes the peer 25.0 and the peer's state reads ``unknown``. This
        TRV reports 25.0. A model that operates while ``unknown`` took the
        write, so the report is its copy and the room target stays 19.0. On
        any other model the peer is gone, and 25.0 is a turn.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        peer.model_quirks = SimpleNamespace(
            trv_state_unknown_as_available=lambda _host, _entity_id: (
                operates_while_unknown
            )
        )
        reported = _make_state(attributes={"temperature": 25.0})
        mock_bt.hass.states.get.side_effect = lambda entity_id: (
            _make_state(STATE_UNKNOWN, attributes={"temperature": 25.0})
            if entity_id == PEER_ID
            else reported
        )
        event = _make_event(
            mock_bt,
            new_state=reported,
            old_state=_make_state(attributes={"temperature": 22.0}),
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == expected_target

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("peer_moved_on", "expected_target"),
        [
            pytest.param(False, 19.0, id="held_form_of_the_current_write"),
            pytest.param(True, 28.0, id="held_form_of_a_replaced_write"),
        ],
    )
    async def test_a_peers_write_held_in_another_form_is_no_press(
        self, mock_bt, peer_moved_on, expected_target
    ):
        """A copy of the form the peer holds BT's write in is BT's write.

        BT writes the peer 29.0, which the peer holds as 28.0, and this TRV
        then reports 28.0. While 29.0 is the peer's command, 28.0 is that
        write as the peer took it, and the room target stays 19.0. Once BT
        has commanded the peer 30.0, 28.0 answers a replaced command and is
        a turn.
        """
        _add_homematicip_peer(mock_bt)
        peer = mock_bt.real_trvs[PEER_ID]
        peer.commanded_setpoint = 29.0
        peer.remember_setpoint_written(29.0)
        peer.remember_setpoint_confirmed(28.0, peer.confirmed_write_id)
        if peer_moved_on:
            peer.commanded_setpoint = 30.0
            peer.remember_setpoint_written(30.0)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.commanded_setpoint = 22.0
        trv.remember_setpoint_confirmed(22.0, trv.remember_setpoint_written(22.0))
        mock_bt.hass.states.get.side_effect = None

        await _report_setpoint(mock_bt, {"temperature": 22.0}, {"temperature": 28.0})

        assert mock_bt.heat_target_temperature == expected_target

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "copy_under_bt_context",
        [
            pytest.param(False, id="copy_under_its_own_context"),
            pytest.param(True, id="copy_under_bt_context"),
        ],
    )
    async def test_a_copy_the_trv_still_holds_is_no_press_once_the_peer_moved_on(
        self, mock_bt, copy_under_bt_context
    ):
        """A TRV holding the peer's earlier write reports it again, unturned.

        This TRV reports the peer's 25.0, under its own context or inside the
        seconds Home Assistant still stamps BT's, and BT then writes the peer
        26.0, which the peer confirms. This TRV reports 25.0 again beside a
        new temperature reading, and the room target stays 19.0. A turn to
        23.0 afterwards replaces the copy and is adopted.
        """
        peer = _room_with_a_copying_peer(mock_bt)

        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
            under_bt_context=copy_under_bt_context,
        )
        assert mock_bt.heat_target_temperature == 19.0

        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))
        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )
        assert mock_bt.heat_target_temperature == 19.0

        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.5},
            {"temperature": 23.0, "current_temperature": 18.5},
        )
        assert mock_bt.heat_target_temperature == 23.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("held_setpoint", "expected_target"),
        [
            pytest.param(22.0, 25.0, id="held_report_of_another_value_ends_the_copy"),
            pytest.param(25.0, 19.0, id="held_report_of_the_copy_keeps_it"),
        ],
    )
    async def test_a_report_held_off_by_a_cycle_counts_for_the_copy(
        self, mock_bt, held_setpoint, expected_target
    ):
        """A report a control cycle holds off updates the copy all the same.

        This TRV reports the peer's 25.0, then a report a cycle holds off,
        and the peer moves on to 26.0. After a held 22.0 the device no longer
        holds the copy, so 25.0 is a turn back to it. After a held 25.0 it
        still does, so 25.0 is no press.
        """
        peer = _room_with_a_copying_peer(mock_bt)

        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
        )
        held_state = _make_state(
            attributes={"temperature": held_setpoint, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = held_state
        mock_bt.ignore_states = True
        await trigger_trv_change(
            mock_bt,
            _make_event(
                mock_bt,
                new_state=held_state,
                old_state=_make_state(
                    attributes={"temperature": 25.0, "current_temperature": 18.0}
                ),
            ),
        )
        mock_bt.ignore_states = False
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))

        await _report_setpoint(
            mock_bt,
            {"temperature": held_setpoint, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )

        assert mock_bt.heat_target_temperature == expected_target

    @pytest.mark.asyncio
    async def test_a_held_report_the_device_cannot_be_read_from_leaves_the_copy(
        self, mock_bt
    ):
        """An unavailable report's stale setpoint says nothing about the copy.

        This TRV reports the peer's 25.0. A cycle holds off an unavailable
        report that still names 22.0 while the registry already shows the TRV
        back. Once the peer has moved on to 26.0, 25.0 is no press.
        """
        peer = _room_with_a_copying_peer(mock_bt)

        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
        )
        mock_bt.hass.states.get.return_value = _make_state(
            attributes={"temperature": 25.0, "current_temperature": 18.0}
        )
        mock_bt.ignore_states = True
        await trigger_trv_change(
            mock_bt,
            _make_event(
                mock_bt,
                new_state=_make_state(
                    "unavailable",
                    attributes={"temperature": 22.0, "current_temperature": 18.0},
                ),
                old_state=_make_state(
                    attributes={"temperature": 25.0, "current_temperature": 18.0}
                ),
            ),
        )
        mock_bt.ignore_states = False
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))

        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_an_unavailable_event_read_after_recovery_leaves_the_copy(
        self, mock_bt
    ):
        """An unavailable event's stale setpoint does not end the copy.

        This TRV reports the peer's 25.0, and BT moves the peer on to 26.0. An
        unavailable event that still names 22.0 arrives after the registry
        shows the TRV back at 25.0. The TRV repeating 25.0 afterwards is no
        press.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
        )
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))

        mock_bt.hass.states.get.return_value = _make_state(
            attributes={"temperature": 25.0, "current_temperature": 18.0}
        )
        stale = _make_state(
            STATE_UNAVAILABLE,
            attributes={"temperature": 22.0, "current_temperature": 18.0},
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt,
                _make_event(
                    mock_bt,
                    new_state=stale,
                    old_state=_make_state(
                        attributes={"temperature": 25.0, "current_temperature": 18.0}
                    ),
                ),
            )

        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )
        assert mock_bt.heat_target_temperature == 19.0
        assert mock_bt.real_trvs[ENTITY_ID].copied_setpoint == 25.0

    @pytest.mark.asyncio
    async def test_a_held_copy_is_not_read_as_a_turn_at_the_end_of_the_cycle(
        self, mock_bt
    ):
        """A copy held off by a cycle stays a copy when the cycle reads it.

        A cycle holds off this TRV reporting the peer's 25.0 and then the
        device switching off at 22.0, which hides the report at the end of
        the cycle. The peer has moved on to 26.0 by then, and the room target
        stays 19.0.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        reports = [
            (
                _make_state(attributes={"temperature": 22.0}),
                _make_state(attributes={"temperature": 25.0}),
            ),
            (
                _make_state(attributes={"temperature": 25.0}),
                _make_state(HVACMode.OFF, attributes={"temperature": 22.0}),
            ),
        ]
        mock_bt.ignore_states = True
        for old_state, new_state in reports:
            mock_bt.hass.states.get.return_value = new_state
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=new_state, old_state=old_state)
            )
        mock_bt.ignore_states = False
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))

        await read_reports_held_during_cycle(mock_bt)

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_a_turn_read_late_leaves_the_copy_the_device_holds_since(
        self, mock_bt
    ):
        """A turn the end of a cycle reads late does not end a later copy.

        A cycle holds off a turn to 23.0, the peer's 25.0 arriving on this
        TRV, and the device dropping out and returning with 25.0. The peer
        moves on to 26.0 before the cycle ends. The turn becomes the room
        target, and the device repeating 25.0 afterwards is no press.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        gone = _make_state(STATE_UNAVAILABLE, attributes={"temperature": None})
        at_turn = _make_state(attributes={"temperature": 23.0})
        at_copy = _make_state(attributes={"temperature": 25.0})
        mock_bt.hass.states.get.return_value = at_copy
        mock_bt.ignore_states = True
        for old_state, new_state in (
            (_make_state(attributes={"temperature": 22.0}), at_turn),
            (at_turn, at_copy),
            (at_copy, gone),
            (gone, at_copy),
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=new_state, old_state=old_state)
            )
        mock_bt.ignore_states = False
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))

        await read_reports_held_during_cycle(mock_bt)
        assert mock_bt.heat_target_temperature == 23.0

        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )
        assert mock_bt.heat_target_temperature == 23.0

    @pytest.mark.asyncio
    async def test_a_turn_read_late_is_no_copy_of_a_write_that_followed_it(
        self, mock_bt
    ):
        """A turn stays a turn when BT writes the neighbour the same value later.

        A cycle holds off a turn to 25.0 while the peer holds 24.0. BT then
        writes the peer 25.0, this TRV repeats 25.0 and switches off, which
        hides the turn at the end of the cycle. The turn becomes the room
        target.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        peer.commanded_setpoint = 24.0
        at_turn = _make_state(attributes={"temperature": 25.0})
        repeated = _make_state(
            attributes={"temperature": 25.0, "current_temperature": 18.5}
        )
        switched_off = _make_state(HVACMode.OFF, attributes={"temperature": 25.0})
        mock_bt.ignore_states = True

        async def _hold(old_state, new_state):
            mock_bt.hass.states.get.return_value = new_state
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=new_state, old_state=old_state)
            )

        await _hold(_make_state(attributes={"temperature": 22.0}), at_turn)
        peer.commanded_setpoint = 25.0
        await _hold(at_turn, repeated)
        await _hold(repeated, switched_off)
        mock_bt.ignore_states = False

        await read_reports_held_during_cycle(mock_bt)

        assert mock_bt.heat_target_temperature == 25.0

    @pytest.mark.asyncio
    async def test_a_visible_held_turn_is_no_copy_of_a_write_that_followed_it(
        self, mock_bt
    ):
        """A held turn the device still shows stays a turn.

        A cycle holds off a turn to 25.0 while the peer holds 24.0. BT then
        writes the peer 25.0 before the cycle ends. The device still shows
        25.0 when the cycle reads it, and the turn becomes the room target.
        """
        peer = _room_with_a_copying_peer(mock_bt)
        peer.commanded_setpoint = 24.0
        at_turn = _make_state(attributes={"temperature": 25.0})
        mock_bt.hass.states.get.return_value = at_turn
        mock_bt.ignore_states = True
        await trigger_trv_change(
            mock_bt,
            _make_event(
                mock_bt,
                new_state=at_turn,
                old_state=_make_state(attributes={"temperature": 22.0}),
            ),
        )
        mock_bt.ignore_states = False
        peer.commanded_setpoint = 25.0

        await read_reports_held_during_cycle(mock_bt)

        assert mock_bt.heat_target_temperature == 25.0

    @pytest.mark.asyncio
    async def test_a_report_without_a_setpoint_leaves_the_copy(self, mock_bt):
        """A report under BT's context that carries no setpoint ends no copy.

        This TRV reports the peer's 25.0, then a state without a setpoint
        inside the seconds Home Assistant still stamps BT's context. Once the
        peer has moved on to 26.0, the TRV reporting 25.0 again is no press.
        """
        peer = _room_with_a_copying_peer(mock_bt)

        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
        )
        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": None, "current_temperature": 18.0},
            under_bt_context=True,
        )
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))
        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )
        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_a_turn_back_to_a_copy_the_trv_gave_up_is_a_press(self, mock_bt):
        """A copy ends once the TRV reports BT's own write, under any context.

        This TRV reports the peer's 25.0, BT writes the peer 26.0, and this
        TRV then reports its own 22.0 inside the seconds Home Assistant still
        stamps BT's context. A turn back to 25.0 is the user's and is adopted.
        """
        peer = _room_with_a_copying_peer(mock_bt)

        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
        )
        peer.commanded_setpoint = 26.0
        peer.remember_setpoint_confirmed(26.0, peer.remember_setpoint_written(26.0))
        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 22.0, "current_temperature": 18.0},
            under_bt_context=True,
        )
        assert mock_bt.heat_target_temperature == 19.0

        await _report_setpoint(
            mock_bt,
            {"temperature": 22.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.0},
        )
        assert mock_bt.heat_target_temperature == 25.0

    @pytest.mark.asyncio
    async def test_a_turn_beyond_the_range_onto_the_peers_write_is_a_press(
        self, mock_bt
    ):
        """A turn the clamp brings onto the peer's write is still a turn.

        BT holds the peer at its 25.0 maximum. A turn to 27.0 on this TRV
        clamps to 25.0 as well, and the room adopts 25.0.
        """
        _add_homematicip_peer(mock_bt)
        mock_bt.bt_max_temp = 25.0
        mock_bt.real_trvs[PEER_ID].commanded_setpoint = 25.0
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.commanded_setpoint = 22.0
        trv.remember_setpoint_confirmed(22.0, trv.remember_setpoint_written(22.0))
        old_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 27.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.side_effect = None
        mock_bt.hass.states.get.return_value = new_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 25.0

    @pytest.mark.asyncio
    async def test_same_setpoint_not_adopted(self, mock_bt):
        """Setpoint == heat_target_temperature should not trigger adoption."""
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_a_report_of_an_earlier_write_the_device_holds_is_not_a_press(
        self, mock_bt, caplog
    ):
        """A device holding an earlier write of BT's is not read as a press.

        The room target is 24.0, the last command 25.0, and 26.0 is the
        write before it, which the device still holds. A state event that
        only moves the room reading carries 26.0 in both its old and new
        state; that report is BT's own write coming back and leaves the
        room target where it is.
        """
        mock_bt.heat_target_temperature = 24.0
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 25.0
        for _value in (26.0, 25.0):
            mock_bt.real_trvs[ENTITY_ID].remember_setpoint_written(_value)

        old_state = _make_state(
            attributes={"temperature": 26.0, "current_temperature": 21.0}
        )
        new_state = _make_state(
            attributes={"temperature": 26.0, "current_temperature": 21.5}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 21.5, "temperature": 26.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with (
            caplog.at_level(logging.DEBUG),
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 24.0
        assert "decoded TRV target temp changed" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_report_matching_no_write_is_a_press(self, mock_bt):
        """A value BT did not write is a press, whatever the device held.

        With the room target at 24.0, the last command 25.0 and 26.0 the
        write before it, a report of 27.0 is nobody's write and is adopted.
        """
        mock_bt.heat_target_temperature = 24.0
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 25.0
        for _value in (26.0, 25.0):
            mock_bt.real_trvs[ENTITY_ID].remember_setpoint_written(_value)

        old_state = _make_state(
            attributes={"temperature": 26.0, "current_temperature": 21.0}
        )
        new_state = _make_state(
            attributes={"temperature": 27.0, "current_temperature": 21.5}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 21.5, "temperature": 27.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 27.0

    @pytest.mark.asyncio
    async def test_a_report_outside_the_remembered_writes_is_a_press(self, mock_bt):
        """A report outside the remembered writes is a press, unchanged or not.

        The room target is 24.0 and the command 25.0 is the only write on
        record. The device reports 26.0 in both the old and the new state of
        an event that only moves the room reading, and 26.0 is adopted all
        the same: the handler judges the report against the writes it knows,
        not against the previous state. This is why the writes since the
        last confirmation are remembered.
        """
        mock_bt.heat_target_temperature = 24.0
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 25.0
        for _value in (25.0,):
            mock_bt.real_trvs[ENTITY_ID].remember_setpoint_written(_value)

        old_state = _make_state(
            attributes={"temperature": 26.0, "current_temperature": 21.0}
        )
        new_state = _make_state(
            attributes={"temperature": 26.0, "current_temperature": 21.5}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 21.5, "temperature": 26.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 26.0

    @pytest.mark.parametrize(
        ("reported", "room_target"),
        [
            pytest.param(28.0, 20.5, id="device_repeats_the_setpoint_it_held"),
            pytest.param(23.0, 23.0, id="knob_turned_away_from_it"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_setpoint_held_in_place_of_a_write_is_the_writes_echo(
        self, mock_bt, reported, room_target
    ):
        """A device that took a write as a lower setpoint repeats BT's own write.

        The room target is 20.5 and the calibrated write 29.0, which the device
        holds as 28.0. The watchdog gave up on 29.0 with 28.0 reported, so 28.0
        is what the device holds of BT's write. A report that only moves the
        device's reading and carries 28.0 again leaves the room target alone;
        a knob turned from 28.0 to 23.0 is the user's new target.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        mock_bt.heat_target_temperature = 20.5
        trv.commanded_setpoint = 29.0
        trv.remember_setpoint_written(29.0)
        trv.remember_setpoint_confirmed(28.0, trv.confirmed_write_id)

        old_state = _make_state(
            attributes={"temperature": 28.0, "current_temperature": 30.0}
        )
        new_state = _make_state(
            attributes={"temperature": reported, "current_temperature": 30.2}
        )
        mock_bt.hass.states.get.return_value = new_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == room_target

    @pytest.mark.asyncio
    async def test_setpoint_clamped_to_minimum(self, mock_bt):
        """Setpoint below min should be clamped."""
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 3.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 3.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 5.0

    @pytest.mark.asyncio
    async def test_setpoint_clamped_to_maximum_without_cooler(self, mock_bt, caplog):
        """A heating-range clamp without a cooler must not log a cooling target."""
        mock_bt.cool_target_temperature = None
        caplog.set_level(logging.INFO)
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 35.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 35.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 30.0
        assert "does not clear the cooling target" not in caplog.text

    @pytest.mark.asyncio
    async def test_clamped_setpoint_that_is_adopted_is_reported(self, mock_bt, caplog):
        """A clamp that changes BT's target is worth a warning."""
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 35.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 35.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0
        caplog.set_level(logging.WARNING)

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 30.0
        assert "setpoint outside of range" in caplog.text

    @pytest.mark.asyncio
    async def test_clamped_setpoint_that_is_discarded_is_silent(self, mock_bt, caplog):
        """A clamp on a value the handler drops changes nothing to report.

        The clamp pulls the reported value onto the heating target BT already
        holds, so it is BT's own write coming back, not a user's out-of-range
        input.
        """
        mock_bt.heat_target_temperature = 30.0
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 35.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 35.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 30.0
        caplog.set_level(logging.WARNING)

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 30.0
        assert "setpoint outside of range" not in caplog.text

    @pytest.mark.asyncio
    async def test_echo_above_range_logs_the_reported_setpoint(self, mock_bt, caplog):
        """The debug log names what the TRV reported, not BT's clamped view.

        A calibration setpoint above ``bt_max_temp`` comes back verbatim from
        the TRV. Logging only the clamped value would read as if BT had capped
        the setpoint it sent at its own maximum.
        """
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 33.5, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 33.5
        caplog.set_level(logging.DEBUG)

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 19.0
        assert "setpoint change 19.0 -> 33.5 (clamped to 30.0) NOT adopted" in (
            caplog.text
        )
        assert "_new_heating_setpoint: 33.5 (clamped to 30.0)" in caplog.text

    @pytest.mark.asyncio
    async def test_parked_no_off_valve_keeps_the_heating_target(self, mock_bt):
        """A valve resting on its own minimum republishes BT's own write.

        BT parks a no_off valve on the device minimum while it is OFF and
        records that write in ``commanded_setpoint``. The report sits below
        ``bt_min_temp``, so the clamp lifts it onto the configured minimum and
        only the reported value still identifies the write. The ordered pair
        the user configured has to survive the report unchanged.
        """
        mock_bt.bt_hvac_mode = HVACMode.OFF
        mock_bt.hvac_mode = HVACMode.OFF
        mock_bt.bt_min_temp = 20.0
        mock_bt.heat_target_temperature = 21.0
        mock_bt.cool_target_temperature = 24.0
        mock_bt.cooler_entity_id = "climate.test_cooler"
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = True
        trv.commanded_setpoint = 5.0
        old_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.4}
        )
        mock_bt.hass.states.get.return_value = new_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.0
        assert mock_bt.cool_target_temperature == 24.0
        assert mock_bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "min_temp",
        [
            pytest.param(5.0, id="device_minimum"),
            # 41 °F read half a published step inward, on a Fahrenheit system.
            pytest.param((41.5 - 32.0) * 5.0 / 9.0, id="fahrenheit_inward"),
            # A lowest_setpoint quirk raises the floor above the device's own.
            pytest.param(5.5, id="raised_floor"),
        ],
    )
    async def test_settled_no_off_minimum_report_is_adopted_after_shifted_echo(
        self, mock_bt, min_temp
    ):
        """A settled unlocked no-off minimum can be a physical knob turn."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = True
        trv.min_temp = min_temp
        trv.commanded_setpoint = 10.0
        mock_bt.bt_min_temp = 8.0
        mock_bt.target_offset = 2.0
        mock_bt.bt_hvac_mode = HVACMode.HEAT
        trv.hvac_mode = HVACMode.HEAT
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        old_state = _make_state(
            attributes={"temperature": 20.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event, mode_settled=True)

        assert mock_bt.heat_target_temperature == 8.0

    @pytest.mark.asyncio
    async def test_settled_no_off_minimum_report_below_the_room_minimum_is_an_echo(
        self, mock_bt, caplog
    ):
        """Without an offset a no-off device's own minimum stays an echo of the write.

        The device minimum sits below the room's, so the write went out at the
        room minimum and the device reports its own minimum back.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = True
        trv.min_temp = 5.0
        trv.commanded_setpoint = 20.0
        mock_bt.bt_min_temp = 20.0
        mock_bt.heat_target_temperature = 21.0
        mock_bt.target_offset = 0.0
        mock_bt.bt_hvac_mode = HVACMode.HEAT
        trv.hvac_mode = HVACMode.HEAT
        old_state = _make_state(
            attributes={"temperature": 20.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event, mode_settled=True)

        assert mock_bt.heat_target_temperature == 21.0
        assert "setpoint outside of range" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_cooling_owned_minimum_report_stays_an_echo_with_an_offset(
        self, mock_bt
    ):
        """The heating offset does not turn the cooler's bounded echo into a press.

        The device minimum lies below the cooling range, so the cooling write
        went out at the range minimum and the device reports its own minimum.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = True
        trv.min_temp = 5.0
        trv.commanded_setpoint = 16.0
        mock_bt.target_offset = 2.0
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.cool_min_temperature = 16.0
        mock_bt.cool_max_temperature = 35.0
        mock_bt.cool_target_temperature = 25.0
        mock_bt.heat_target_temperature = 19.0
        mock_bt.bt_hvac_mode = HVACMode.HEAT_COOL
        trv.hvac_mode = HVACMode.COOL
        old_state = _make_state(
            state_str="cool",
            attributes={"temperature": 16.0, "current_temperature": 18.0},
        )
        new_state = _make_state(
            state_str="cool",
            attributes={"temperature": 5.0, "current_temperature": 18.0},
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.COOL,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.cooling_owns_dual_role_report",
                return_value=True,
            ),
        ):
            await trigger_trv_change(mock_bt, event, mode_settled=True)

        assert mock_bt.cool_target_temperature == 25.0
        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_a_cooling_turn_drops_the_superseded_setpoints(self, mock_bt):
        """A turn adopted as the cooling target ends the echo of earlier setpoints.

        A later turn back to a setpoint a confirmation replaced is then a
        press, as it is after a heating turn.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.commanded_setpoint = 25.0
        trv.remember_setpoint_written(26.0)
        trv.remember_setpoint_written(25.0)
        trv.remember_setpoint_confirmed(
            25.0, trv.last_setpoint_write_id, superseded_until=60.0
        )
        assert trv.superseded_setpoint_values(0.0) == [26.0]
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt._clamp_inbound_cool_target = lambda value: value
        mock_bt.cool_min_temperature = 16.0
        mock_bt.cool_max_temperature = 35.0
        mock_bt.cool_target_temperature = 25.0
        mock_bt.heat_target_temperature = 19.0
        mock_bt.bt_hvac_mode = HVACMode.HEAT_COOL
        trv.hvac_mode = HVACMode.COOL
        old_state = _make_state(
            state_str="cool",
            attributes={"temperature": 25.0, "current_temperature": 24.0},
        )
        new_state = _make_state(
            state_str="cool",
            attributes={"temperature": 27.0, "current_temperature": 24.0},
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.COOL,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.cooling_owns_dual_role_report",
                return_value=True,
            ),
        ):
            await trigger_trv_change(mock_bt, event, mode_settled=True)

        assert mock_bt.cool_target_temperature == 27.0
        assert trv.superseded_setpoint_values(0.0) == []

    @pytest.mark.asyncio
    async def test_setpoint_blocked_when_off(self, mock_bt):
        """No setpoint adoption when bt_hvac_mode is OFF."""
        mock_bt.bt_hvac_mode = HVACMode.OFF
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_setpoint_adopted_with_the_window_open(self, mock_bt):
        """A turn while the window is open is the room's new target."""
        mock_bt.window_open = True
        mock_bt.contact_open = True
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_setpoint_uses_target_temperature_low_fallback(self, mock_bt):
        """When 'temperature' is missing, 'target_temp_low' is used."""
        old_state = State(
            ENTITY_ID,
            "heat",
            attributes={"target_temp_low": 19.0, "current_temperature": 18.0},
        )
        new_state = State(
            ENTITY_ID,
            "heat",
            attributes={"target_temp_low": 22.0, "current_temperature": 18.0},
        )
        trv_state = State(
            ENTITY_ID,
            "heat",
            attributes={"current_temperature": 18.0, "target_temp_low": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_setpoint_falls_back_when_temperature_is_empty(self, mock_bt):
        """An empty 'temperature' does not hide 'target_temp_low'.

        A TRV running in range mode publishes the key it does not drive as
        None, so the fallback has to survive a present-but-empty attribute.
        """
        old_state = State(
            ENTITY_ID,
            "heat",
            attributes={
                "temperature": None,
                "target_temp_low": 19.0,
                "current_temperature": 18.0,
            },
        )
        new_state = State(
            ENTITY_ID,
            "heat",
            attributes={
                "temperature": None,
                "target_temp_low": 22.0,
                "current_temperature": 18.0,
            },
        )
        mock_bt.hass.states.get.return_value = new_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_knob_target_is_converted_back_from_the_offset(self, mock_bt):
        """A physical target of 22 becomes 21.5 when the offset is 0.5."""
        mock_bt.target_offset = 0.5
        mock_bt._bound_target_to_range = lambda value: value
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.5

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("target_offset", "known", "reported", "expected"),
        [
            (2.0, 30.0, 31.0, 29.0),
            (2.0, 31.0, 31.0, 19.0),
            (2.0, 32.0, 33.0, 19.0),
            (-2.0, 5.0, 4.0, 6.0),
            (-2.0, 3.0, 2.0, 19.0),
        ],
    )
    async def test_offset_echo_detection_uses_shifted_bounds(
        self, mock_bt, target_offset, known, reported, expected
    ):
        """A turn above the room bound differs from a raw or bounded echo."""
        mock_bt.target_offset = target_offset
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = known
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": reported, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        (
            "reported",
            "target_offset",
            "cool_target_temperature",
            "expected",
            "range_warning",
        ),
        [
            (31.0, 2.0, None, 29.0, False),
            (4.0, -2.0, None, 6.0, False),
            (22.0, 0.5, None, 21.5, False),
            (33.0, 2.0, None, 30.0, True),
            (4.0, 2.0, None, 5.0, True),
            (6.0, 2.0, None, 5.0, True),
            (36.0, -2.0, None, 30.0, True),
            (7.0, -2.0, None, 9.0, False),
            (27.0, 2.0, 24.0, 23.5, False),
            (24.0, -2.0, 24.0, 23.5, False),
        ],
    )
    async def test_knob_offset_is_removed_before_bounds(
        self,
        mock_bt,
        caplog,
        reported,
        target_offset,
        cool_target_temperature,
        expected,
        range_warning,
    ):
        """An offset report is converted before range and cooling limits."""
        mock_bt.target_offset = target_offset
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        if cool_target_temperature is not None:
            mock_bt.cooler_entity_id = "climate.cooler"
            mock_bt.cool_target_temperature = cool_target_temperature
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": reported, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == expected
        assert ("setpoint outside of range" in caplog.text) is range_warning
        if cool_target_temperature is not None:
            assert mock_bt.cool_target_temperature == cool_target_temperature

    @pytest.mark.asyncio
    async def test_knob_turn_up_under_the_cooling_cap_does_not_lower_the_target(
        self, mock_bt
    ):
        """Turning the knob up leaves the heating target where it was or raises it.

        With heat 21, cool 22 and an offset of +2 the TRV holds 21.5. A turn to
        22 decodes to 20 by the offset alone, and the next cycle would write
        21.5 back over the turn.
        """
        mock_bt.heat_target_temperature = 21.0
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.cool_target_temperature = 22.0
        mock_bt.bt_target_temperature_step = 0.5
        mock_bt.target_offset = 2.0
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 21.5
        old_state = _make_state(
            attributes={"temperature": 21.5, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature >= 21.0
        assert mock_bt.cool_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_calibrated_knob_turn_without_a_cooler_decodes_by_the_offset(
        self, mock_bt
    ):
        """A turn up from a calibrated write is decoded by the offset alone.

        With no cooler nothing caps the target, so a report above the written
        setpoint is the heating target plus the offset, even when that lies
        below the target selected before.
        """
        mock_bt.heat_target_temperature = 21.0
        mock_bt.cooler_entity_id = None
        mock_bt.cool_target_temperature = None
        mock_bt.target_offset = 1.0
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 18.0
        old_state = _make_state(
            attributes={"temperature": 18.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 18.0

    @pytest.mark.asyncio
    async def test_knob_turn_down_from_the_saturated_target_is_written_back(
        self, mock_bt
    ):
        """A turn down from a target the offset pushed past the maximum is decoded
        by the offset and written to the TRV as the turn.
        """
        mock_bt.heat_target_temperature = 30.0
        mock_bt.target_offset = 2.0
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        mock_bt.real_trvs[ENTITY_ID].advanced.update(
            {
                "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                "calibration_mode": CalibrationMode.NO_CALIBRATION,
            }
        )
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 30.0
        old_state = _make_state(
            attributes={"temperature": 30.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 28.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 26.0
        payload = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)
        assert payload is not None
        assert payload["temperature"] == 28.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("target", "target_offset", "commanded", "reported", "expected"),
        [
            # 29 + 3 is held at the room's maximum of 30, so a turn up by
            # 0.5 K decodes as 27.5 by the full offset.
            (29.0, 3.0, 30.0, 30.5, 29.5),
            # 6 - 3 is held at the room's minimum of 5, so a turn down by
            # 0.5 K decodes as 7.5 by the full offset.
            (6.0, -3.0, 5.0, 4.5, 5.5),
        ],
    )
    async def test_knob_turn_from_a_saturated_target_keeps_its_direction(
        self, mock_bt, target, target_offset, commanded, reported, expected
    ):
        """A turn from a target the room's range held short of the offset moves
        the target the way the knob turned.
        """
        mock_bt.heat_target_temperature = target
        mock_bt.target_offset = target_offset
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp = 4.0
        trv.max_temp = 35.0
        trv.commanded_setpoint = commanded
        old_state = _make_state(
            attributes={"temperature": commanded, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": reported, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == expected

    @pytest.mark.asyncio
    async def test_cooler_sync_keeps_cooltemp_above_target(self, mock_bt):
        """A reported target that already clears the cool target is taken as is."""
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = 25.0
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0
        assert mock_bt.cool_target_temperature == 25.0
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature

    @pytest.mark.asyncio
    async def test_adopted_target_is_capped_below_the_cool_target(self, mock_bt):
        """A knob turn onto the cool target is capped one step below it.

        The TRV speaks for the heating channel only, so the cool target keeps the
        value the user set on the cooler.
        """
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = 22.0  # equal to the reported target
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.5
        assert mock_bt.cool_target_temperature == 22.0  # untouched
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature

    @pytest.mark.asyncio
    async def test_negative_offset_report_does_not_raise_cool_target(self, mock_bt):
        """Negative offsets still keep the displayed heating target below cooling."""
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = 24.0
        mock_bt.target_offset = -2.0
        mock_bt.bt_target_temperature_step = 0.5
        mock_bt._bound_target_to_range = lambda value: (
            BetterThermostat._bound_target_to_range(mock_bt, value)
        )

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 24.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 24.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.cool_target_temperature == 24.0
        assert mock_bt.heat_target_temperature == 23.5
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature

    @pytest.mark.asyncio
    async def test_adopted_target_above_cool_target_is_capped(self, mock_bt, caplog):
        """A knob turn past the cool target yields to it and says so.

        The knob is turned to 24.0 while the cooler holds 22.5, so the heating
        target stops one step below the cool target instead of pushing it up.
        """
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = 22.5
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 24.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 24.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        caplog.set_level(logging.INFO)
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0
        assert mock_bt.cool_target_temperature == 22.5  # untouched
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature
        assert (
            "reported setpoint 24.00 does not clear the cooling target 22.50"
            in caplog.text
        )
        assert "keeping 22.00" in caplog.text
        levels = {
            record.levelno
            for record in caplog.records
            if "cooling target" in record.getMessage()
        }
        assert levels == {logging.INFO}

    @pytest.mark.asyncio
    async def test_no_legal_value_below_cool_target_costs_one_step(self, mock_bt):
        """At the range minimum the cool target yields, but only by one step.

        With the cool target on bt_min_temp no heating value below it exists, so
        the cap stops at the minimum and the ordering fallback lifts the cool
        target one step — not the full distance to the reported value.
        """
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = 5.0
        mock_bt.bt_min_temp = 5.0
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 5.0
        assert mock_bt.cool_target_temperature == 5.5
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature

    @pytest.mark.asyncio
    async def test_a_range_narrowed_above_the_cool_target_moves_it_further(
        self, mock_bt
    ):
        """A cool target below the minimum is the one case that moves further.

        The range is recomputed from the children, so it can end up above a
        target already in place. The cap holds the heating setpoint at the
        minimum and the ordering fallback then lifts the cool target clear of
        it, which takes more than one step.
        """
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = 10.0
        mock_bt.bt_min_temp = 20.0
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 20.0
        assert mock_bt.cool_target_temperature == 20.5
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature

    @pytest.mark.asyncio
    async def test_cooler_sync_survives_unset_cooltemp(self, mock_bt):
        """An unset cool target does not break adoption of the heat target.

        A cooler that has not reported a setpoint yet leaves
        ``cool_target_temperature`` at None, and the handler runs in a background
        task where an exception would abandon the adoption half-done.
        """
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.cool_target_temperature = None
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0
        assert mock_bt.cool_target_temperature is None
        mock_bt.async_write_ha_state.assert_called()
        mock_bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_off_system_mode_sets_off_at_minimum(self, mock_bt):
        """no_off_system_mode + setpoint==min_temp → OFF."""
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 5.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_no_off_system_mode_press_to_minimum_keeps_an_off_room_off(
        self, mock_bt, caplog
    ):
        """A press to the minimum in a room that is already off leaves it off."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = True
        trv.min_temp = 5.0
        mock_bt.bt_hvac_mode = HVACMode.OFF
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 5.0},
        )

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with (
            caplog.at_level(logging.DEBUG),
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.OFF
        assert "interpreting as heating OFF" not in caplog.text

    @pytest.mark.asyncio
    async def test_no_off_system_mode_sets_heat_above_minimum(self, mock_bt):
        """no_off_system_mode: setpoint above min_temp while BT is OFF switches to HEAT."""
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        mock_bt.bt_hvac_mode = HVACMode.OFF  # start as OFF
        old_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 20.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 20.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 5.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.parametrize(
        ("room_mode", "commanded", "reported", "ignore_trv_states"),
        [
            pytest.param(HVACMode.HEAT, 5.0, 5.0, False, id="own_minimum_echoed"),
            pytest.param(HVACMode.HEAT, 19.0, 5.0, True, id="ignored_turn_down"),
            pytest.param(HVACMode.OFF, 5.0, 20.0, True, id="ignored_turn_up"),
        ],
    )
    @pytest.mark.asyncio
    async def test_no_off_system_mode_keeps_the_room_mode_on_a_report_that_is_no_press(
        self, mock_bt, room_mode, commanded, reported, ignore_trv_states
    ):
        """A setpoint BT wrote itself, or one reported while BT ignores the device, keeps the mode."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["no_off_system_mode"] = True
        trv.min_temp = 5.0
        trv.commanded_setpoint = commanded
        trv.ignore_trv_states = ignore_trv_states
        mock_bt.bt_hvac_mode = room_mode
        old_state = _make_state(
            attributes={"temperature": commanded, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": reported, "current_temperature": 18.2}
        )
        mock_bt.hass.states.get.return_value = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.2, "temperature": reported},
        )

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == room_mode

    @pytest.mark.asyncio
    async def test_a_routine_no_off_report_in_a_room_with_a_cooler_requests_no_cycle(
        self, mock_bt
    ):
        """A device without an off mode repeating its setpoint leaves a heating room as it is.

        A heating room with a cooler holds HEAT and publishes HEAT_COOL. A
        routine report of the setpoint the device already holds names the mode
        the room is in, so it moves nothing and requests no control cycle.
        """
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 20.0
        mock_bt.map_on_hvac_mode = HVACMode.HEAT_COOL
        mock_bt.bt_hvac_mode = HVACMode.HEAT
        mock_bt.heat_target_temperature = 20.0
        mock_bt.cool_target_temperature = 25.0
        routine = {"temperature": 20.0, "current_temperature": 18.0}
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.hass.states.get.return_value = _make_state(
            state_str="heat", attributes=routine
        )
        event = _make_event(
            mock_bt,
            new_state=_make_state(attributes=routine),
            old_state=_make_state(attributes=routine),
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT
        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_off_wakeup_is_capped_without_a_tie_break(self, mock_bt):
        """A no_off wakeup against a cool target with room below it needs no fallback.

        The mode is still OFF while the setpoint is adopted, so the ordering
        check is gated out for the whole event. The cap alone has to keep the
        two targets apart, and it does because it keys off the configured
        cooler rather than the live mode.
        """
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        mock_bt.bt_hvac_mode = HVACMode.OFF
        mock_bt.hvac_mode = HVACMode.OFF
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.cool_target_temperature = 22.0
        mock_bt.bt_target_temperature_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 24.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 24.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 5.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT
        assert mock_bt.hvac_mode == HVACMode.OFF
        assert mock_bt.heat_target_temperature == 21.5
        assert mock_bt.cool_target_temperature == 22.0
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature

    @pytest.mark.asyncio
    async def test_no_off_wakeup_keeps_targets_separated(self, mock_bt, caplog):
        """A no_off valve waking the group up still separates the two targets.

        The group is OFF while the setpoint is adopted, so the mode is not
        HEAT_COOL yet and the ordering check cannot bite. The same event then
        resolves the mode to HEAT_COOL, and with the cool target sitting on
        ``bt_min_temp`` the adopted heat target lands on that very value.

        That is the corner where the kept value equals the target it yielded to,
        so the annunciation is pinned here too: it may only claim that the report
        did not clear the cooling target, never that the kept value ends up below
        it.
        """
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        mock_bt.bt_hvac_mode = HVACMode.OFF
        mock_bt.cooler_entity_id = "climate.cooler"
        mock_bt.cool_target_temperature = 5.0
        mock_bt.bt_min_temp = 5.0
        mock_bt.bt_target_temperature_step = 0.5
        _bind_cooler_hvac_mode(mock_bt)

        old_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 5.0

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        caplog.set_level(logging.INFO)
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT
        assert mock_bt.hvac_mode == HVACMode.HEAT_COOL
        assert mock_bt.heat_target_temperature == 5.0
        assert mock_bt.cool_target_temperature == 5.5
        assert mock_bt.heat_target_temperature < mock_bt.cool_target_temperature
        assert (
            "reported setpoint 22.00 does not clear the cooling target 5.00, "
            "keeping 5.00" in caplog.text
        )
        levels = {
            record.levelno
            for record in caplog.records
            if "does not clear the cooling target" in record.getMessage()
        }
        assert levels == {logging.INFO}
        assert "to stay below cooling target" not in caplog.text


class TestTargetTempBasedSync:
    """User-initiated TRV setpoint changes must propagate to BT.

    Even when calibration is TARGET_TEMP_BASED. Device-side echoes within step
    distance of BT's known values are still suppressed.
    """

    def _set_target_temperature_based(self, mock_bt):
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration"] = (
            CalibrationOutput.TARGET_TEMP_BASED
        )

    @pytest.mark.asyncio
    async def test_user_change_picked_up(self, mock_bt):
        """User raises TRV from 19.0 to 22.0 — heat_target_temperature follows."""
        self._set_target_temperature_based(mock_bt)
        mock_bt.heat_target_temperature = 19.0
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0

        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 22.0},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_echo_within_step_suppressed(self, mock_bt):
        """Device echoes 21.3 after BT wrote 21.0 (step=0.5) — treated as echo."""
        self._set_target_temperature_based(mock_bt)
        mock_bt.heat_target_temperature = 21.0
        mock_bt.bt_target_temperature_step = 0.5
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 21.0
        mock_bt.real_trvs[ENTITY_ID].target_temp_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 21.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 21.3, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 21.3},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    async def test_change_at_one_step_is_user(self, mock_bt):
        """Change equal to one full step is a user change, not an echo."""
        self._set_target_temperature_based(mock_bt)
        mock_bt.heat_target_temperature = 21.0
        mock_bt.bt_target_temperature_step = 0.5
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 21.0
        mock_bt.real_trvs[ENTITY_ID].target_temp_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 21.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 21.5, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 21.5},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.5

    @pytest.mark.asyncio
    async def test_user_change_after_echo_not_suppressed(self, mock_bt):
        """A user change following a device echo is still adopted.

        Setup mimics the post-echo state: BT wrote 21.0, device echoed
        21.3 (within step), so the TRV's currently-published state is 21.3.
        The user then dials to 21.5. ``_old_heating_setpoint`` is 21.3 (the
        echo), not a BT-written value — it must not feed into echo detection.
        """
        self._set_target_temperature_based(mock_bt)
        mock_bt.heat_target_temperature = 21.0
        mock_bt.bt_target_temperature_step = 0.5
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 21.0
        mock_bt.real_trvs[ENTITY_ID].target_temp_step = 0.5

        old_state = _make_state(
            attributes={"temperature": 21.3, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 21.5, "current_temperature": 18.0}
        )
        trv_state = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 21.5},
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 21.5


# ---------------------------------------------------------------------------
# 6. Control queue trigger
# ---------------------------------------------------------------------------


class TestControlQueueTrigger:
    """Tests for final control-queue triggering."""

    @pytest.mark.asyncio
    async def test_main_change_triggers_queue(self, mock_bt):
        """_main_change=True should request a control cycle."""
        trv_state = _make_state(
            attributes={
                "current_temperature": 18.0,
                "temperature": 19.0,
                "hvac_action": "idle",
            }
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_action = HVACAction.HEATING

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        mock_bt.control_queue_task.put_nowait.assert_called_once()
        mock_bt.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_change_still_writes_state(self, mock_bt):
        """Even without _main_change, async_write_ha_state() is called."""
        trv_state = _make_state(
            attributes={"current_temperature": 18.0, "temperature": 19.0}
        )
        mock_bt.hass.states.get.return_value = trv_state

        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        mock_bt.async_write_ha_state.assert_called_once()
        mock_bt.control_queue_task.put_nowait.assert_not_called()


# ---------------------------------------------------------------------------
# 7. convert_inbound_states
# ---------------------------------------------------------------------------


class TestConvertInboundStates:
    """Tests for convert_inbound_states()."""

    def test_none_attributes_raises_typeerror(self, mock_bt):
        """Raise TypeError when state.attributes is None."""
        state = MagicMock(spec=State)
        state.attributes = None
        state.state = "heat"
        with pytest.raises(TypeError):
            convert_inbound_states(mock_bt, ENTITY_ID, state)

    def test_none_state_value_raises_typeerror(self, mock_bt):
        """Raise TypeError when state.state is None."""
        state = MagicMock(spec=State)
        state.attributes = {"temperature": 20}
        state.state = None
        with pytest.raises(TypeError):
            convert_inbound_states(mock_bt, ENTITY_ID, state)

    def test_off_mode_returned(self, mock_bt):
        """Return HVACMode.OFF for an OFF state."""
        state = _make_state(state_str="off")
        with patch(
            "custom_components.better_thermostat.events.trv.mode_remap",
            return_value=HVACMode.OFF,
        ):
            result = convert_inbound_states(mock_bt, ENTITY_ID, state)
        assert result == HVACMode.OFF

    def test_heat_mode_returned(self, mock_bt):
        """Return HVACMode.HEAT for a HEAT state."""
        state = _make_state(state_str="heat")
        with patch(
            "custom_components.better_thermostat.events.trv.mode_remap",
            return_value=HVACMode.HEAT,
        ):
            result = convert_inbound_states(mock_bt, ENTITY_ID, state)
        assert result == HVACMode.HEAT

    @pytest.mark.parametrize(
        ("hvac_modes", "reported"),
        [
            pytest.param([HVACMode.OFF, HVACMode.HEAT], "heat", id="heat_only"),
            pytest.param(
                [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO], "heat", id="heat_and_auto"
            ),
            pytest.param(
                [HVACMode.OFF, HVACMode.HEAT, HVACMode.HEAT_COOL],
                "heat",
                id="both_spellings",
            ),
            pytest.param(
                [HVACMode.OFF, HVACMode.HEAT, HVACMode.HEAT_COOL],
                "heat_cool",
                id="both_spellings_reporting_heat_cool",
            ),
            pytest.param(
                [HVACMode.OFF, HVACMode.HEAT_COOL], "heat_cool", id="heat_cool_only"
            ),
        ],
    )
    def test_a_reported_heating_mode_is_carried_through(
        self, mock_bt, hvac_modes, reported
    ):
        """A device reporting that it heats yields HEAT, not nothing.

        The remap runs for real here: its result is the only thing this
        function judges, and a value it does not carry on leaves the whole
        mode adoption downstream without an input.
        """
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = list(hvac_modes)
        state = _make_state(state_str=reported)

        assert convert_inbound_states(mock_bt, ENTITY_ID, state) == HVACMode.HEAT

    @pytest.mark.parametrize(
        "hvac_modes",
        [
            pytest.param([HVACMode.OFF, HVACMode.HEAT], id="heat_only"),
            pytest.param(
                [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO], id="heat_and_auto"
            ),
            pytest.param(
                [HVACMode.OFF, HVACMode.HEAT, HVACMode.HEAT_COOL], id="both_spellings"
            ),
            pytest.param([HVACMode.OFF, HVACMode.HEAT_COOL], id="heat_cool_only"),
        ],
    )
    def test_a_reported_off_is_carried_through(self, mock_bt, hvac_modes):
        """The off direction reaches the entity for every offered set."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = list(hvac_modes)
        state = _make_state(state_str="off")

        assert convert_inbound_states(mock_bt, ENTITY_ID, state) == HVACMode.OFF

    def test_a_swapped_heat_cool_device_reporting_heat_cool_heats(self, mock_bt):
        """A swapped device whose heating mode is heat_cool reports it as HEAT.

        Better Thermostat writes heat_cool to such a device, so switching it
        back on at the panel has to reach the adoption as heating.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["heat_auto_swapped"] = True
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
        state = _make_state(state_str="heat_cool")

        assert convert_inbound_states(mock_bt, ENTITY_ID, state) == HVACMode.HEAT

    def test_an_unswapped_device_reporting_auto_is_ignored(self, mock_bt):
        """A reported AUTO without the swap option reaches the adoption as no mode.

        AUTO names the device's heating mode only when the swap option says
        so; without it the report is ambiguous and must neither switch the
        room off nor on.
        """
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [
            HVACMode.OFF,
            HVACMode.HEAT,
            HVACMode.AUTO,
        ]
        state = _make_state(state_str="auto")

        assert convert_inbound_states(mock_bt, ENTITY_ID, state) is None

    def test_unsupported_mode_returns_none(self, mock_bt):
        """Return None for unsupported HVAC modes like COOL."""
        state = _make_state(state_str="cool")
        with patch(
            "custom_components.better_thermostat.events.trv.mode_remap",
            return_value=HVACMode.COOL,
        ):
            result = convert_inbound_states(mock_bt, ENTITY_ID, state)
        assert result is None

    def test_heat_cool_mode_returns_none(self, mock_bt):
        """Only OFF and HEAT leave the decoder.

        Translating a device's own spelling of its heating mode into HEAT is
        the remap's job, which the tests running the real remap pin. The mode
        adoption downstream relies on this function carrying nothing else on:
        it only ever sees OFF, HEAT or nothing.
        """
        state = _make_state(state_str="heat_cool")
        with patch(
            "custom_components.better_thermostat.events.trv.mode_remap",
            return_value=HVACMode.HEAT_COOL,
        ):
            result = convert_inbound_states(mock_bt, ENTITY_ID, state)
        assert result is None


# ---------------------------------------------------------------------------
# 8. convert_outbound_states
# ---------------------------------------------------------------------------


class TestConvertOutboundStates:
    """Tests for convert_outbound_states()."""

    def test_local_based_calibration_payload(self, mock_bt):
        """LOCAL_BASED produces payload with local_temperature_calibration."""
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration"] = (
            CalibrationOutput.LOCAL_BASED
        )
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                return_value=2.5,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.HEAT,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)

        assert result is not None
        assert result["local_temperature_calibration"] == 2.5
        assert result["temperature"] == 19.0
        assert result["system_mode"] == HVACMode.HEAT

    def test_target_temperature_based_payload(self, mock_bt):
        """TARGET_TEMP_BASED produces payload with calculated setpoint."""
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration"] = (
            CalibrationOutput.TARGET_TEMP_BASED
        )
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration_mode"] = (
            CalibrationMode.DEFAULT
        )
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_setpoint",
                return_value=21.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.HEAT,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)

        assert result is not None
        assert "local_temperature_calibration" not in result
        assert result["temperature"] == 21.0

    def test_no_calibration_mode_uses_target(self, mock_bt):
        """NO_CALIBRATION mode uses heat_target_temperature directly."""
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration"] = (
            CalibrationOutput.TARGET_TEMP_BASED
        )
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration_mode"] = (
            CalibrationMode.NO_CALIBRATION
        )
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with patch(
            "custom_components.better_thermostat.events.trv.mode_remap",
            return_value=HVACMode.HEAT,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)

        assert result is not None
        assert result["temperature"] == mock_bt.heat_target_temperature

    def test_none_calibration_type_fallback(self, mock_bt):
        """None calibration type falls back to heat_target_temperature without calibration."""
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration"] = None
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with patch(
            "custom_components.better_thermostat.events.trv.mode_remap",
            return_value=HVACMode.HEAT,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)

        assert result is not None
        assert result["temperature"] == mock_bt.heat_target_temperature
        assert "local_temperature_calibration" not in result

    def test_off_mode_no_system_modes_uses_min_temperature(self, mock_bt):
        """When hvac_modes is None → no system mode → OFF uses min_temp."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = None
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.OFF,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result is not None
        assert result["temperature"] == 5.0
        assert result["system_mode"] is None

    def test_no_off_system_mode_flag(self, mock_bt, caplog):
        """no_off_system_mode + OFF → min_temp, system_mode=None."""
        caplog.set_level(logging.DEBUG)
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.OFF,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result is not None
        assert result["temperature"] == 5.0
        assert result["system_mode"] is None
        assert "sending 5.0°C to the TRV" in caplog.text

    def test_off_mode_not_in_hvac_modes(self, mock_bt):
        """OFF not in hvac_modes → min_temp, system_mode=None."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.HEAT]
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.OFF,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result is not None
        assert result["temperature"] == 5.0
        assert result["system_mode"] is None

    def test_off_offered_in_the_device_spelling_switches_the_device_off(self, mock_bt):
        """A list naming its modes ``HVACMode.OFF`` still offers OFF.

        The cache holds the device's own spelling, so the min_temp
        substitution must not fire for a device that does offer OFF.
        """
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = ["HVACMode.OFF", "HVACMode.HEAT"]
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.OFF,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result is not None
        assert result["system_mode"] == HVACMode.OFF
        assert result["temperature"] == 19.0

    def test_no_off_in_the_device_spelling_still_uses_min_temperature(self, mock_bt):
        """A device genuinely without OFF keeps taking the min_temp path."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = ["HVACMode.HEAT"]
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                return_value=0.0,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.OFF,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result is not None
        assert result["temperature"] == 5.0
        assert result["system_mode"] is None

    def test_unsupported_mode_suppresses_system_mode_but_keeps_setpoint(self, mock_bt):
        """A mode the device does not offer drops out of the payload.

        The real mode_remap runs here; the setpoint must survive the
        suppressed mode write.
        """
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [
            HVACMode.AUTO,
            HVACMode.COOL,
            HVACMode.OFF,
        ]
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with patch(
            "custom_components.better_thermostat.events.trv.calculate_calibration_local",
            return_value=0.0,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT_COOL)

        assert result is not None
        assert result["system_mode"] is None
        assert result["temperature"] == mock_bt.heat_target_temperature

    def test_swapped_device_in_a_cooler_room_is_switched_on(self, mock_bt):
        """A room-level HEAT_COOL reaches a swapped radiator as its own mode."""
        mock_bt.cooler_entity_id = "climate.the_ac"
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.OFF, HVACMode.AUTO]
        mock_bt.real_trvs[ENTITY_ID].advanced["heat_auto_swapped"] = True
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with patch(
            "custom_components.better_thermostat.events.trv.calculate_calibration_local",
            return_value=0.0,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT_COOL)

        assert result is not None
        assert result["system_mode"] == HVACMode.AUTO
        assert result["temperature"] == mock_bt.heat_target_temperature

    def test_off_without_off_in_mode_list_still_substitutes_min_temperature(
        self, mock_bt
    ):
        """OFF stays exempt from the clamp so the min-temperature branch fires."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.AUTO, HVACMode.HEAT]
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with patch(
            "custom_components.better_thermostat.events.trv.calculate_calibration_local",
            return_value=0.0,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result == {
            "temperature": 5.0,
            "local_temperature": 18.0,
            "system_mode": None,
            "local_temperature_calibration": 0.0,
        }

    def test_off_with_no_off_system_mode_flag_still_substitutes_min_temperature(
        self, mock_bt
    ):
        """The no_off_system_mode path is unaffected by the clamp."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0

        with patch(
            "custom_components.better_thermostat.events.trv.calculate_calibration_local",
            return_value=0.0,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.OFF)

        assert result is not None
        assert result["temperature"] == 5.0
        assert result["system_mode"] is None

    def test_exception_returns_none(self, mock_bt):
        """Internal exception → None returned."""
        mock_bt.real_trvs[ENTITY_ID].advanced["calibration"] = (
            CalibrationOutput.LOCAL_BASED
        )

        with (
            patch(
                "custom_components.better_thermostat.events.trv.calculate_calibration_local",
                side_effect=ValueError("test error"),
            ),
            patch(
                "custom_components.better_thermostat.events.trv.mode_remap",
                return_value=HVACMode.HEAT,
            ),
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)

        assert result is None


# ---------------------------------------------------------------------------
# 6. Grouped-TRV mode adoption (quorum-gated OFF)
# ---------------------------------------------------------------------------

GRP_IDS = ["climate.grp_trv1", "climate.grp_trv2", "climate.grp_trv3"]


def _grp_state(entity_id, state_str, temperature=19.0, current=18.0):
    """Build an HA State for a grouped-TRV test member."""
    return State(
        entity_id,
        state_str,
        attributes={"current_temperature": current, "temperature": temperature},
    )


def _make_group_bt(entity_ids, *, no_off=False, bt_hvac_mode=HVACMode.HEAT):
    """Build a mock BetterThermostat controlling several TRVs.

    Mirrors the single-TRV ``mock_bt`` fixture but with an arbitrary number of
    members so the group-quorum logic can be exercised.
    """
    bt = ThermostatStandIn()
    bt.kernel_state = running_kernel_state()
    bt.hass = MagicMock()
    # climate entities publish no unit attribute, so every temperature read off
    # a TRV state resolves through the system unit.
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.device_name = "Grouped Thermostat"
    bt.bt_hvac_mode = bt_hvac_mode
    bt.map_on_hvac_mode = HVACMode.HEAT
    bt.heat_target_temperature = 19.0
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.cool_min_temperature = None
    bt.cool_max_temperature = None
    bt.cool_target_temperature = 25.0
    bt.bt_target_temperature_step = 0.5
    bt.room_temperature = 18.0
    bt.window_open = False
    bt.door_open = False
    bt.contact_open = False
    bt.tolerance = 0.3
    bt.startup_running = False
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    bt.bt_update_lock = False
    bt.cooler_entity_id = None
    bt.ignore_states = False
    bt.context = MagicMock()
    bt.async_write_ha_state = MagicMock()
    bt.hvac_mode = bt_hvac_mode
    bt._enforce_cool_above_heat = lambda **kwargs: (
        BetterThermostat._enforce_cool_above_heat(bt, **kwargs)
    )
    bt._clamp_inbound_heat_target = lambda v: (
        BetterThermostat._clamp_inbound_heat_target(bt, v)
    )
    bt.all_trvs = [{"advanced": {CONF_HOMEMATICIP: False}} for _ in entity_ids]

    bt.real_trvs = {
        eid: trv_record(
            entity_id=eid,
            hvac_mode=HVACMode.HEAT,
            hvac_modes=[HVACMode.OFF, HVACMode.HEAT],
            min_temp=5.0,
            max_temp=30.0,
            current_temperature=18.0,
            commanded_setpoint=19.0,
            last_hvac_mode="heat",
            target_temperature_received=True,
            system_mode_received=True,
            calibration_received=True,
            calibration=None,
            last_calibration=0.0,
            ignore_trv_states=False,
            model="SomeModel",
            hvac_action=HVACAction.HEATING,
            valve_position=50,
            advanced={
                "calibration": CalibrationOutput.LOCAL_BASED,
                "calibration_mode": CalibrationMode.DEFAULT,
                "no_off_system_mode": no_off,
                "heat_auto_swapped": False,
                "child_lock": False,
            },
        )
        for eid in entity_ids
    }
    return bt


def _install_states(bt, states):
    """Route ``bt.hass.states.get`` to a per-entity mapping."""
    bt.hass.states.get.side_effect = states.get


class TestGroupedModeAdoption:
    """Quorum-gated OFF adoption for BT instances with several TRVs."""

    @pytest.mark.asyncio
    async def test_group_off_not_adopted_when_others_heat(self):
        """One valve reporting off must not switch a heating group off."""
        trigger, other1, other2 = GRP_IDS
        bt = _make_group_bt(GRP_IDS)
        _install_states(
            bt,
            {
                trigger: _grp_state(trigger, "off"),
                other1: _grp_state(other1, "heat"),
                other2: _grp_state(other2, "heat"),
            },
        )
        bt.real_trvs[trigger].hvac_mode = "heat"
        bt.real_trvs[trigger].last_hvac_mode = "heat"

        event = _make_event(
            bt,
            new_state=_grp_state(trigger, "off"),
            old_state=_grp_state(trigger, "heat"),
            entity_id=trigger,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(bt, event)

        assert bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_group_off_adopted_when_all_off(self):
        """The group switches off only when every member reports off."""
        trigger = GRP_IDS[0]
        bt = _make_group_bt(GRP_IDS)
        _install_states(bt, {eid: _grp_state(eid, "off") for eid in GRP_IDS})
        bt.real_trvs[trigger].hvac_mode = "heat"
        bt.real_trvs[trigger].last_hvac_mode = "heat"

        event = _make_event(
            bt,
            new_state=_grp_state(trigger, "off"),
            old_state=_grp_state(trigger, "heat"),
            entity_id=trigger,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(bt, event)

        assert bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_group_on_adopted_from_single_valve(self):
        """A single valve turning on still switches the whole group on."""
        trigger, other1, other2 = GRP_IDS
        bt = _make_group_bt(GRP_IDS, bt_hvac_mode=HVACMode.OFF)
        _install_states(
            bt,
            {
                trigger: _grp_state(trigger, "heat"),
                other1: _grp_state(other1, "off"),
                other2: _grp_state(other2, "off"),
            },
        )
        bt.real_trvs[trigger].hvac_mode = "off"
        bt.real_trvs[trigger].last_hvac_mode = "off"

        event = _make_event(
            bt,
            new_state=_grp_state(trigger, "heat"),
            old_state=_grp_state(trigger, "off"),
            entity_id=trigger,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(bt, event)

        assert bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_single_trv_off_still_adopted(self):
        """A single-TRV instance adopts its only valve's off report."""
        only = "climate.solo_trv"
        bt = _make_group_bt([only])
        _install_states(bt, {only: _grp_state(only, "off")})
        bt.real_trvs[only].hvac_mode = "heat"
        bt.real_trvs[only].last_hvac_mode = "heat"

        event = _make_event(
            bt,
            new_state=_grp_state(only, "off"),
            old_state=_grp_state(only, "heat"),
            entity_id=only,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(bt, event)

        assert bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_group_knob_turn_stays_below_the_cool_target(self):
        """A knob turn on one member of a group with a cooler stays below cool.

        The cool target sits on ``bt_min_temp``, so the cap has no legal value
        below it and the ordering fallback has to separate the two targets.
        """
        trigger, other1, other2 = GRP_IDS
        bt = _make_group_bt(GRP_IDS, bt_hvac_mode=HVACMode.HEAT)
        bt.cooler_entity_id = "climate.ac"
        # A heating room with a cooler publishes heat_cool.
        bt.map_on_hvac_mode = HVACMode.HEAT_COOL
        bt.hvac_mode = HVACMode.HEAT_COOL
        bt.cool_target_temperature = 5.0
        bt.bt_min_temp = 5.0
        bt.bt_target_temperature_step = 0.5
        _install_states(
            bt,
            {
                trigger: _grp_state(trigger, "heat", temperature=22.0),
                other1: _grp_state(other1, "heat"),
                other2: _grp_state(other2, "heat"),
            },
        )
        bt.real_trvs[trigger].hvac_mode = "heat"

        event = _make_event(
            bt,
            new_state=_grp_state(trigger, "heat", temperature=22.0),
            old_state=_grp_state(trigger, "heat", temperature=19.0),
            entity_id=trigger,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=None,
        ):
            await trigger_trv_change(bt, event)

        assert bt.heat_target_temperature == 5.0
        assert bt.cool_target_temperature == 5.5
        assert bt.heat_target_temperature < bt.cool_target_temperature


class TestGroupedNoOffAdoption:
    """Quorum-gated OFF for no_off_system_mode groups (min_temp means off)."""

    _IDS = ["climate.hm_trv1", "climate.hm_trv2"]

    @pytest.mark.asyncio
    async def test_no_off_group_not_off_when_other_above_minimum(self):
        """One no_off valve at min_temp must not switch the group off."""
        trigger, other = self._IDS
        bt = _make_group_bt(self._IDS, no_off=True, bt_hvac_mode=HVACMode.HEAT)
        _install_states(
            bt,
            {
                trigger: _grp_state(trigger, "heat", temperature=5.0),
                other: _grp_state(other, "heat", temperature=20.0),
            },
        )
        bt.real_trvs[trigger].hvac_mode = "heat"  # keep HVAC-mode block a no-op

        event = _make_event(
            bt,
            new_state=_grp_state(trigger, "heat", temperature=5.0),
            old_state=_grp_state(trigger, "heat", temperature=19.0),
            entity_id=trigger,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=None,
        ):
            await trigger_trv_change(bt, event)

        assert bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_no_off_group_off_when_all_at_minimum(self):
        """The group switches off when every no_off member is at min_temp."""
        trigger, other = self._IDS
        bt = _make_group_bt(self._IDS, no_off=True, bt_hvac_mode=HVACMode.HEAT)
        _install_states(
            bt,
            {
                trigger: _grp_state(trigger, "heat", temperature=5.0),
                other: _grp_state(other, "heat", temperature=5.0),
            },
        )
        bt.real_trvs[trigger].hvac_mode = "heat"

        event = _make_event(
            bt,
            new_state=_grp_state(trigger, "heat", temperature=5.0),
            old_state=_grp_state(trigger, "heat", temperature=19.0),
            entity_id=trigger,
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=None,
        ):
            await trigger_trv_change(bt, event)

        assert bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_no_off_below_bt_min_detected_via_raw_setpoint(self, mock_bt):
        """A no_off report below bt_min_temp is still OFF (compared pre-clamp).

        The setpoint is clamped up to bt_min_temp for BT state, but OFF
        detection must compare the device's raw report against its own
        min_temp; a device whose min_temp is below bt_min_temp is not missed.
        """
        mock_bt.bt_min_temp = 5.0
        mock_bt.real_trvs[ENTITY_ID].min_temp = 4.0
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = True
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"

        new_state = _make_state(state_str="heat", attributes={"temperature": 4.0})
        mock_bt.hass.states.get.return_value = new_state

        event = _make_event(
            mock_bt,
            new_state=new_state,
            old_state=_make_state(state_str="heat", attributes={"temperature": 19.0}),
        )
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=None,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.OFF


class TestDualRoleEntityReports:
    """Reports from a device named as both the thermostat and the cooler.

    Such a device publishes one setpoint for two targets. The mode it reports
    is the statement about which target a press on its own controls meant, and
    what either channel wrote is not a press at all.
    """

    @pytest.fixture
    def shared_bt(self, mock_bt):
        """Make the tracked thermostat the configured cooler as well."""
        mock_bt.cooler_entity_id = ENTITY_ID
        mock_bt.bt_hvac_mode = HVACMode.HEAT
        mock_bt.hvac_mode = HVACMode.HEAT_COOL
        mock_bt.heat_target_temperature = 20.0
        mock_bt.cool_target_temperature = 24.0
        mock_bt._cooler_last_sent = {"temperature": SentCommand(24.0, 0.0)}
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = [
            HVACMode.OFF,
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
        ]
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 20.0
        mock_bt._clamp_inbound_cool_target = lambda v: (
            BetterThermostat._clamp_inbound_cool_target(mock_bt, v)
        )
        mock_bt._enforce_heat_below_cool = lambda **kwargs: (
            BetterThermostat._enforce_heat_below_cool(mock_bt, **kwargs)
        )
        return mock_bt

    @staticmethod
    async def _report(
        bt, *, device_mode, reported_temperature, previous_temperature, step=None
    ):
        """Drive one device report through the real TRV handler.

        ``step`` is the setpoint step the device publishes, if any.
        """
        published = {} if step is None else {"target_temp_step": step}
        old_state = _make_state(
            state_str=device_mode,
            attributes={
                "temperature": previous_temperature,
                "current_temperature": 22.0,
                **published,
            },
        )
        new_state = _make_state(
            state_str=device_mode,
            attributes={
                "temperature": reported_temperature,
                "current_temperature": 22.0,
                **published,
            },
        )
        # trigger_trv_change reads the state machine rather than the event's
        # new_state for the device's own mode, so both carry the report.
        bt.hass.states.get.return_value = new_state
        # BT already holds the mode and the internal temperature the device
        # reports, so the report under test carries a setpoint and nothing
        # else, and a requested control cycle is the setpoint's doing.
        bt.real_trvs[ENTITY_ID].hvac_mode = device_mode
        bt.real_trvs[ENTITY_ID].current_temperature = 22.0
        event = _make_event(bt, new_state=new_state, old_state=old_state)
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(bt, event)

    @pytest.mark.asyncio
    async def test_shared_entity_reads_the_cooling_channel_write_as_an_echo(
        self, shared_bt
    ):
        """The cooling channel's own setpoint read back moves no target.

        The device reports the cooling target the cooling channel just wrote to
        it. Read as a press, it would drag the heating target up to just below
        the cooling one, which is the heating setpoint moving on its own the
        moment the room switches to cooling.
        """
        await self._report(
            shared_bt,
            device_mode="cool",
            reported_temperature=24.0,
            previous_temperature=20.0,
        )

        assert shared_bt.heat_target_temperature == 20.0
        assert shared_bt.cool_target_temperature == 24.0
        shared_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_shared_entity_bounds_a_cooling_press_by_the_cooling_range(
        self, shared_bt
    ):
        """A press the cooling channel owns is held to the cooling range.

        A second head narrows the heating range below the shared device's own
        maximum, which still bounds the cooling channel.
        """
        shared_bt.bt_max_temp = 26.0
        shared_bt.cool_max_temperature = 31.0

        await self._report(
            shared_bt,
            device_mode="cool",
            reported_temperature=29.0,
            previous_temperature=24.0,
        )

        assert shared_bt.cool_target_temperature == 29.0
        assert shared_bt.heat_target_temperature == 20.0

    @pytest.mark.asyncio
    async def test_shared_entity_files_a_press_under_the_cooling_channel_while_it_cools(
        self, shared_bt
    ):
        """A press on the remote while the unit cools names the cool target."""
        await self._report(
            shared_bt,
            device_mode="cool",
            reported_temperature=26.0,
            previous_temperature=24.0,
        )

        assert shared_bt.cool_target_temperature == 26.0
        assert shared_bt.heat_target_temperature == 20.0
        shared_bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_shared_entity_files_a_press_under_the_heating_channel_while_it_heats(
        self, shared_bt
    ):
        """A press on the remote while the unit heats names the heat target."""
        await self._report(
            shared_bt,
            device_mode="heat",
            reported_temperature=21.0,
            previous_temperature=20.0,
        )

        assert shared_bt.heat_target_temperature == 21.0
        assert shared_bt.cool_target_temperature == 24.0
        shared_bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_shared_entity_follows_the_latch_while_the_reported_mode_lags(
        self, shared_bt
    ):
        """A cooling setpoint written before its mode is still cooling's.

        The cooling channel writes the setpoint first and the mode second, so
        the report of that setpoint arrives while the device still names the
        mode it is leaving.
        """
        shared_bt._cooler_last_sent = {"hvac_mode_decided": HVACMode.COOL}

        await self._report(
            shared_bt,
            device_mode="heat",
            reported_temperature=26.0,
            previous_temperature=20.0,
        )

        assert shared_bt.cool_target_temperature == 26.0
        assert shared_bt.heat_target_temperature == 20.0
        shared_bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_shared_entity_reads_an_earlier_heating_write_as_an_echo(
        self, shared_bt
    ):
        """A shared device holding an earlier heating write moves no target.

        The heating channel wrote 22.0 and then 20.0; the device still holds
        22.0. Its report of 22.0 while it heats is BT's own write coming
        back, so neither target moves.
        """
        for _value in (22.0, 20.0):
            shared_bt.real_trvs[ENTITY_ID].remember_setpoint_written(_value)

        await self._report(
            shared_bt,
            device_mode="heat",
            reported_temperature=22.0,
            previous_temperature=22.0,
        )

        assert shared_bt.heat_target_temperature == 20.0
        assert shared_bt.cool_target_temperature == 24.0
        shared_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.parametrize(
        ("cool_target_temperature", "held", "pressed"),
        [(24.3, 24.0, 25.0), (24.7, 25.0, 24.0)],
    )
    @pytest.mark.asyncio
    async def test_shared_entity_press_toward_an_off_grid_cool_target_is_adopted(
        self, shared_bt, cool_target_temperature, held, pressed
    ):
        """One press toward an off-grid cool target names the cool target.

        The device holds the cool target on its own grid, so a single press
        from there toward the target lands less than a step from it.
        """
        shared_bt.real_trvs[ENTITY_ID].target_temp_step = 1.0
        shared_bt.cool_target_temperature = cool_target_temperature
        shared_bt._cooler_last_sent = {
            "temperature": SentCommand(cool_target_temperature, 0.0)
        }

        await self._report(
            shared_bt,
            device_mode="cool",
            reported_temperature=pressed,
            previous_temperature=held,
            step=1.0,
        )

        assert shared_bt.cool_target_temperature == pressed
        assert shared_bt.heat_target_temperature == 20.0
        shared_bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.parametrize(
        ("cool_target_temperature", "held"), [(24.3, 24.0), (24.7, 25.0)]
    )
    @pytest.mark.parametrize("send_cache_primed", [True, False])
    @pytest.mark.asyncio
    async def test_shared_entity_reads_an_off_grid_cooling_write_as_an_echo(
        self, shared_bt, cool_target_temperature, held, send_cache_primed
    ):
        """An off-grid cool target the device holds on its grid moves nothing."""
        shared_bt.real_trvs[ENTITY_ID].target_temp_step = 1.0
        shared_bt.cool_target_temperature = cool_target_temperature
        shared_bt._cooler_last_sent = (
            CoolerSendCache(temperature=SentCommand(cool_target_temperature, 0.0))
            if send_cache_primed
            else CoolerSendCache()
        )

        await self._report(
            shared_bt,
            device_mode="cool",
            reported_temperature=held,
            previous_temperature=20.0,
            step=1.0,
        )

        assert shared_bt.cool_target_temperature == cool_target_temperature
        assert shared_bt.heat_target_temperature == 20.0
        shared_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.parametrize(
        ("pressed", "adopted"),
        [
            pytest.param(76.0, True, id="one_degree_above_the_write"),
            pytest.param(75.0, False, id="the_write"),
        ],
    )
    @pytest.mark.asyncio
    async def test_shared_entity_reads_a_fahrenheit_cooling_write_on_whole_degrees(
        self, shared_bt, pressed, adopted
    ):
        """A °F device that publishes no step holds the cooling write on whole °F.

        The cooling channel sends a cool target of 24 °C as 75 °F and caches
        the 23.89 °C it sent. A press to 76 °F, 24.44 °C, is a whole degree
        away from that write, and it lies within half a Celsius degree of the
        24 °C the cache would round to on the room's own 0.5 °C grid.
        """
        shared_bt.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        shared_bt._cooler_last_sent = {
            "temperature": SentCommand((75.0 - 32.0) * 5.0 / 9.0, 0.0)
        }

        await self._report(
            shared_bt,
            device_mode="cool",
            reported_temperature=pressed,
            previous_temperature=75.0,
        )

        assert shared_bt.heat_target_temperature == 20.0
        if adopted:
            assert shared_bt.cool_target_temperature == pytest.approx(24.44, abs=0.01)
        else:
            assert shared_bt.cool_target_temperature == 24.0

    @pytest.mark.asyncio
    async def test_a_distinct_trv_setpoint_matching_the_cool_target_is_still_adopted(
        self, mock_bt
    ):
        """A radiator that is not the cooler keeps the narrow echo set.

        Its setpoint is never written by the cooling channel, so a knob turn
        that lands on the cooling target is a press like any other.
        """
        mock_bt.cooler_entity_id = "climate.split_unit"
        mock_bt.heat_target_temperature = 19.0
        mock_bt.cool_target_temperature = 24.0
        mock_bt._cooler_last_sent = {"temperature": SentCommand(24.0, 0.0)}
        mock_bt.bt_max_temp = 30.0
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 19.0
        mock_bt.real_trvs[ENTITY_ID].max_temp = 30.0

        await self._report(
            mock_bt,
            device_mode="heat",
            reported_temperature=24.0,
            previous_temperature=19.0,
        )

        assert mock_bt.heat_target_temperature == 23.5
        mock_bt.control_queue_task.put_nowait.assert_called_once()


# ---------------------------------------------------------------------------
# Outage report through the entity's listener
# ---------------------------------------------------------------------------


def _prepare_outage_room(bt, *, with_peer: bool):
    """Make ``bt`` a room whose head ``ENTITY_ID`` has just gone off the air.

    With ``with_peer`` a second head that is still on the air shares the room.
    The stand-in carries what the listener in climate.py reads before it hands
    the event on, and collects the handler it hands it to.
    """
    if with_peer:
        _add_homematicip_peer(bt)
    unavailable = State(ENTITY_ID, "unavailable")
    peer_state = State(
        PEER_ID, "heat", attributes={"current_temperature": 20.0, "temperature": 19.0}
    )
    bt.hass.states.get.side_effect = lambda entity_id: (
        unavailable if entity_id == ENTITY_ID else peer_state
    )
    bt.in_maintenance = False
    bt.devices_errors = list[str]()
    bt.devices_states = dict[str, dict[str, object]]()
    bt.clock = FakeClock()
    # The entity has subscribed to its TRVs' state changes.
    bt._async_unsub_state_changed = MagicMock()
    # The listener looks for TRVs startup went ahead without before it reads
    # the report; every head here was set up by startup.
    bt._trvs_initializing = set()
    bt._initialize_arrived_trvs = lambda: BetterThermostat._initialize_arrived_trvs(bt)
    spawned = []
    bt._spawn_owned = lambda coro, name=None: spawned.append(coro)
    return unavailable, spawned


class TestOutageReportThroughTheListener:
    """The report of a head going off the air, from the listener to the handler.

    ``BetterThermostat._trigger_trv_change`` receives the state change and
    hands it to ``trigger_trv_change``, whose outage branch drops the head's
    internal temperature and lets the first reading after the outage past the
    debounce. The two run together here, with the real availability check in
    front of the handler, because that is the way the report arrives.
    """

    @pytest.mark.parametrize(
        "with_peer", [True, False], ids=["one_of_two_heads", "the_only_head"]
    )
    @pytest.mark.asyncio
    async def test_the_outage_report_reaches_the_handler(self, mock_bt, with_peer):
        """A head that goes off the air stops counting as a live reading.

        Its last internal temperature is dropped, and its first reading after
        the outage is taken without waiting out the debounce, whether or not
        the room has another head.
        """
        unavailable, spawned = _prepare_outage_room(mock_bt, with_peer=with_peer)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.last_internal_sensor_change = dt_util.now()
        recovered = _make_state(attributes={"current_temperature": 21.0})
        routed_states = mock_bt.hass.states.get.side_effect

        with (
            patch("custom_components.better_thermostat.utils.watcher.ir"),
            patch(
                "custom_components.better_thermostat.climate."
                "check_and_update_degraded_mode",
                AsyncMock(),
            ),
            patch(
                "custom_components.better_thermostat.events.trv.request_control_cycle"
            ),
        ):
            await BetterThermostat._trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=unavailable)
            )
            for handler in spawned:
                await handler
            spawned.clear()

            assert trv.current_temperature is None
            assert trv.accept_next_internal_temperature is True

            mock_bt.hass.states.get.side_effect = lambda entity_id: (
                recovered if entity_id == ENTITY_ID else routed_states(entity_id)
            )
            await BetterThermostat._trigger_trv_change(
                mock_bt,
                _make_event(mock_bt, new_state=recovered, old_state=unavailable),
            )
            for handler in spawned:
                await handler

        assert trv.current_temperature == 21.0


# ---------------------------------------------------------------------------
# Reading a turned-away internal temperature again after the debounce
# ---------------------------------------------------------------------------


class TestInternalRereadAfterTheDebounce:
    """A head reading the debounce turned away is read again once it is over."""

    T0 = dt_util.now()

    def _prepare(self, mock_bt, *, state, current=18.0):
        """Hold a head whose last accepted reading came at ``T0``."""
        mock_bt.is_removed = False
        mock_bt.hass.loop = asyncio.get_running_loop()
        mock_bt.hass.states.get.return_value = state
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = current
        trv.last_internal_sensor_change = self.T0
        return trv

    def _start(self, mock_bt, trv):
        """Arm the reread and return the work it hands to the entity."""
        work: list[Coroutine[object, object, None]] = []
        mock_bt.task_manager.create_task = MagicMock(
            side_effect=lambda coro, **kwargs: work.append(coro) or MagicMock()
        )
        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        (coro,) = work
        return coro

    async def _run(self, coro, clock, timers, firings):
        """Run the reread, firing each timer it arms at the next clock value."""
        with (
            patch(
                "custom_components.better_thermostat.events.trv.dt_util.now",
                side_effect=lambda: clock[0],
            ),
            patch(
                "custom_components.better_thermostat.events.trv.async_call_later",
                side_effect=lambda _hass, delay, cb: (
                    timers.append((delay, cb)) or MagicMock()
                ),
            ),
        ):
            task = asyncio.ensure_future(coro)
            for at, before in firings:
                for _ in range(3):
                    await asyncio.sleep(0)
                before()
                clock[0] = at
                timers[-1][1](at)
            await asyncio.wait_for(task, 1.0)

    @pytest.mark.asyncio
    async def test_the_reread_is_pending_while_its_task_exists(self, mock_bt):
        """A second turned-away reading arms no second reread."""
        trv = self._prepare(mock_bt, state=None)
        coro = self._start(mock_bt, trv)

        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)

        coro.close()
        assert trv.internal_reread_pending is True
        mock_bt.task_manager.create_task.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_closed_task_manager_leaves_no_reread_pending(self, mock_bt):
        """A reread the entity can no longer start does not block later ones."""
        trv = self._prepare(mock_bt, state=None)
        mock_bt.task_manager = TaskManager()
        mock_bt.task_manager.cancel_all()

        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)

        assert trv.internal_reread_pending is False
        mock_bt.task_manager = MagicMock()
        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        (call,) = mock_bt.task_manager.create_task.call_args_list
        call.args[0].close()

    @pytest.mark.asyncio
    async def test_a_reread_cancelled_before_it_starts_is_not_pending(self, mock_bt):
        """A task cancelled before its coroutine runs still releases the flag."""
        trv = self._prepare(mock_bt, state=None)
        mock_bt.task_manager = TaskManager()

        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        assert trv.internal_reread_pending is True
        cancelled = mock_bt.task_manager.cancel_all()
        await asyncio.gather(*cancelled, return_exceptions=True)
        await asyncio.sleep(0)

        assert [task.cancelled() for task in cancelled] == [True]
        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.internal_reread_pending is False
        mock_bt.task_manager = MagicMock()
        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        (call,) = mock_bt.task_manager.create_task.call_args_list
        call.args[0].close()

    @pytest.mark.asyncio
    async def test_an_eagerly_finished_reread_is_not_pending(self, mock_bt):
        """A reread that runs to its end while its task is created is over.

        Home Assistant starts background tasks eagerly, so a reread whose
        interval is already over finishes inside the call that creates it.
        """
        trv = self._prepare(mock_bt, state=None)
        trv.last_internal_sensor_change = self.T0 - timedelta(minutes=1)
        hass = MagicMock()
        hass.async_create_background_task = lambda coro, name: create_eager_task(
            coro, name=name
        )
        mock_bt.task_manager = TaskManager(hass)

        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)

        assert [task.done() for task in mock_bt.task_manager.tasks] == [True]
        await asyncio.sleep(0)
        assert trv.internal_reread_pending is False
        mock_bt.task_manager = MagicMock()
        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        (call,) = mock_bt.task_manager.create_task.call_args_list
        call.args[0].close()

    @pytest.mark.asyncio
    async def test_a_finished_reread_leaves_the_next_one_pending(self, mock_bt):
        """The done callback of a reread that ran does not release a newer one.

        The callback runs a loop turn after the coroutine has cleared the
        flag, and a reread armed in between holds the flag on its own.
        """
        trv = self._prepare(mock_bt, state=None)
        trv.last_internal_sensor_change = None
        first_task = MagicMock()
        mock_bt.task_manager.create_task = MagicMock(return_value=first_task)
        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        (first_call,) = mock_bt.task_manager.create_task.call_args_list
        await first_call.args[0]
        (done_callback,) = first_task.add_done_callback.call_args.args

        mock_bt.task_manager.create_task = MagicMock(return_value=MagicMock())
        _read_internal_temperature_later(mock_bt, trv, ENTITY_ID, 5)
        done_callback(first_task)

        assert trv.internal_reread_pending is True
        mock_bt.task_manager.create_task.call_args.args[0].close()

    @pytest.mark.asyncio
    async def test_a_reading_is_taken_once_the_interval_is_over(self, mock_bt):
        """The reading still on the head when the interval ends is applied.

        The cycle it asks for answers the report that carried the reading.
        """
        state = _make_state(attributes={"current_temperature": 23.9})
        trv = self._prepare(mock_bt, state=state)
        clock = [self.T0 + timedelta(seconds=1)]
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)
        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await self._run(
                coro, clock, timers, [(self.T0 + timedelta(seconds=5), lambda: None)]
            )

        assert timers[0][0] == pytest.approx(4.0)
        assert trv.current_temperature == pytest.approx(23.9)
        assert trv.internal_reread_pending is False
        request.assert_called_once_with(mock_bt, origin=state.context)

    @pytest.mark.parametrize("diverging", [0.0, None])
    async def test_an_offset_that_waited_for_the_read_is_computed(
        self, mock_bt, diverging
    ):
        """The head is back at the stored reading when the interval ends."""
        state = _make_state(attributes={"current_temperature": 18.0})
        trv = self._prepare(mock_bt, state=state)
        clock = [self.T0 + timedelta(seconds=1)]
        coro = self._start(mock_bt, trv)
        with (
            patch(
                "custom_components.better_thermostat.events.trv.request_control_cycle"
            ) as request,
            patch(
                "custom_components.better_thermostat.events.trv.diverging_offset",
                return_value=diverging,
            ),
        ):
            await self._run(
                coro, clock, [], [(self.T0 + timedelta(seconds=5), lambda: None)]
            )

        assert trv.internal_reread_pending is False
        if diverging is None:
            request.assert_not_called()
        else:
            request.assert_called_once_with(mock_bt, origin=state.context)

    @pytest.mark.asyncio
    async def test_the_sensor_fallback_room_follows_the_reading(self, mock_bt):
        """Under SENSOR_FALLBACK the room the control law reads moves with it.

        The fallback takes the room from the stored TRV readings, so the
        reading read again is the room temperature of the cycle it requests.
        """
        trv = self._prepare(
            mock_bt, state=_make_state(attributes={"current_temperature": 23.9})
        )
        _set_control_mode(mock_bt, ControlMode.SENSOR_FALLBACK)
        assert effective_room_temperature(mock_bt) == pytest.approx(18.0)
        clock = [self.T0 + timedelta(seconds=1)]
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)
        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await self._run(
                coro, clock, timers, [(self.T0 + timedelta(seconds=5), lambda: None)]
            )

        assert effective_room_temperature(mock_bt) == pytest.approx(23.9)
        request.assert_called_once_with(mock_bt, origin=ANY)

    @pytest.mark.asyncio
    async def test_an_unavailable_head_restores_no_reading(self, mock_bt):
        """A head that went away keeps its invalidated reading.

        The attributes an unavailable state still carries are not a live
        temperature.
        """
        trv = self._prepare(
            mock_bt,
            state=_make_state("unavailable", {"current_temperature": 23.9}),
            current=None,
        )
        clock = [self.T0 + timedelta(seconds=1)]
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)
        await self._run(
            coro, clock, timers, [(self.T0 + timedelta(seconds=5), lambda: None)]
        )

        assert trv.current_temperature is None

    @pytest.mark.asyncio
    async def test_a_reading_accepted_meanwhile_moves_the_deadline(self, mock_bt):
        """The interval runs from the latest accepted reading.

        A reading that bypasses the debounce while the reread waits starts a
        new interval; the reading after it is taken only once that is over.
        """
        trv = self._prepare(
            mock_bt, state=_make_state(attributes={"current_temperature": 23.9})
        )
        clock = [self.T0 + timedelta(seconds=1)]
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)
        seen_at_first_deadline = []

        def _bypass():
            trv.current_temperature = 21.0
            trv.last_internal_sensor_change = self.T0 + timedelta(seconds=4)

        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ):
            await self._run(
                coro,
                clock,
                timers,
                [
                    (self.T0 + timedelta(seconds=5), _bypass),
                    (
                        self.T0 + timedelta(seconds=9),
                        lambda: seen_at_first_deadline.append(trv.current_temperature),
                    ),
                ],
            )

        assert seen_at_first_deadline == [21.0]
        assert [round(delay, 3) for delay, _cb in timers] == [4.0, 4.0]
        assert trv.current_temperature == pytest.approx(23.9)

    @pytest.mark.parametrize("unchanged", [18.0, 127.0], ids=["same", "marker"])
    @pytest.mark.asyncio
    async def test_a_reading_that_changes_nothing_requests_no_cycle(
        self, mock_bt, unchanged
    ):
        """The reread controls the room only on a new, plausible reading.

        A head still reporting the value it was accepted with, or a marker
        value such as AVM's 127 °C, leaves the stored reading in place.
        """
        trv = self._prepare(
            mock_bt, state=_make_state(attributes={"current_temperature": unchanged})
        )
        clock = [self.T0 + timedelta(seconds=1)]
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)
        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await self._run(
                coro, clock, timers, [(self.T0 + timedelta(seconds=5), lambda: None)]
            )

        assert trv.current_temperature == 18.0
        assert trv.last_internal_sensor_change == self.T0
        request.assert_not_called()

    @pytest.mark.parametrize("how", ["entity_removed", "head_replaced"])
    @pytest.mark.asyncio
    async def test_a_head_that_left_the_room_meanwhile_is_not_read(self, mock_bt, how):
        """A reread outliving its entity or its head writes to neither.

        The reading belongs to the head object the debounce turned it away
        from; once the entity is removed, or a reload has put a new object
        in its place, it is no longer the room's to apply.
        """
        trv = self._prepare(
            mock_bt, state=_make_state(attributes={"current_temperature": 23.9})
        )
        replacement = trv_record(entity_id=ENTITY_ID, current_temperature=18.0)
        clock = [self.T0 + timedelta(seconds=1)]
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)

        def _leave():
            if how == "entity_removed":
                mock_bt.is_removed = True
            else:
                mock_bt.real_trvs[ENTITY_ID] = replacement

        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await self._run(
                coro, clock, timers, [(self.T0 + timedelta(seconds=5), _leave)]
            )

        assert trv.current_temperature == 18.0
        assert replacement.current_temperature == 18.0
        assert trv.internal_reread_pending is False
        request.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_timer_firing_after_the_cancel_does_nothing(self, mock_bt):
        """A reread cancelled in the loop turn its timer fires in ends quietly.

        Cancelling the task cancels the wait at once, while the timer is
        cancelled only once the task runs again; a timer due in between
        finds the wait already over.
        """
        trv = self._prepare(
            mock_bt, state=_make_state(attributes={"current_temperature": 23.9})
        )
        timers: list[_ArmedTimer] = []
        coro = self._start(mock_bt, trv)
        with (
            patch(
                "custom_components.better_thermostat.events.trv.dt_util.now",
                return_value=self.T0 + timedelta(seconds=1),
            ),
            patch(
                "custom_components.better_thermostat.events.trv.async_call_later",
                side_effect=lambda _hass, delay, cb: (
                    timers.append((delay, cb)) or MagicMock()
                ),
            ),
        ):
            task = asyncio.ensure_future(coro)
            for _ in range(3):
                await asyncio.sleep(0)
            task.cancel()
            timers[-1][1](self.T0 + timedelta(seconds=5))
            await asyncio.gather(task, return_exceptions=True)

        assert task.cancelled()
        assert trv.current_temperature == 18.0
        assert trv.internal_reread_pending is False


# ---------------------------------------------------------------------------
# Stored spellings of the advanced boolean options
# ---------------------------------------------------------------------------


class TestStoredFlagSpellings:
    """An older entry's ``"false"`` reads as off, as the options flow saves it."""

    @pytest.mark.asyncio
    async def test_a_stored_false_child_lock_lets_the_mode_change_through(
        self, mock_bt
    ):
        """A device whose child lock is stored as ``"false"`` is not locked."""
        mock_bt.real_trvs[ENTITY_ID].advanced["child_lock"] = "false"
        trv_state = _make_state(
            state_str="off",
            attributes={"current_temperature": 18.0, "temperature": 19.0},
        )
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].hvac_mode = "heat"
        event = _make_event(
            mock_bt, new_state=trv_state, old_state=_make_state(state_str="heat")
        )

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == "off"

    @pytest.mark.asyncio
    async def test_a_stored_false_homematicip_keeps_the_short_window(self, mock_bt):
        """Only a valve marked HomematicIP waits out its radio duty cycle."""
        mock_bt.real_trvs[ENTITY_ID].advanced[CONF_HOMEMATICIP] = "false"
        mock_bt.real_trvs[ENTITY_ID].last_internal_sensor_change = dt_util.now() - (
            timedelta(seconds=30)
        )
        trv_state = _make_state(attributes={"current_temperature": 20.0})
        mock_bt.hass.states.get.return_value = trv_state
        mock_bt.real_trvs[ENTITY_ID].current_temperature = 18.0
        mock_bt.real_trvs[ENTITY_ID].calibration_received = True
        mock_bt.real_trvs[ENTITY_ID].calibration = None
        event = _make_event(mock_bt, new_state=trv_state, old_state=trv_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 20.0

    @pytest.mark.asyncio
    async def test_a_stored_false_no_off_minimum_setpoint_does_not_switch_off(
        self, mock_bt
    ):
        """A device that can switch off does not read its minimum as OFF."""
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = "false"
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        old_state = _make_state(
            attributes={"temperature": 19.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 5.0},
        )
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_a_stored_false_no_off_setpoint_leaves_an_off_room_off(self, mock_bt):
        """A setpoint a device reports while the room is off is neither adopted
        nor read as turning the room on.
        """
        mock_bt.real_trvs[ENTITY_ID].advanced["no_off_system_mode"] = "false"
        target_before = mock_bt.heat_target_temperature
        mock_bt.real_trvs[ENTITY_ID].min_temp = 5.0
        mock_bt.bt_hvac_mode = HVACMode.OFF
        old_state = _make_state(
            attributes={"temperature": 5.0, "current_temperature": 18.0}
        )
        new_state = _make_state(
            attributes={"temperature": 20.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = _make_state(
            state_str="heat",
            attributes={"current_temperature": 18.0, "temperature": 20.0},
        )
        mock_bt.real_trvs[ENTITY_ID].commanded_setpoint = 5.0
        event = _make_event(mock_bt, new_state=new_state, old_state=old_state)

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert (mock_bt.bt_hvac_mode, mock_bt.heat_target_temperature) == (
            HVACMode.OFF,
            target_before,
        )


# ---------------------------------------------------------------------------
# Reports of heads the room no longer drives, or that stay silent
# ---------------------------------------------------------------------------


class TestReportsOfHeadsNotInTheRoom:
    """A report of a head the room no longer drives leaves the room alone."""

    @pytest.mark.asyncio
    async def test_a_head_no_longer_tracked_changes_nothing(self, mock_bt):
        """A head removed from the room requests no cycle and publishes nothing.

        Its listener can still deliver a report after a reconfigure dropped
        it from the room.
        """
        trv_state = _make_state("off", attributes={"current_temperature": 23.0})
        mock_bt.hass.states.get.return_value = trv_state
        tracked = mock_bt.real_trvs[ENTITY_ID]

        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=trv_state, entity_id=PEER_ID)
            )

        request.assert_not_called()
        mock_bt.async_write_ha_state.assert_not_called()
        assert mock_bt.real_trvs == {ENTITY_ID: tracked}
        assert tracked.current_temperature == 18.0
        assert mock_bt.bt_hvac_mode == HVACMode.HEAT


class TestHeadsThatStayOffTheAir:
    """A head that stays without a reading keeps the room on its last decision."""

    @pytest.mark.asyncio
    async def test_a_repeated_outage_report_keeps_the_next_reading_open(self, mock_bt):
        """An outage report re-arms the debounce bypass and re-evaluates the room.

        That holds as well for a head whose reading an earlier outage report
        has already dropped.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = None
        trv.accept_next_internal_temperature = False
        unavailable = _make_state("unavailable", {"current_temperature": 18.0})
        mock_bt.hass.states.get.return_value = unavailable

        event = _make_event(mock_bt, new_state=unavailable)
        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            await trigger_trv_change(mock_bt, event)

        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.current_temperature is None
        assert trv.accept_next_internal_temperature is True
        request.assert_called_once_with(mock_bt, origin=event.context)
        mock_bt.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_head_that_keeps_reporting_no_reading_requests_one_cycle(
        self, mock_bt
    ):
        """Only the report that drops the internal temperature changes the room.

        Later reports that still carry none leave the room as the first one
        left it, and the reading that finally arrives is taken at once.
        """
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.last_internal_sensor_change = dt_util.now()
        gap = State(ENTITY_ID, "heat", attributes={"temperature": 19.0})
        mock_bt.hass.states.get.return_value = gap

        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ) as request:
            for _ in range(2):
                await trigger_trv_change(
                    mock_bt, _make_event(mock_bt, new_state=gap, old_state=gap)
                )
            assert request.call_count == 1
            assert trv.current_temperature is None

            reading = _make_state(attributes={"current_temperature": 18.5})
            mock_bt.hass.states.get.return_value = reading
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=reading, old_state=gap)
            )

        assert trv.current_temperature == 18.5


# ---------------------------------------------------------------------------
# A mode command the room withdrew before the device confirmed it
# ---------------------------------------------------------------------------


class TestWithdrawnModeCommand:
    """A withdrawn mode is still recognised when the device applies it late."""

    @pytest.mark.asyncio
    async def test_another_report_keeps_the_withdrawn_command_in_mind(self, mock_bt):
        """A report of a different mode does not forget the withdrawn command.

        The room commanded HEAT and took it back to OFF before the device
        confirmed it; the device reports OFF first. Its HEAT arriving
        afterwards, while a device is still given to apply a command, is
        that command landing late and not a press that switches the room on.
        """
        mock_bt.clock = FakeClock()
        mock_bt.bt_hvac_mode = HVACMode.OFF
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.hvac_mode = HVACMode.HEAT
        trv.last_hvac_mode = HVACMode.OFF
        trv.withdrawn_hvac_mode = WithdrawnHvacMode(mode=HVACMode.HEAT, until=60.0)

        off = _make_state("off")
        mock_bt.hass.states.get.return_value = off
        with patch(
            "custom_components.better_thermostat.events.trv.request_control_cycle"
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=off, old_state=_make_state())
            )
            assert trv.withdrawn_hvac_mode == WithdrawnHvacMode(
                mode=HVACMode.HEAT, until=60.0
            )

            mock_bt.clock.advance(10)
            heat = _make_state("heat")
            mock_bt.hass.states.get.return_value = heat
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=heat, old_state=off)
            )

        assert mock_bt.bt_hvac_mode == HVACMode.OFF
        assert trv.hvac_mode == HVACMode.HEAT
        assert trv.withdrawn_hvac_mode is None


class TestOutboundForDevicesWithoutModes:
    """A device that publishes no mode list is driven by its setpoint alone."""

    def test_heating_sends_the_target_and_no_mode(self, mock_bt):
        """Heating writes the room target and leaves the device's mode untouched."""
        mock_bt.real_trvs[ENTITY_ID].hvac_modes = None

        with patch(
            "custom_components.better_thermostat.events.trv.calculate_calibration_local",
            return_value=0.0,
        ):
            result = convert_outbound_states(mock_bt, ENTITY_ID, HVACMode.HEAT)

        assert result is not None
        assert result["temperature"] == mock_bt.heat_target_temperature
        assert result["system_mode"] is None


# ---------------------------------------------------------------------------
# Released devices
# ---------------------------------------------------------------------------


class TestReleasedTrv:
    """While the devices are released, what a TRV reports stays the user's."""

    @staticmethod
    async def _switch_on_at_the_device(bt):
        """Switch the TRV on at the device while the room is off."""
        bt.bt_hvac_mode = HVACMode.OFF
        trv = bt.real_trvs[ENTITY_ID]
        trv.hvac_mode = "off"
        trv.last_hvac_mode = "off"
        trv_state = _make_state(state_str="heat")
        bt.hass.states.get.return_value = trv_state
        event = _make_event(
            bt, new_state=trv_state, old_state=_make_state(state_str="off")
        )
        await trigger_trv_change(bt, event)

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_released_trv_switched_on_leaves_the_room_off(self, mock_bt, scope):
        """Switching a released TRV on does not switch the room on.

        The device's mode is cached as reported, so once the devices are
        taken back its next report reads as no change, not as a press.
        """
        release_device(mock_bt, ENTITY_ID, scope)

        await self._switch_on_at_the_device(mock_bt)

        assert mock_bt.bt_hvac_mode == HVACMode.OFF
        assert mock_bt.real_trvs[ENTITY_ID].hvac_mode == "heat"
        mock_bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.parametrize(
        "released_trvs", [set(), {"climate.other"}], ids=["none", "another_trv"]
    )
    @pytest.mark.asyncio
    async def test_a_held_trv_switched_on_switches_the_room_on(
        self, mock_bt, released_trvs
    ):
        """The counterpart: a held TRV switched on at the device is a press.

        So it is while another TRV of the room is released on its own.
        """
        mock_bt.released_trvs = released_trvs
        await self._switch_on_at_the_device(mock_bt)

        assert mock_bt.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_setpoint_turned_at_a_released_trv_stays_the_users(
        self, mock_bt, scope
    ):
        """The room's target is not taken from a released TRV."""
        release_device(mock_bt, ENTITY_ID, scope)
        new_state = _make_state(
            attributes={"temperature": 22.0, "current_temperature": 18.0}
        )
        mock_bt.hass.states.get.return_value = new_state
        event = _make_event(mock_bt, new_state=new_state, old_state=_make_state())

        await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 19.0
        mock_bt.control_queue_task.put_nowait.assert_not_called()


class TestReportedRange:
    """The range a TRV publishes while it heats becomes the range it is driven in."""

    OFF_RANGE = {"min_temp": 7.0, "max_temp": 35.0}
    HEAT_RANGE = {"min_temp": 5.0, "max_temp": 25.0}

    @staticmethod
    def _report(state_str, bounds, **attributes):
        return _make_state(state_str, attributes={**bounds, **attributes})

    @pytest.mark.asyncio
    async def test_a_heating_report_that_drops_auto_is_decoded_against_its_own_modes(
        self, mock_bt
    ):
        """A swapped device reporting HEAT_COOL without AUTO heats in that range."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["heat_auto_swapped"] = True
        trv.hvac_modes = [HVACMode.OFF, HVACMode.AUTO, HVACMode.HEAT_COOL]
        trv.min_temp, trv.max_temp = 7.0, 35.0
        report = self._report(
            HVACMode.HEAT_COOL,
            self.HEAT_RANGE,
            hvac_modes=[HVACMode.OFF, HVACMode.HEAT_COOL],
        )
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert (trv.min_temp, trv.max_temp) == (5.0, 25.0)

    @pytest.mark.asyncio
    async def test_a_queued_heating_report_is_decoded_against_its_own_modes(
        self, mock_bt
    ):
        """A registry that offers AUTO again does not hide the event's heat range."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["heat_auto_swapped"] = True
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
        trv.min_temp, trv.max_temp = 7.0, 35.0
        registry_modes = [HVACMode.OFF, HVACMode.AUTO, HVACMode.HEAT_COOL]
        heating = self._report(
            HVACMode.HEAT_COOL,
            self.HEAT_RANGE,
            hvac_modes=[HVACMode.OFF, HVACMode.HEAT_COOL],
        )
        mock_bt.hass.states.get.return_value = self._report(
            HVACMode.OFF, self.OFF_RANGE, hvac_modes=registry_modes
        )
        event = _make_event(mock_bt, new_state=heating, old_state=_make_state())

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert (trv.min_temp, trv.max_temp) == (5.0, 25.0)
        assert trv.hvac_modes == registry_modes

    @pytest.mark.asyncio
    async def test_a_heating_report_is_read_although_the_registry_moved_on_to_off(
        self, mock_bt
    ):
        """The event's heating report carries the range, not the later off report."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp, trv.max_temp = 7.0, 35.0
        heating = self._report(HVACMode.HEAT, self.HEAT_RANGE)
        mock_bt.hass.states.get.return_value = self._report(
            HVACMode.OFF, self.OFF_RANGE
        )
        event = _make_event(mock_bt, new_state=heating, old_state=_make_state())

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.OFF,
        ):
            await trigger_trv_change(mock_bt, event)

        assert (trv.min_temp, trv.max_temp) == (5.0, 25.0)

    @pytest.mark.asyncio
    async def test_a_heating_report_without_a_bound_keeps_the_one_it_had(self, mock_bt):
        """A bound the heating report leaves out keeps its last published value."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp, trv.max_temp = 5.0, 25.0
        trv.heating_range = (5.0, 25.0)
        report = self._report(HVACMode.HEAT, {"max_temp": 25.0})
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert trv.heating_range == (5.0, 25.0)

    @pytest.mark.asyncio
    async def test_a_new_heating_bound_under_a_quirks_floor_bounds_the_room_anew(
        self, mock_bt
    ):
        """A heating range that moves under a quirk's floor still reaches the room."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp, trv.max_temp = 6.0, 25.0
        trv.heating_range = (5.0, 25.0)
        report = self._report(HVACMode.HEAT, {"min_temp": 4.0, "max_temp": 25.0})
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.lowest_setpoint",
                return_value=6.0,
            ),
            patch.object(mock_bt, "_refresh_heating_range") as refresh,
        ):
            await trigger_trv_change(mock_bt, event)

        assert trv.heating_range == (4.0, 25.0)
        assert (trv.min_temp, trv.max_temp) == (6.0, 25.0)
        refresh.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_a_released_heads_heating_report_leaves_the_room_alone(self, mock_bt):
        """A report from a released head changes neither its range nor the room's."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        mock_bt.released_trvs = {ENTITY_ID}
        trv.min_temp, trv.max_temp = 7.0, 35.0
        report = self._report(HVACMode.HEAT, self.HEAT_RANGE)
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch.object(mock_bt, "_refresh_heating_range") as refresh,
        ):
            await trigger_trv_change(mock_bt, event)

        assert (trv.min_temp, trv.max_temp) == (7.0, 35.0)
        assert trv.heating_range is None
        refresh.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_first_heating_range_bounds_the_room(self, mock_bt):
        """A first heating range that leaves the TRV's own range still reaches the room."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp, trv.max_temp = 5.0, 30.0
        report = self._report(HVACMode.HEAT, {"min_temp": 5.0, "max_temp": 30.0})
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch.object(mock_bt, "_refresh_heating_range") as refresh,
        ):
            await trigger_trv_change(mock_bt, event)

        assert trv.heating_range == (5.0, 30.0)
        refresh.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_a_room_bounded_anew_asks_for_a_cycle(self, mock_bt):
        """A heating range that moves the room's bounds asks for a cycle."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp, trv.max_temp = 5.0, 30.0
        mock_bt.bt_max_temp = 35.0
        report = self._report(HVACMode.HEAT, {"min_temp": 5.0, "max_temp": 30.0})
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        def narrow_the_room() -> None:
            mock_bt.bt_max_temp = 30.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch.object(
                mock_bt, "_refresh_heating_range", side_effect=narrow_the_room
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        mock_bt.control_queue_task.put_nowait.assert_called()

    @pytest.mark.asyncio
    async def test_a_valve_only_heads_range_that_moves_the_room_asks_for_a_cycle(
        self, mock_bt
    ):
        """A valve-only head whose first heating range narrows the room asks for a cycle."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.min_temp, trv.max_temp = 5.0, 30.0
        mock_bt.bt_max_temp = 35.0
        report = self._report(HVACMode.HEAT, {"min_temp": 5.0, "max_temp": 30.0})
        mock_bt.hass.states.get.return_value = report
        event = _make_event(mock_bt, new_state=report, old_state=_make_state())

        def narrow_the_room() -> None:
            mock_bt.bt_max_temp = 30.0

        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch.object(
                mock_bt, "_refresh_heating_range", side_effect=narrow_the_room
            ),
            patch.object(
                Trv,
                "uses_valve_only_control",
                new_callable=PropertyMock,
                return_value=True,
            ),
        ):
            await trigger_trv_change(mock_bt, event)

        mock_bt.control_queue_task.put_nowait.assert_called()

    def test_a_heating_report_without_a_bound_gives_the_kept_one(self, mock_bt):
        """The room reads a bound a heating report leaves out from the kept range."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.heating_range = (4.0, 25.0)
        report = State(ENTITY_ID, HVACMode.HEAT, {"min_temp": 4.0})

        assert _heating_bounds(mock_bt, [report]) == ([4.0], [25.0])


async def _hand_over(bt, scope: str, released: bool) -> None:
    """Release ``ENTITY_ID`` the way ``scope`` names, or take it back."""
    bt.learning_pause_changes = 0
    bt._heating_tracker = MagicMock()
    bt._loss_tracker = MagicMock()
    bt._initialize_arrived_trvs = AsyncMock()
    bt._external_temperature_keepalive = AsyncMock()
    with (
        patch(
            "custom_components.better_thermostat.climate.check_critical_entities",
            AsyncMock(),
        ),
        patch("custom_components.better_thermostat.climate.publish_kernel_verdict"),
    ):
        if scope == "room":
            await BetterThermostat.async_set_devices_released(bt, released)
        else:
            await BetterThermostat.async_set_trv_released(bt, ENTITY_ID, released)


class TestReportsCrossingAHandover:
    """A report that crosses a release or a take-back is not the TRV's.

    The user drives a released TRV from 19.0 to 25.0 and on to 23.0, which is
    the state Home Assistant holds when the TRV is taken back. The report of
    the first turn is still on its way to the handler then. Home Assistant
    holds a state before it hands the report on, so the state it holds is the
    newer one.
    """

    @staticmethod
    def _live(bt, setpoint=23.0, **attributes):
        state = _make_state(attributes={"temperature": setpoint, **attributes})
        bt.hass.states.get.return_value = state
        return state

    @staticmethod
    def _turn_to_25(bt, **attributes):
        return _make_event(
            bt,
            new_state=_make_state(attributes={"temperature": 25.0, **attributes}),
            old_state=_make_state(attributes={"temperature": 19.0}),
        )

    async def _released_with_a_report_on_its_way(self, bt, scope, **attributes):
        """Release the TRV, then return the report on its way and its count."""
        await _hand_over(bt, scope, True)
        event = self._turn_to_25(bt, **attributes)
        return event, bt.real_trvs[ENTITY_ID].handovers

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_turn_sent_while_released_is_not_the_rooms_target(
        self, mock_bt, scope
    ):
        """The overtaken turn to 25.0 does not become the room's target."""
        event, arrived = await self._released_with_a_report_on_its_way(mock_bt, scope)
        self._live(mock_bt)
        await _hand_over(mock_bt, scope, False)

        await trigger_trv_change(mock_bt, event, handovers=arrived)

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_report_repeating_the_users_setpoint_is_no_turn(
        self, mock_bt, scope
    ):
        """The setpoint the TRV holds at the take-back is not read as a press.

        The report after the take-back carries only a new internal
        temperature, and the TRV still holds the user's 25.0 until the
        room's next cycle writes over it.
        """
        await _hand_over(mock_bt, scope, True)
        self._live(mock_bt, 25.0)
        await _hand_over(mock_bt, scope, False)

        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 25.0, "current_temperature": 18.5},
        )

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_turn_after_the_take_back_is_the_rooms_target(self, mock_bt, scope):
        """The counterpart: a turn away from the held setpoint is a press."""
        await _hand_over(mock_bt, scope, True)
        self._live(mock_bt, 25.0)
        await _hand_over(mock_bt, scope, False)

        await _report_setpoint(
            mock_bt,
            {"temperature": 25.0, "current_temperature": 18.0},
            {"temperature": 22.0, "current_temperature": 18.0},
        )

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_overtaken_report_leaves_the_newer_range(self, mock_bt, scope):
        """The range of the overtaken report does not replace the newer one."""
        event, arrived = await self._released_with_a_report_on_its_way(
            mock_bt, scope, max_temp=26.0
        )
        self._live(mock_bt, max_temp=28.0)
        await _hand_over(mock_bt, scope, False)

        await trigger_trv_change(mock_bt, event, handovers=arrived)

        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.max_temp == 28.0
        assert trv.heating_range == (None, 28.0)

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_take_back_reads_the_range_and_mode_the_trv_holds(
        self, mock_bt, scope
    ):
        """The take-back caches what the TRV holds, before any report arrives.

        The room is off and so was the TRV before its release; the user
        switched it on. Its next report then reads as no change and switches
        the room on no more than its range moves the room's.
        """
        mock_bt.bt_hvac_mode = HVACMode.OFF
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.hvac_mode = HVACMode.OFF
        await _hand_over(mock_bt, scope, True)
        self._live(mock_bt, max_temp=28.0)

        await _hand_over(mock_bt, scope, False)

        assert trv.hvac_mode == HVACMode.HEAT
        assert trv.max_temp == 28.0
        assert trv.heating_range == (None, 28.0)

        await _report_setpoint(
            mock_bt,
            {"temperature": 23.0, "max_temp": 28.0},
            {"temperature": 23.0, "max_temp": 28.0, "current_temperature": 18.5},
        )

        assert mock_bt.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_overtaken_report_leaves_a_mode_sent_since_unconfirmed(
        self, mock_bt, scope
    ):
        """A mode written after the take-back still waits for its budget.

        The user switched the TRV off and on again while it was released, and
        the report of the switch off is on its way. The cycle after the
        take-back sends off; the overtaken report does not count as the TRV
        holding it.
        """
        await _hand_over(mock_bt, scope, True)
        event = _make_event(
            mock_bt, new_state=_make_state(HVACMode.OFF), old_state=_make_state()
        )
        arrived = mock_bt.real_trvs[ENTITY_ID].handovers
        self._live(mock_bt)
        await _hand_over(mock_bt, scope, False)
        mock_bt.real_trvs[ENTITY_ID].last_hvac_mode_sent = HVACMode.OFF

        await trigger_trv_change(mock_bt, event, handovers=arrived)

        assert mock_bt.real_trvs[ENTITY_ID].last_hvac_mode_sent == HVACMode.OFF

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_overtaken_report_gives_way_to_what_the_trv_holds(
        self, mock_bt, scope
    ):
        """Nothing the report would have told the room is lost.

        The internal temperature the TRV reports by then is read from the
        state Home Assistant holds.
        """
        event, arrived = await self._released_with_a_report_on_its_way(mock_bt, scope)
        self._live(mock_bt, current_temperature=20.5)
        await _hand_over(mock_bt, scope, False)

        await trigger_trv_change(mock_bt, event, handovers=arrived)

        assert mock_bt.real_trvs[ENTITY_ID].current_temperature == 20.5

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_report_held_by_a_cycle_is_held_as_the_trv_holds_it(
        self, mock_bt, scope
    ):
        """A cycle running at the take-back holds no turn of the user's.

        The end of the cycle reads the state the TRV holds, not the turn.
        """
        event, arrived = await self._released_with_a_report_on_its_way(mock_bt, scope)
        self._live(mock_bt)
        await _hand_over(mock_bt, scope, False)
        mock_bt.ignore_states = True

        await trigger_trv_change(mock_bt, event, handovers=arrived)
        mock_bt.ignore_states = False

        trv = mock_bt.real_trvs[ENTITY_ID]
        assert trv.held_turn is None
        unread = trv.unread_report
        assert unread is not None
        assert unread.state_before is mock_bt.hass.states.get.return_value

        await read_reports_held_during_cycle(mock_bt)

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_state_read_in_place_of_the_report_is_no_turn(
        self, mock_bt, scope
    ):
        """The state held in place of an overtaken report sets no room target.

        The TRV was gone at the take-back, so nothing it held was cached as
        its copy, and it came back at 25.0 before the overtaken report was
        read. The state it came back with is read without becoming the
        room's target, as the report of its return is.
        """
        event, arrived = await self._released_with_a_report_on_its_way(mock_bt, scope)
        mock_bt.hass.states.get.return_value = _make_state(STATE_UNAVAILABLE)
        await _hand_over(mock_bt, scope, False)
        self._live(mock_bt, 25.0)

        await trigger_trv_change(mock_bt, event, handovers=arrived)

        assert mock_bt.heat_target_temperature == 19.0

    async def _held_in_place_of_a_report_a_cycle_holds(self, bt, scope):
        """Read a crossed report while a cycle holds the handler off.

        The TRV was gone at the take-back and came back at 25.0 before the
        report was read, so the state held in its place shows 25.0.
        """
        event, arrived = await self._released_with_a_report_on_its_way(bt, scope)
        bt.hass.states.get.return_value = _make_state(STATE_UNAVAILABLE)
        await _hand_over(bt, scope, False)
        self._live(bt, 25.0)
        bt.ignore_states = True
        await trigger_trv_change(bt, event, handovers=arrived)

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_state_a_cycle_held_in_place_of_the_report_is_no_turn(
        self, mock_bt, scope
    ):
        """The end of the cycle reads the held state as no turn either."""
        await self._held_in_place_of_a_report_a_cycle_holds(mock_bt, scope)
        mock_bt.ignore_states = False

        await read_reports_held_during_cycle(mock_bt)

        assert mock_bt.heat_target_temperature == 19.0

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_turn_the_cycle_held_after_the_held_state_is_the_rooms_target(
        self, mock_bt, scope
    ):
        """A turn the TRV reports after the held state is read as a press."""
        await self._held_in_place_of_a_report_a_cycle_holds(mock_bt, scope)
        turned = self._live(mock_bt, 22.0)
        await trigger_trv_change(
            mock_bt,
            _make_event(
                mock_bt,
                new_state=turned,
                old_state=_make_state(attributes={"temperature": 25.0}),
            ),
        )
        mock_bt.ignore_states = False

        await read_reports_held_during_cycle(mock_bt)

        assert mock_bt.heat_target_temperature == 22.0

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_take_back_while_a_held_turn_is_read_crosses_the_next_report(
        self, mock_bt, scope
    ):
        """Both reports a cycle held are read under the count of one state.

        A turn the cycle held is read first when the state at the end of the
        cycle hides it. A take-back while that turn is read makes the report
        read after it one that crossed the take-back.
        """
        await _hand_over(mock_bt, scope, True)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.unread_report = UnreadReport(
            state_before=_make_state(), hvac_mode_before=HVACMode.HEAT
        )
        trv.held_turn = (_make_state(), _make_state(attributes={"temperature": 25.0}))
        mock_bt.hass.states.get.return_value = _make_state(HVACMode.OFF)
        held_under = trv.handovers
        counts: list[int | None] = []

        async def read(_bt, _event, **kwargs):
            counts.append(kwargs.get("handovers"))
            if len(counts) == 1:
                await _hand_over(mock_bt, scope, False)

        with patch(
            "custom_components.better_thermostat.utils.controlling.trigger_trv_change",
            side_effect=read,
        ):
            await read_reports_held_during_cycle(mock_bt)

        assert counts == [held_under, held_under]
        assert trv.handovers != held_under

    @pytest.mark.parametrize("removed", [False, True], ids=["held", "removed"])
    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_take_back_while_the_report_is_read_ends_its_reading(
        self, mock_bt, scope, removed
    ):
        """The take-back can come while the handler waits on the TRV's offset.

        The report was sent while the TRV was released; the rest of it is
        not read as the TRV's once it is taken back, and a TRV whose state
        is gone by then has nothing to read in its place.
        """
        await _hand_over(mock_bt, scope, True)
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.calibration_received = False
        trv.calibration = CalibrationOutput.LOCAL_BASED
        event = self._turn_to_25(mock_bt, current_temperature=20.0)
        self._live(mock_bt, current_temperature=20.0)

        async def taken_back_meanwhile(_bt, _entity_id):
            await _hand_over(mock_bt, scope, False)
            if removed:
                mock_bt.hass.states.get.return_value = None
            return 0.0

        with patch(
            "custom_components.better_thermostat.events.trv.get_calibration_offset",
            autospec=True,
            side_effect=taken_back_meanwhile,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == 19.0


class TestHeldSetpointCeiling:
    """A TRV that publishes a maximum one step above the highest setpoint it holds.

    The device acknowledges a write of 30.5 and a few seconds later, once it
    starts heating, reports and holds 30.0. That report is the write as the
    device took it, not a turn at the knob, and later writes of the maximum go
    out at 30.0.
    """

    MAXIMUM = 30.5
    HELD = 30.0
    ROOM_TARGET = 20.0

    def _heading_for_the_maximum(self, mock_bt):
        """Return the TRV with BT's write of the published maximum on the wire."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.advanced["calibration"] = CalibrationOutput.TARGET_TEMP_BASED
        trv.max_temp = self.MAXIMUM
        trv.target_temp_step = 0.5
        trv.hvac_action = HVACAction.IDLE
        mock_bt.bt_max_temp = self.MAXIMUM
        mock_bt.heat_target_temperature = self.ROOM_TARGET
        trv.commanded_setpoint = self.MAXIMUM
        trv.remember_setpoint_written(self.MAXIMUM)
        return trv

    @staticmethod
    def _state(setpoint, hvac_action="heating", **attributes):
        return _make_state(
            attributes={
                "temperature": setpoint,
                "current_temperature": 18.2,
                "hvac_action": hvac_action,
                **attributes,
            }
        )

    @staticmethod
    async def _report(mock_bt, old_state, new_state):
        mock_bt.hass.states.get.side_effect = None
        mock_bt.hass.states.get.return_value = new_state
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(
                mock_bt, _make_event(mock_bt, new_state=new_state, old_state=old_state)
            )

    @pytest.mark.asyncio
    async def test_the_held_step_after_a_confirmed_maximum_is_no_press(self, mock_bt):
        """The step the device drops to after confirming the maximum is BT's write.

        The room keeps its target, and the next write of the maximum goes out
        at the setpoint the device holds, which it then reports verbatim.
        """
        trv = self._heading_for_the_maximum(mock_bt)
        trv.remember_setpoint_confirmed(self.MAXIMUM, trv.last_setpoint_write_id)

        await self._report(
            mock_bt, self._state(self.MAXIMUM, "idle"), self._state(self.HELD)
        )

        assert mock_bt.heat_target_temperature == self.ROOM_TARGET
        assert trv.setpoint_ceiling == self.HELD
        assert setpoint_on_device_grid(mock_bt, ENTITY_ID, self.MAXIMUM) == self.HELD

        await self._report(mock_bt, self._state(self.HELD), self._state(self.HELD))

        assert mock_bt.heat_target_temperature == self.ROOM_TARGET

    @pytest.mark.parametrize(
        "drop_after_confirmation_seconds",
        [
            pytest.param(1, id="inside_the_settle"),
            pytest.param(8, id="after_the_settle"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_drop_while_the_write_is_watched_keeps_the_room_target(
        self, mock_bt, drop_after_confirmation_seconds
    ):
        """The drop to the held step leaves the room target alone either way.

        Inside the settle the watchdog has not confirmed the maximum yet; after
        it the maximum is confirmed. In both cases the watchdog ends without
        waiting for its timeout, with the held step as the confirmed setpoint,
        and a later report of that step is no press either.
        """
        trv = self._heading_for_the_maximum(mock_bt)
        trv.target_temperature_received = False
        write_id = trv.last_setpoint_write_id
        acknowledged_at = 2.0
        dropped_at = acknowledged_at + drop_after_confirmation_seconds
        before = self._state(17.5, "idle")
        acknowledged = self._state(self.MAXIMUM, "idle")
        dropped = self._state(self.HELD)
        clock = {"now": 0.0, "state": before}
        mock_bt.hass.states.get.side_effect = lambda _entity_id: clock["state"]

        async def _sleep(seconds):
            clock["now"] += seconds
            if clock["now"] >= acknowledged_at and clock["state"] is before:
                clock["state"] = acknowledged
            if clock["now"] >= dropped_at and clock["state"] is acknowledged:
                clock["state"] = dropped
                with patch(
                    "custom_components.better_thermostat.events.trv.convert_inbound_states",
                    return_value=HVACMode.HEAT,
                ):
                    await trigger_trv_change(
                        mock_bt,
                        _make_event(mock_bt, new_state=dropped, old_state=acknowledged),
                    )

        async def _watch():
            await check_target_temperature(mock_bt, ENTITY_ID, write_id, self.MAXIMUM)
            while clock["state"] is not dropped:
                await _sleep(1)

        with patch.object(controlling.asyncio, "sleep", _sleep):
            await _watch()

        assert clock["now"] < WRITE_CONFIRM_TIMEOUT_S
        assert trv.target_temperature_received
        assert trv.confirmed_setpoint == self.HELD
        assert mock_bt.heat_target_temperature == self.ROOM_TARGET
        assert setpoint_on_device_grid(mock_bt, ENTITY_ID, self.MAXIMUM) == self.HELD

        await self._report(mock_bt, dropped, self._state(self.HELD))

        assert mock_bt.heat_target_temperature == self.ROOM_TARGET

    @pytest.mark.asyncio
    async def test_a_watchdog_that_gives_up_on_the_maximum_learns_the_held_step(
        self, mock_bt
    ):
        """The step a device holds in place of the maximum is learned when the wait ends.

        No report reaches the handler while the write is watched, so the step
        the device holds is only seen when the watchdog gives up. It becomes
        the command, and the next write of the maximum goes out at it.
        """
        trv = self._heading_for_the_maximum(mock_bt)
        trv.target_temperature_received = False
        mock_bt.hass.states.get.return_value = self._state(self.HELD)

        with patch.object(controlling.asyncio, "sleep", AsyncMock()):
            await check_target_temperature(
                mock_bt, ENTITY_ID, trv.last_setpoint_write_id, self.MAXIMUM
            )

        assert trv.confirmed_setpoint == self.HELD
        assert trv.commanded_setpoint == self.HELD
        assert setpoint_on_device_grid(mock_bt, ENTITY_ID, self.MAXIMUM) == self.HELD

    @pytest.mark.parametrize(
        ("written", "reported"),
        [
            pytest.param(21.0, 20.5, id="one_step_below_a_write_mid_range"),
            pytest.param(30.5, 29.5, id="two_steps_below_the_maximum"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_turn_away_from_the_maximums_step_is_the_users(
        self, mock_bt, written, reported
    ):
        """Only the one step below a written maximum is the device's ceiling."""
        trv = self._heading_for_the_maximum(mock_bt)
        trv.commanded_setpoint = written
        trv.remember_setpoint_written(written)
        trv.remember_setpoint_confirmed(written, trv.last_setpoint_write_id)

        await self._report(mock_bt, self._state(written), self._state(reported))

        assert mock_bt.heat_target_temperature == reported
        assert trv.setpoint_ceiling == self.MAXIMUM

    @pytest.mark.asyncio
    async def test_the_device_holding_the_maximum_lifts_the_ceiling(self, mock_bt):
        """A device seen holding more than the learned step holds its maximum."""
        trv = self._heading_for_the_maximum(mock_bt)
        trv.remember_setpoint_confirmed(self.MAXIMUM, trv.last_setpoint_write_id)
        await self._report(
            mock_bt, self._state(self.MAXIMUM, "idle"), self._state(self.HELD)
        )
        assert trv.setpoint_ceiling == self.HELD

        await self._report(mock_bt, self._state(self.HELD), self._state(self.MAXIMUM))

        assert trv.setpoint_ceiling == self.MAXIMUM
        assert setpoint_on_device_grid(mock_bt, ENTITY_ID, self.MAXIMUM) == self.MAXIMUM

    @pytest.mark.parametrize(
        ("published", "ceiling"),
        [
            pytest.param(31.0, 31.0, id="a_new_maximum_lifts_it"),
            pytest.param(30.5, 30.0, id="the_same_maximum_keeps_it"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_published_maximum_decides_whether_the_ceiling_stands(
        self, mock_bt, published, ceiling
    ):
        """The learned step stands only while the device publishes its maximum."""
        trv = self._heading_for_the_maximum(mock_bt)
        trv.remember_setpoint_confirmed(self.MAXIMUM, trv.last_setpoint_write_id)
        await self._report(
            mock_bt, self._state(self.MAXIMUM, "idle"), self._state(self.HELD)
        )

        await self._report(
            mock_bt,
            self._state(self.HELD),
            self._state(self.HELD, current_temperature=18.4, max_temp=published),
        )

        assert trv.setpoint_ceiling == ceiling
        assert setpoint_on_device_grid(mock_bt, ENTITY_ID, published) == ceiling

    @pytest.mark.asyncio
    async def test_the_full_write_arriving_under_bts_context_lifts_the_ceiling(
        self, mock_bt
    ):
        """A device that takes the maximum after all holds its maximum.

        The device dropped to the step before it confirmed the maximum, so the
        write of the maximum is still on the wire. Its report then carries
        BT's own write under BT's context and is read as an echo, and it still
        shows the device holding more than the step.
        """
        trv = self._heading_for_the_maximum(mock_bt)
        await self._report(
            mock_bt, self._state(self.MAXIMUM, "idle"), self._state(self.HELD)
        )
        assert trv.setpoint_ceiling == self.HELD

        full = self._state(self.MAXIMUM)
        mock_bt.hass.states.get.side_effect = None
        mock_bt.hass.states.get.return_value = full
        event = _make_event(mock_bt, new_state=full, old_state=self._state(self.HELD))
        event.context = mock_bt.context
        with patch(
            "custom_components.better_thermostat.events.trv.convert_inbound_states",
            return_value=HVACMode.HEAT,
        ):
            await trigger_trv_change(mock_bt, event)

        assert mock_bt.heat_target_temperature == self.ROOM_TARGET
        assert trv.setpoint_ceiling == self.MAXIMUM
        assert setpoint_on_device_grid(mock_bt, ENTITY_ID, self.MAXIMUM) == self.MAXIMUM

    @pytest.mark.asyncio
    async def test_a_maximum_published_again_is_learned_anew(self, mock_bt):
        """A maximum that moves away and back no longer carries the old step."""
        trv = self._heading_for_the_maximum(mock_bt)
        trv.remember_setpoint_confirmed(self.MAXIMUM, trv.last_setpoint_write_id)
        await self._report(
            mock_bt, self._state(self.MAXIMUM, "idle"), self._state(self.HELD)
        )

        for previous, published in ((self.MAXIMUM, 31.0), (31.0, self.MAXIMUM)):
            await self._report(
                mock_bt,
                self._state(self.HELD, max_temp=previous),
                self._state(self.HELD, current_temperature=18.4, max_temp=published),
            )

        assert trv.max_temp == self.MAXIMUM
        assert trv.setpoint_ceiling == self.MAXIMUM

    @pytest.mark.asyncio
    async def test_a_new_minimum_keeps_the_learned_step(self, mock_bt):
        """A range that moves only at the bottom leaves the maximum's step."""
        trv = self._heading_for_the_maximum(mock_bt)
        trv.remember_setpoint_confirmed(self.MAXIMUM, trv.last_setpoint_write_id)
        await self._report(
            mock_bt, self._state(self.MAXIMUM, "idle"), self._state(self.HELD)
        )
        trv.min_temp = 5.0

        await self._report(
            mock_bt,
            self._state(self.HELD, min_temp=5.0, max_temp=self.MAXIMUM),
            self._state(
                self.HELD, current_temperature=18.4, min_temp=7.0, max_temp=self.MAXIMUM
            ),
        )

        assert trv.min_temp == 7.0
        assert trv.setpoint_ceiling == self.HELD


class TestTheTimeAReadingWasReported:
    """The report time belongs to the first report that carries a reading."""

    STORED = 21.0
    REPORTED = 34.0

    async def _report(
        self, mock_bt, reading: float | None, *, own: bool = False, mode: str = "heat"
    ) -> bool:
        """Hand the handler one report and return whether it asked for a cycle."""
        state = _make_state(mode, {"current_temperature": reading})
        mock_bt.hass.states.get.side_effect = None
        mock_bt.hass.states.get.return_value = state
        event = _make_event(mock_bt, new_state=state, old_state=_make_state(mode))
        if own:
            event.context = mock_bt.context
        with (
            patch(
                "custom_components.better_thermostat.events.trv.convert_inbound_states",
                return_value=HVACMode.HEAT,
            ),
            patch(
                "custom_components.better_thermostat.events.trv.request_control_cycle"
            ) as request,
        ):
            await trigger_trv_change(mock_bt, event)
        return request.called

    def _prepare(self, mock_bt, *, last_change: datetime) -> Trv:
        """Hold a head with a stored reading and a reread that never runs."""
        trv = mock_bt.real_trvs[ENTITY_ID]
        trv.current_temperature = self.STORED
        trv.last_internal_sensor_change = last_change

        def _drop(coro, **_kwargs):
            coro.close()
            return MagicMock()

        mock_bt.task_manager.create_task = MagicMock(side_effect=_drop)
        return trv

    @staticmethod
    def _held_back_since(trv: Trv) -> datetime:
        """Return when the reading held back was first reported."""
        assert trv.internal_temperature_held_back is not None
        return trv.internal_temperature_held_back[1]

    @pytest.mark.parametrize("interval_over", [False, True])
    async def test_a_repeat_keeps_the_time_of_the_first_report(
        self, mock_bt, interval_over
    ):
        """A repeat is no newer reading, held back or taken."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, self.REPORTED)
        first = self._held_back_since(trv)
        if interval_over:
            trv.last_internal_sensor_change = dt_util.now() - timedelta(minutes=1)

        await self._report(mock_bt, self.REPORTED)

        if interval_over:
            assert trv.current_temperature == self.REPORTED
            assert trv.internal_temperature_reported == first
            assert trv.internal_temperature_held_back is None
        else:
            assert trv.current_temperature == self.STORED
            assert self._held_back_since(trv) == first

    @pytest.mark.parametrize("own", [False, True])
    @pytest.mark.parametrize("between", [21.0, 30.0, None])
    async def test_a_reading_that_comes_back_is_a_new_one(self, mock_bt, between, own):
        """The head moved away from it, or was without one, in the meantime."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, self.REPORTED)
        first = self._held_back_since(trv)
        await self._report(mock_bt, between, own=own)

        await self._report(mock_bt, self.REPORTED)

        taken = trv.current_temperature == self.REPORTED
        again = (
            trv.internal_temperature_reported if taken else self._held_back_since(trv)
        )
        assert again is not None
        assert again > first

    @pytest.mark.parametrize("own", [False, True])
    async def test_a_reading_held_back_leaves_the_time_of_the_stored_one(
        self, mock_bt, own
    ):
        """The stored reading is no newer for one that is not stored."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        reported = dt_util.utcnow() - timedelta(minutes=5)
        trv.internal_temperature_reported = reported
        await self._report(mock_bt, self.REPORTED, own=own)
        assert trv.internal_temperature_reported == reported
        await self._report(mock_bt, None, own=True)
        assert trv.internal_temperature_reported == reported
        assert trv.internal_temperature_held_back is None

    async def test_a_head_back_at_the_stored_reading_reported_it_anew(self, mock_bt):
        """The stored reading is confirmed by the report that returns to it."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, self.REPORTED)
        first = self._held_back_since(trv)
        await self._report(mock_bt, self.STORED)
        assert trv.internal_temperature_reported is not None
        assert trv.internal_temperature_reported > first

    async def test_the_stored_reading_reported_again_keeps_its_time(self, mock_bt):
        """The reading of the startup is as old as the startup found it."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, self.STORED)
        assert trv.internal_temperature_reported is None

    @pytest.mark.parametrize("unconfirmed", [False, True])
    async def test_a_new_reading_under_bts_context_is_not_lost(
        self, mock_bt, unconfirmed
    ):
        """It is read later, or left to the report that confirms an offset."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.calibration_received = not unconfirmed
        await self._report(mock_bt, self.REPORTED, own=True)
        assert trv.internal_temperature_held_back is not None
        assert trv.internal_reread_pending is not unconfirmed

    @pytest.mark.parametrize("reading", [None, 126.5, 21.0])
    async def test_no_new_reading_under_bts_context_is_read_later(
        self, mock_bt, reading
    ):
        """A missing, implausible or unmoved reading arms nothing."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, reading, own=True)
        assert trv.internal_temperature_held_back is None
        assert trv.internal_reread_pending is False
        assert trv.current_temperature == self.STORED

    async def test_a_gap_ends_a_reading_held_back_while_none_is_stored(self, mock_bt):
        """The reading that returns after the gap is a new one."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        trv.current_temperature = None
        await self._report(mock_bt, self.REPORTED, own=True)
        assert trv.internal_temperature_held_back is not None
        await self._report(mock_bt, None)
        assert trv.internal_temperature_held_back is None

    @pytest.mark.parametrize("diverging", [0.0, None])
    async def test_the_stored_reading_reported_anew_releases_a_waiting_offset(
        self, mock_bt, diverging
    ):
        """The wait for a reading ends with it, so the offset is computed."""
        self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, self.REPORTED)
        with patch(
            "custom_components.better_thermostat.events.trv.diverging_offset",
            return_value=diverging,
        ):
            requested = await self._report(mock_bt, self.STORED)
            assert requested is (diverging is not None)
            assert await self._report(mock_bt, self.STORED) is False

    async def test_the_temperature_of_a_device_that_is_gone_is_no_report(self, mock_bt):
        """An unavailable device keeps its last temperature as an attribute."""
        trv = self._prepare(mock_bt, last_change=dt_util.now())
        await self._report(mock_bt, self.REPORTED)
        assert trv.internal_temperature_held_back is not None
        trv.internal_reread_pending = False
        await self._report(mock_bt, self.REPORTED, own=True, mode=STATE_UNAVAILABLE)
        assert trv.internal_temperature_held_back is None
        assert trv.internal_reread_pending is False
