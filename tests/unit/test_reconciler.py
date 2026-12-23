"""Behavior tests for the reconciler and the per-TRV write budget.

Lost writes converge through the periodic reconcile tick, and
non-safety writes to one TRV keep a minimum spacing.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
import logging
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, State
import pytest

from custom_components.better_thermostat.adapters.delegate import WriteOutage
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import running_kernel_state
from custom_components.better_thermostat.core.fsm.mode import ModeState
from custom_components.better_thermostat.core.recorder import FlightRecorder
from custom_components.better_thermostat.core.snapshot import HvacMode as CoreHvacMode
from custom_components.better_thermostat.core.watchdog import WATCHDOG_MAX_AGE_S
from custom_components.better_thermostat.model_fixes.types import ValveReading
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    MIN_WRITE_INTERVAL_S,
    ValveReadback,
    _requeue_failed_cycle,
    _valve_readback,
    control_trv,
    reconcile_tick,
)
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    release_device,
    trv_record,
)

_CTRL = "custom_components.better_thermostat.utils.controlling"
_DELEGATE = "custom_components.better_thermostat.adapters.delegate"


def _make_bt(*, reported_target=21.0, commanded=21.0, trv_mode=HVACMode.HEAT):
    bt = ThermostatStandIn()
    bt.window_sensor_entity_id = None
    bt.attr_hvac_action = None
    bt.device_name = "Test BT"
    bt.cooler_entity_id = None
    bt.device_name = "Test BT"
    bt.clock = FakeClock()
    bt.kernel_state = running_kernel_state()
    bt.startup_running = False
    bt.in_maintenance = False
    bt.ignore_states = False
    bt.degraded_mode = False
    bt.window_open = False
    bt.call_for_heat = True
    bt.preset_mode = None
    bt.room_temperature = 20.0
    bt.room_temperature_filtered = None
    bt.temperature_slope = None
    bt.tolerance = 0.0
    bt.heat_target_temperature = 21.0
    bt.cool_target_temperature = None
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.flight_recorder = FlightRecorder()
    trv = trv_record(
        entity_id="climate.trv",
        commanded_setpoint=commanded,
        min_temp=5.0,
        max_temp=30.0,
    )
    trv.model_quirks = MagicMock()
    trv.model_quirks.override_set_temperature = AsyncMock(return_value=False)
    trv.model_quirks.override_set_hvac_mode = AsyncMock(return_value=False)
    trv.model_quirks.override_set_valve = AsyncMock(return_value=True)
    # A bare mock answers every quirk Protocol; only the keepalive tests
    # give the TRV a keepalive interval.
    del trv.model_quirks.VALVE_KEEPALIVE_INTERVAL_SECONDS
    bt.real_trvs = {"climate.trv": trv}
    state = Mock()
    state.state = trv_mode
    state.attributes = {"temperature": reported_target}
    bt.hass.states.get.return_value = state
    bt.hass.config.units.temperature_unit = "°C"
    bt.control_queue_task = MagicMock()
    bt.control_queue_task.put_nowait = MagicMock()
    return bt


class TestReconcileTick:
    """The periodic tick queues a control cycle only on divergence."""

    @pytest.mark.asyncio
    async def test_converged_device_gets_no_cycle(self):
        """Matching reported state queues nothing."""
        bt = _make_bt(reported_target=21.0, commanded=21.0)
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_lost_setpoint_write_queues_a_cycle(self):
        """A device reporting an old setpoint triggers reconciliation."""
        bt = _make_bt(reported_target=18.0, commanded=21.0)
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_mode_divergence_queues_a_cycle(self):
        """An intent of OFF against a heating device triggers reconciliation."""
        bt = _make_bt()
        bt.bt_hvac_mode = HVACMode.OFF
        bt.kernel_state = replace(
            bt.kernel_state, mode=ModeState(hvac_mode=CoreHvacMode.OFF)
        )
        # An OFF-capable device: an unreported mode list would count as
        # no-off and legitimately keep heating under an OFF intent.
        bt.real_trvs["climate.trv"].hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_off_flag_trv_is_not_diverged_by_off_intent(self):
        """A no_off_system_mode TRV legitimately stays in 'heat' under OFF.

        BT never switches such devices off — it writes min_temp instead —
        so an OFF intent against a 'heat' device state is convergence,
        not divergence, and must not queue a cycle every tick.
        """
        bt = _make_bt(reported_target=5.0, commanded=5.0)
        bt.bt_hvac_mode = HVACMode.OFF
        bt.kernel_state = replace(
            bt.kernel_state, mode=ModeState(hvac_mode=CoreHvacMode.OFF)
        )
        bt.real_trvs["climate.trv"].advanced = {"no_off_system_mode": True}
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_trv_without_off_mode_is_not_diverged_by_off_intent(self):
        """A TRV whose hvac_modes lack OFF can never report 'off'."""
        bt = _make_bt(reported_target=5.0, commanded=5.0)
        bt.bt_hvac_mode = HVACMode.OFF
        bt.kernel_state = replace(
            bt.kernel_state, mode=ModeState(hvac_mode=CoreHvacMode.OFF)
        )
        bt.real_trvs["climate.trv"].hvac_modes = [HVACMode.HEAT]
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_off_trv_setpoint_divergence_still_detected(self):
        """The setpoint comparison keeps covering no-off devices."""
        bt = _make_bt(reported_target=21.0, commanded=5.0)
        bt.bt_hvac_mode = HVACMode.OFF
        bt.kernel_state = replace(
            bt.kernel_state, mode=ModeState(hvac_mode=CoreHvacMode.OFF)
        )
        bt.real_trvs["climate.trv"].advanced = {"no_off_system_mode": True}
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_device_grid_snap_within_half_step_is_converged(self):
        """Snapping onto the device's coarser grid is convergence.

        A device snapping a written setpoint onto its own grid moves it
        by at most half a reported step.
        """
        bt = _make_bt(reported_target=21.5, commanded=21.3)
        bt.hass.states.get.return_value.attributes["target_temp_step"] = 0.5
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_divergence_beyond_half_step_still_detected(self):
        """More than half a step apart is a genuinely lost write."""
        bt = _make_bt(reported_target=22.0, commanded=21.3)
        bt.hass.states.get.return_value.attributes["target_temp_step"] = 0.5
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_fahrenheit_step_is_compared_as_a_delta(self):
        """A °F device's step converts as an interval, not a temperature."""
        bt = _make_bt(reported_target=70.0, commanded=21.3)
        bt.hass.config.units.temperature_unit = "°F"
        # 70 °F reports as ~21.1 °C; |21.3 - 21.1| = 0.2 K is within half
        # of a 1 °F (~0.56 K) step.
        bt.hass.states.get.return_value.attributes["target_temp_step"] = 1.0
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    def _with_states(self, bt, extra):
        """Serve the TRV state plus per-entity extra states."""
        trv_state = bt.hass.states.get.return_value

        def lookup(entity_id):
            if entity_id in extra:
                return extra[entity_id]
            return trv_state

        bt.hass.states.get.side_effect = lookup

    def _state(self, value):
        state = Mock()
        state.state = value
        state.attributes = dict[str, object]()
        return state

    @pytest.mark.asyncio
    async def test_lost_offset_write_queues_a_cycle(self):
        """A confirmed offset that left the commanded value reconciles."""
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.local_temperature_calibration_entity = "number.offset"
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.last_calibration = 2.0
        trv.calibration_received = True
        self._with_states(bt, {"number.offset": self._state("0.0")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_offset_within_a_step_is_converged(self):
        """A calibration step of quantization is convergence."""
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.local_temperature_calibration_entity = "number.offset"
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.last_calibration = 2.0
        trv.local_calibration_step = 0.5
        trv.calibration_received = True
        self._with_states(bt, {"number.offset": self._state("1.8")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_offset_one_step_below_the_command_is_converged(self):
        """A truncated offset count is the command, not a divergence.

        The device reports 6.2 for a written 6.3 on a 0.1 K grid; a tick
        that called this a divergence would queue a cycle whose write
        the device answers with the same 6.2, every five minutes.
        """
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.local_temperature_calibration_entity = "number.offset"
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.last_calibration = 6.3
        trv.local_calibration_step = 0.1
        trv.calibration_received = True
        self._with_states(bt, {"number.offset": self._state("6.2")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_offset_two_steps_below_the_command_queues_a_cycle(self):
        """Two steps of distance on a 0.1 K grid is a lost write."""
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.local_temperature_calibration_entity = "number.offset"
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.last_calibration = 6.3
        trv.local_calibration_step = 0.1
        trv.calibration_received = True
        self._with_states(bt, {"number.offset": self._state("6.1")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.parametrize(
        ("published", "diverged"),
        [("35.6", False), ("32.0", True)],
        ids=["holds_the_command", "lost_it"],
    )
    @pytest.mark.asyncio
    async def test_an_offset_published_in_fahrenheit_is_compared_in_kelvin(
        self, published, diverged
    ):
        """A Celsius ``temperature`` number on a °F system reports 2 K as 35.6.

        Home Assistant converts such a number as an absolute temperature, so
        the device holding the commanded 2 K is converged, and one back at
        0 K, published as 32 °F, has lost the write.
        """
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.local_temperature_calibration_entity = "number.offset"
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.last_calibration = 2.0
        trv.local_calibration_step = 0.5
        trv.calibration_received = True
        self._with_states(
            bt,
            {
                "number.offset": State(
                    "number.offset",
                    published,
                    {"unit_of_measurement": "°F", "device_class": "temperature"},
                )
            },
        )
        await reconcile_tick(bt)
        assert bt.control_queue_task.put_nowait.called is diverged

    @pytest.mark.asyncio
    async def test_unconfirmed_offset_write_is_left_to_the_write_path(self):
        """An in-flight offset write is not the reconciler's business."""
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.local_temperature_calibration_entity = "number.offset"
        trv.calibration = CalibrationOutput.LOCAL_BASED
        trv.last_calibration = 2.0
        trv.calibration_received = False
        self._with_states(bt, {"number.offset": self._state("0.0")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_lost_valve_write_queues_a_cycle(self):
        """A valve-position entity far off the commanded percent reconciles."""
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.valve_position_entity = "number.valve"
        trv.valve_position_writable = True
        trv.last_valve_percent = 80
        self._with_states(bt, {"number.valve": self._state("0")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_valve_within_tolerance_is_converged(self):
        """Small valve deviations are the device's own business."""
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.valve_position_entity = "number.valve"
        trv.valve_position_writable = True
        trv.last_valve_percent = 80
        self._with_states(bt, {"number.valve": self._state("77")})
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_quirk_driven_valve_is_not_held_to_a_read_only_entity(self):
        """A valve the quirk writes is not compared with what a sensor reports.

        Only a position written to the number entity can be read back as
        the commanded one. A quirk reaches the valve through a channel of its
        own, so a read-only position entity reporting something else is no
        lost write and must not queue a cycle on every tick.
        """
        bt = _make_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.model_quirks.override_set_valve = AsyncMock(return_value=True)
        trv.valve_position_entity = "number.valve"
        trv.valve_position_writable = False
        trv.last_valve_percent = 80
        self._with_states(bt, {"number.valve": self._state("0")})

        assert trv.capabilities().supports_valve_write is True
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconcile_probe_is_not_recorded(self):
        """The periodic probe leaves no flight-recorder entry.

        It shares the observe-decide step with the control cycle but
        must not fill the recorder ring.
        """
        bt = _make_bt()
        await reconcile_tick(bt)
        assert len(bt.flight_recorder) == 0

    @pytest.mark.asyncio
    async def test_reconcile_probe_leaves_kernel_state_untouched(self):
        """The periodic probe advances no kernel region.

        An unreachable TRV would otherwise accrue reachability retries
        (counter and backoff) on every probe without any real retry.
        """
        bt = _make_bt()
        bt.hass.states.get.return_value = None
        state_before = bt.kernel_state
        retry_before = {
            entity_id: region.retry_count
            for entity_id, region in state_before.reachability.items()
        }

        await reconcile_tick(bt)

        assert bt.kernel_state is state_before
        assert {
            entity_id: region.retry_count
            for entity_id, region in bt.kernel_state.reachability.items()
        } == retry_before

    @pytest.mark.asyncio
    async def test_paused_during_startup_and_maintenance(self):
        """The tick is inert while startup or ignore_states is active."""
        bt = _make_bt(reported_target=18.0)
        bt.startup_running = True
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

        bt = _make_bt(reported_target=18.0)
        bt.ignore_states = True
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()


def _close_coro(coro, name=None):
    """Close an untracked coroutine to avoid RuntimeWarning."""
    coro.close()
    return Mock()


def _control_bt():
    bt = _make_bt()
    bt._temperature_lock = asyncio.Lock()
    bt.task_manager = Mock(create_task=Mock(side_effect=_close_coro))
    bt.real_trvs["climate.trv"].hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    bt.real_trvs["climate.trv"].advanced = {
        "calibration_mode": CalibrationMode.NO_CALIBRATION,
        "calibration": CalibrationOutput.TARGET_TEMP_BASED,
        "no_off_system_mode": False,
    }
    bt.real_trvs["climate.trv"].system_mode_received = False
    bt.real_trvs["climate.trv"].target_temperature_received = False
    bt.real_trvs["climate.trv"].calibration_received = False
    return bt


async def _run_setpoint_cycle(bt, target):
    """Run one control_trv cycle that wants ``target`` written."""
    with (
        patch(f"{_CTRL}.convert_outbound_states") as conv,
        patch(f"{_CTRL}.set_temperature", autospec=True) as set_temperature,
        patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
        patch(f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        conv.return_value = {"temperature": target, "system_mode": HVACMode.HEAT}
        await control_trv(bt, "climate.trv")
    return set_temperature


class TestControlWatchdog:
    """The reconcile tick reports a stalled loop, not a quiet one."""

    @staticmethod
    def _stalled(bt):
        """Put the last completed cycle well beyond the watchdog's age."""
        bt.kernel_state = replace(bt.kernel_state, last_control_monotonic=1_000.0)
        bt.clock.monotonic_value = 1_000.0 + WATCHDOG_MAX_AGE_S + 60.0
        return bt

    @pytest.mark.asyncio
    async def test_a_diverged_device_behind_a_stalled_loop_is_reported(self, caplog):
        """Work is outstanding and no cycle has run for longer than the age.

        That is the silent hang the watchdog exists for: it is logged as an
        error and a cycle is queued.
        """
        bt = self._stalled(_make_bt(reported_target=18.0, commanded=21.0))

        with caplog.at_level(logging.ERROR):
            await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_called_once()
        assert any("control watchdog" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_a_converged_room_is_quiet_however_long_ago_the_last_cycle_ran(
        self, caplog
    ):
        """A room whose devices hold the intent has nothing for a cycle to do.

        Without a calibration mode that recomputes, a room holding its
        temperature produces no cycle at all, and the age of the last one
        says nothing about the loop.
        """
        bt = self._stalled(_make_bt(reported_target=21.0, commanded=21.0))

        with caplog.at_level(logging.ERROR):
            await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_not_called()
        assert not any("control watchdog" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_a_diverged_device_behind_a_recent_cycle_is_not_reported(
        self, caplog
    ):
        """A divergence with a recent cycle is ordinary reconciliation."""
        bt = _make_bt(reported_target=18.0, commanded=21.0)
        bt.kernel_state = replace(bt.kernel_state, last_control_monotonic=1_000.0)
        bt.clock.monotonic_value = 1_060.0

        with caplog.at_level(logging.ERROR):
            await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_called_once()
        assert not any("control watchdog" in r.message for r in caplog.records)


class TestBudgetRetry:
    """A budget-deferred setpoint write schedules its own follow-up.

    Returning success without one loses the write: the reconciler
    compares the device against the last value actually written, which
    the device still matches.
    """

    def _capture_retries(self, bt):
        """Collect the budget retries the cycles schedule.

        Every setpoint that goes out also starts a confirmation watchdog;
        those are closed unrun, since only the retries are under test.
        """
        captured = []

        def _create_task(coro, name=None):
            if name is not None and "budget_retry" in name:
                captured.append((coro, name))
            else:
                coro.close()
            return Mock()

        bt.task_manager.create_task = Mock(side_effect=_create_task)
        return captured

    @pytest.mark.asyncio
    async def test_deferred_write_schedules_a_retry_cycle(self):
        """The deferred setpoint is re-requested when the budget reopens."""
        bt = _control_bt()
        captured = self._capture_retries(bt)
        await _run_setpoint_cycle(bt, target=22.0)
        assert captured == []

        bt.clock.advance(10.0)
        deferring_cycle = Context(user_id="a-user")
        bt.context = deferring_cycle
        set_temperature = await _run_setpoint_cycle(bt, target=23.0)
        set_temperature.assert_not_called()
        assert len(captured) == 1
        coro, name = captured[0]
        assert "budget_retry" in name
        # The deferring cycle has ended before the retry fires.
        bt.context = bt.command_contexts.open_unrelated()

        with patch("asyncio.sleep", new=AsyncMock()):
            await coro
        bt.control_queue_task.put_nowait.assert_called_once()
        # The retry answers the cause of the cycle that deferred the write.
        retry_context = bt.command_contexts.open()
        assert retry_context.parent_id == deferring_cycle.id
        assert bt.real_trvs["climate.trv"].budget_retry_pending is False

    @pytest.mark.asyncio
    async def test_repeated_defers_schedule_only_one_retry(self):
        """Back-to-back defers coalesce into a single pending retry."""
        bt = _control_bt()
        captured = self._capture_retries(bt)
        await _run_setpoint_cycle(bt, target=22.0)
        bt.clock.advance(5.0)
        await _run_setpoint_cycle(bt, target=23.0)
        bt.clock.advance(5.0)
        await _run_setpoint_cycle(bt, target=23.5)
        assert len(captured) == 1
        captured[0][0].close()

    @pytest.mark.asyncio
    async def test_a_coalesced_retry_answers_the_latest_deferring_cycle(self):
        """The one pending retry writes under the cause of the last deferral."""
        bt = _control_bt()
        captured = self._capture_retries(bt)
        await _run_setpoint_cycle(bt, target=22.0)
        first, latest = Context(user_id="first"), Context(user_id="latest")
        bt.clock.advance(5.0)
        bt.context = first
        await _run_setpoint_cycle(bt, target=23.0)
        bt.clock.advance(5.0)
        bt.context = latest
        await _run_setpoint_cycle(bt, target=23.5)
        assert len(captured) == 1

        with patch("asyncio.sleep", new=AsyncMock()):
            await captured[0][0]

        assert bt.command_contexts.open().parent_id == latest.id


class TestWatchdogHeartbeat:
    """Every deliberate control_trv outcome refreshes the watchdog.

    The watchdog detects the silent hang. Skipping an unavailable TRV,
    deferring a write to the budget, or skipping calibration on a failed
    offset read are deliberate decisions of a live loop — without a
    heartbeat they read as a stall and produce a forced cycle (and an
    ERROR log) every reconcile tick.
    """

    @pytest.mark.asyncio
    async def test_unavailable_trv_stamps_heartbeat(self):
        """The unavailable-TRV skip still counts as a completed cycle."""
        bt = _control_bt()
        bt.hass.states.get.return_value = None
        bt.clock.advance(50.0)
        with patch("asyncio.sleep", new=AsyncMock()):
            result = await control_trv(bt, "climate.trv")
        assert result is True
        assert bt.kernel_state.last_control_monotonic == 50.0

    async def _run_setpoint(self, bt, target):
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(f"{_CTRL}.set_temperature", autospec=True) as set_temperature,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {"temperature": target, "system_mode": HVACMode.HEAT}
            await control_trv(bt, "climate.trv")
        return set_temperature

    @pytest.mark.asyncio
    async def test_budget_deferred_write_stamps_heartbeat(self):
        """A budget-deferred setpoint write still counts as a cycle."""
        bt = _control_bt()
        await self._run_setpoint(bt, target=22.0)
        bt.clock.advance(10.0)
        set_temperature = await self._run_setpoint(bt, target=23.0)
        set_temperature.assert_not_called()
        assert bt.kernel_state.last_control_monotonic == 10.0

    @pytest.mark.asyncio
    async def test_failed_offset_read_stamps_heartbeat(self):
        """A calibration skipped on a failed offset read still counts."""
        bt = _control_bt()
        bt.real_trvs["climate.trv"].advanced = {
            "calibration_mode": CalibrationMode.DEFAULT,
            "calibration": CalibrationOutput.LOCAL_BASED,
            "no_off_system_mode": False,
        }
        bt.clock.advance(70.0)
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(f"{_CTRL}._get_valve_control", return_value=(None, None)),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=None),
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {
                "local_temperature_calibration": 1.0,
                "system_mode": HVACMode.HEAT,
            }
            result = await control_trv(bt, "climate.trv")
        assert result is True
        assert bt.kernel_state.last_control_monotonic == 70.0


class TestWriteBudget:
    """Non-safety setpoint writes keep a minimum spacing per TRV."""

    async def _run(self, bt, target):
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(f"{_CTRL}.set_temperature", autospec=True) as set_temperature,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {"temperature": target, "system_mode": HVACMode.HEAT}
            result = await control_trv(bt, "climate.trv")
        return result, set_temperature

    @pytest.mark.asyncio
    async def test_first_write_passes_and_stamps_budget(self):
        """The first write goes through and records the write time."""
        bt = _control_bt()
        bt.clock.advance(100.0)
        result, set_temperature = await self._run(bt, target=22.0)
        assert result is True
        set_temperature.assert_called_once()
        assert bt.real_trvs["climate.trv"].last_write_monotonic["setpoint"] == 100.0

    @pytest.mark.asyncio
    async def test_write_within_budget_window_is_deferred(self):
        """A second non-safety write within 30 s is deferred."""
        bt = _control_bt()
        await self._run(bt, target=22.0)
        bt.clock.advance(10.0)
        result, set_temperature = await self._run(bt, target=23.0)
        assert result is True
        set_temperature.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_after_budget_window_passes(self):
        """Once the window has passed, the next write goes through."""
        bt = _control_bt()
        await self._run(bt, target=22.0)
        bt.clock.advance(30.0)
        _, set_temperature = await self._run(bt, target=23.0)
        set_temperature.assert_called_once()

    @pytest.mark.asyncio
    async def test_frost_floor_write_bypasses_budget(self):
        """A setpoint rewritten by the safety hull ignores the budget."""
        bt = _control_bt()
        await self._run(bt, target=22.0)
        bt.clock.advance(1.0)
        # 1.0 °C is below the 5.0 °C frost floor -> hull rewrites -> bypass
        _, set_temperature = await self._run(bt, target=1.0)
        set_temperature.assert_called_once()
        assert set_temperature.call_args[0][2] == 5.0


class TestOffsetWriteBudget:
    """Calibration-offset writes keep the same per-TRV spacing."""

    def _offset_bt(self):
        bt = _control_bt()
        bt.real_trvs["climate.trv"].advanced = {
            "calibration_mode": CalibrationMode.DEFAULT,
            "calibration": CalibrationOutput.LOCAL_BASED,
            "no_off_system_mode": False,
        }
        bt.real_trvs["climate.trv"].calibration_received = True
        bt.real_trvs["climate.trv"].last_calibration = 0.0
        bt.real_trvs["climate.trv"].min_local_calibration = -5.0
        bt.real_trvs["climate.trv"].max_local_calibration = 5.0
        return bt

    async def _run(self, bt, calibration_offset):
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(f"{_CTRL}._get_valve_control", return_value=(None, None)),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=0.0),
            patch(
                f"{_CTRL}.set_calibration_offset", autospec=True, return_value=True
            ) as set_off,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {
                "local_temperature_calibration": calibration_offset,
                "system_mode": HVACMode.HEAT,
            }
            result = await control_trv(bt, "climate.trv")
        return result, set_off

    @pytest.mark.asyncio
    async def test_first_offset_write_passes_and_stamps_budget(self):
        """The first offset write goes through and records its time."""
        bt = self._offset_bt()
        bt.clock.advance(100.0)
        result, set_off = await self._run(bt, calibration_offset=2.0)
        assert result is True
        set_off.assert_called_once()
        trv = bt.real_trvs["climate.trv"]
        assert trv.last_write_monotonic["offset"] == 100.0

    @pytest.mark.asyncio
    async def test_offset_write_within_budget_window_is_skipped(self):
        """A second offset write within 30 s is skipped, not blocking."""
        bt = self._offset_bt()
        await self._run(bt, calibration_offset=2.0)
        bt.real_trvs["climate.trv"].calibration_received = True
        bt.clock.advance(10.0)
        result, set_off = await self._run(bt, calibration_offset=3.0)
        assert result is True
        set_off.assert_not_called()

    @pytest.mark.asyncio
    async def test_offset_write_after_budget_window_passes(self):
        """Once the window has passed, the next offset write goes through."""
        bt = self._offset_bt()
        await self._run(bt, calibration_offset=2.0)
        bt.real_trvs["climate.trv"].calibration_received = True
        bt.clock.advance(30.0)
        _, set_off = await self._run(bt, calibration_offset=3.0)
        set_off.assert_called_once()

    @pytest.mark.asyncio
    async def test_offset_budget_is_independent_of_the_setpoint_budget(self):
        """An offset write does not consume the setpoint channel's slot."""
        bt = self._offset_bt()
        await self._run(bt, calibration_offset=2.0)
        assert "setpoint" not in bt.real_trvs["climate.trv"].last_write_monotonic


class TestValveWriteBudget:
    """Direct valve writes keep the same per-TRV spacing; 0 % bypasses."""

    async def _run(self, bt, percent):
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(
                f"{_CTRL}._get_valve_control",
                return_value=({"valve_percent": percent}, "test"),
            ),
            patch(f"{_CTRL}.set_valve", autospec=True, return_value=True) as set_valve,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {"system_mode": HVACMode.HEAT}
            result = await control_trv(bt, "climate.trv")
        return result, set_valve

    @pytest.mark.asyncio
    async def test_first_valve_write_passes_and_stamps_budget(self):
        """The first valve write goes through and records its time."""
        bt = _control_bt()
        bt.clock.advance(100.0)
        result, set_valve = await self._run(bt, percent=50)
        assert result is True
        set_valve.assert_called_once()
        assert bt.real_trvs["climate.trv"].last_write_monotonic["valve"] == 100.0

    @pytest.mark.asyncio
    async def test_valve_write_within_budget_window_is_skipped(self):
        """A second valve write within 30 s is skipped."""
        bt = _control_bt()
        await self._run(bt, percent=50)
        bt.clock.advance(10.0)
        _, set_valve = await self._run(bt, percent=60)
        set_valve.assert_not_called()

    @pytest.mark.asyncio
    async def test_closing_the_valve_bypasses_the_budget(self):
        """A 0 % command (overheat-safe direction) ignores the budget."""
        bt = _control_bt()
        await self._run(bt, percent=50)
        bt.clock.advance(1.0)
        _, set_valve = await self._run(bt, percent=0)
        set_valve.assert_called_once()
        assert set_valve.call_args[0][2] == 0

    @pytest.mark.asyncio
    async def test_valve_write_after_budget_window_passes(self):
        """Once the window has passed, the next valve write goes through."""
        bt = _control_bt()
        await self._run(bt, percent=50)
        bt.clock.advance(30.0)
        _, set_valve = await self._run(bt, percent=60)
        set_valve.assert_called_once()


class TestValveReadback:
    """A held valve position is judged by what the device's entities report.

    A control cycle skips a valve write only when the entities it set still
    report the position, or report nothing to check it against. The
    reconcile tick queues a cycle only for an entity that reports a
    different position.
    """

    VALVE = "number.valve"
    OPENING = "number.valve_opening_degree"
    CLOSING = "number.valve_closing_degree"

    def _bt(self, states, *, method="adapter", readings=None, last_percent=50):
        """A TRV that last wrote ``last_percent`` through ``method``, with these states."""
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.valve_position_entity = self.VALVE
        trv.valve_position_writable = True
        trv.last_valve_percent = last_percent
        trv.last_valve_method = method
        trv.model_quirks.valve_readings = Mock(
            return_value=[] if readings is None else readings
        )
        trv_state = bt.hass.states.get.return_value
        bt.hass.states.get.side_effect = lambda entity_id: states.get(
            entity_id, trv_state
        )
        return bt

    @staticmethod
    def _number(entity_id, value, *, assumed=False):
        attributes = {"assumed_state": True} if assumed else {}
        return State(entity_id, value, attributes)

    async def _cycle_writes(self, bt, percent=50):
        """Run a cycle that wants ``percent`` and answer whether it wrote."""
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(
                f"{_CTRL}._get_valve_control",
                return_value=({"valve_percent": percent}, "test"),
            ),
            patch(f"{_CTRL}.set_valve", autospec=True, return_value=True) as set_valve,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {"system_mode": HVACMode.HEAT}
            await control_trv(bt, "climate.trv")
        return set_valve.called

    async def _tick_queues(self, bt):
        """Run a reconcile tick and answer whether it queued a cycle."""
        bt.control_queue_task.put_nowait.reset_mock()
        await reconcile_tick(bt)
        return bt.control_queue_task.put_nowait.called

    @pytest.mark.asyncio
    async def test_a_held_position_is_not_written_again(self):
        """An entity reporting the written position skips the write."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "50")})
        assert await self._cycle_writes(bt) is False
        assert await self._tick_queues(bt) is False

    @pytest.mark.asyncio
    async def test_a_lost_position_is_written_again(self):
        """An entity reporting another position takes the write again."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "10")})
        assert await self._cycle_writes(bt) is True
        assert await self._tick_queues(bt) is True

    @pytest.mark.asyncio
    async def test_an_assumed_position_is_written_on_every_cycle(self):
        """An assumed state repeats the command, so it confirms nothing."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "50", assumed=True)})
        assert await self._cycle_writes(bt) is True

    @pytest.mark.asyncio
    async def test_an_assumed_closed_valve_is_rewritten_within_the_budget(self):
        """Repeating an assumed 0 % gains no safety, so it waits for its slot.

        Closing bypasses the valve budget, but a closed valve that only an
        assumed state reports would otherwise go out on every cycle.
        """
        bt = self._bt(
            {self.VALVE: self._number(self.VALVE, "0", assumed=True)}, last_percent=0
        )
        writes = [await self._cycle_writes(bt, percent=0) for _ in range(3)]
        assert writes == [True, False, False]

    @pytest.mark.asyncio
    async def test_a_closed_valve_that_opened_is_closed_again_at_once(self):
        """A reported opening where 0 % was written still bypasses the budget."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "40")}, last_percent=0)
        writes = [await self._cycle_writes(bt, percent=0) for _ in range(3)]
        assert writes == [True, True, True]

    @pytest.mark.asyncio
    async def test_an_assumed_position_alone_queues_no_cycle(self):
        """A matching assumed state is no lost write, or every tick would queue one."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "50", assumed=True)})
        assert await self._tick_queues(bt) is False

    @pytest.mark.asyncio
    async def test_an_assumed_position_someone_else_sent_reconciles(self):
        """A different assumed value is a later command that replaced this one."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "10", assumed=True)})
        assert await self._tick_queues(bt) is True

    @pytest.mark.asyncio
    async def test_a_quirk_write_is_read_back_through_every_number_it_set(self):
        """A lost closing degree is a lost position, whatever the opening says."""
        readings = [
            ValveReading(self._number(self.OPENING, "50"), 50.0),
            ValveReading(self._number(self.CLOSING, "100"), 50.0),
        ]
        bt = self._bt(
            {self.VALVE: self._number(self.VALVE, "50")},
            method="override",
            readings=readings,
        )
        assert await self._cycle_writes(bt) is True
        assert await self._tick_queues(bt) is True

    @pytest.mark.asyncio
    async def test_a_quirk_with_nothing_to_read_leaves_the_adopted_entity_alone(self):
        """A quirk naming no number keeps the write; the adopted entity is not asked.

        A TRVZB holds the bump opening on purpose while the write that
        follows it is due, and its opening degree is the adopted valve
        entity, so reading that entity here would cancel the bump.
        """
        bt = self._bt(
            {self.VALVE: self._number(self.VALVE, "60")}, method="override", readings=[]
        )
        assert await self._cycle_writes(bt) is False
        assert await self._tick_queues(bt) is False

    @pytest.mark.asyncio
    async def test_a_quirk_without_readings_is_read_through_the_adopted_entity(self):
        """A valve quirk that names no numbers is checked as an adapter write."""
        bt = self._bt({self.VALVE: self._number(self.VALVE, "10")}, method="override")
        trv = bt.real_trvs["climate.trv"]
        trv.model_quirks = Mock(
            spec=["override_set_valve", "override_set_temperature"],
            override_set_valve=AsyncMock(return_value=True),
            override_set_temperature=AsyncMock(return_value=False),
        )
        assert await self._tick_queues(bt) is True


class TestValveKeepalive:
    """A head that forgets an opening it is not written again is written in time.

    A Bosch BTH-RA hands its valve back to its own controller after a quarter
    of an hour without a write, and that controller sets a demand of its own.
    A quirk declaring a keepalive interval has the held opening written again
    once the interval has passed since the last valve write, from the control
    cycle and from the reconcile tick alike. A closed valve is kept alive while
    the intent heats and left alone while it holds the TRV off.
    """

    VALVE = "number.valve"
    INTERVAL = 480.0
    WRITTEN_AT = 1_000.0

    def _bt(
        self,
        *,
        keepalive=True,
        last_percent=50,
        output=CalibrationOutput.DIRECT_VALVE_BASED,
    ):
        """A TRV whose valve holds ``last_percent``, last written at ``WRITTEN_AT``."""
        bt = _control_bt()
        bt.clock.monotonic_value = self.WRITTEN_AT
        trv = bt.real_trvs["climate.trv"]
        trv.advanced = {**trv.advanced, "calibration": output}
        trv.valve_position_entity = self.VALVE
        trv.valve_position_writable = True
        trv.last_valve_percent = last_percent
        trv.last_valve_method = "adapter"
        trv.last_write_monotonic["valve"] = self.WRITTEN_AT
        trv.last_valve_written_monotonic = self.WRITTEN_AT
        if keepalive:
            trv.model_quirks.VALVE_KEEPALIVE_INTERVAL_SECONDS = self.INTERVAL
        valve = State(self.VALVE, str(last_percent))
        trv_state = bt.hass.states.get.return_value
        bt.hass.states.get.side_effect = lambda entity_id: (
            valve if entity_id == self.VALVE else trv_state
        )
        return bt

    async def _cycle_writes(self, bt, percent=50, *, taken=True):
        """Run a cycle that wants ``percent``; return the openings it wrote.

        A write the channel takes records its opening on the TRV the way
        the delegate records it; one it refuses records nothing.
        """
        trv = bt.real_trvs["climate.trv"]

        async def _set_valve(_bt, _entity_id, written):
            if taken:
                trv.last_valve_percent = written
            return taken

        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(
                f"{_CTRL}._get_valve_control",
                return_value=({"valve_percent": percent}, "test"),
            ),
            patch(
                f"{_CTRL}.set_valve", autospec=True, side_effect=_set_valve
            ) as set_valve,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {"system_mode": HVACMode.HEAT}
            await control_trv(bt, "climate.trv")
        return [call.args[2] for call in set_valve.call_args_list]

    async def _tick_queues(self, bt):
        """Run a reconcile tick and answer whether it queued a cycle."""
        bt.control_queue_task.put_nowait.reset_mock()
        await reconcile_tick(bt)
        return bt.control_queue_task.put_nowait.called

    @pytest.mark.asyncio
    async def test_a_refused_keepalive_is_taken_again_by_the_retry(self):
        """A keepalive the channel refused goes out with the next free budget slot.

        The head has not been written since the opening it holds, so the
        window it falls back after keeps running; waiting another interval
        would let it run out.
        """
        bt = self._bt()
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL
        refused = await self._cycle_writes(bt, taken=False)
        bt.clock.monotonic_value += MIN_WRITE_INTERVAL_S
        retried = await self._cycle_writes(bt)

        assert (refused, retried) == ([50], [50])

    @pytest.mark.asyncio
    async def test_a_held_opening_is_written_again_once_the_interval_passed(self):
        """The repeat waits for the interval and then starts it afresh."""
        bt = self._bt()
        writes = []
        for elapsed in (self.INTERVAL - 1.0, self.INTERVAL, self.INTERVAL + 60.0):
            bt.clock.monotonic_value = self.WRITTEN_AT + elapsed
            writes.append(await self._cycle_writes(bt))

        assert writes == [[], [50], []]

    @pytest.mark.asyncio
    async def test_the_reconcile_tick_queues_a_cycle_once_the_keepalive_is_due(self):
        """A head that holds its opening gets a cycle only for the keepalive."""
        bt = self._bt()
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL - 1.0
        before = await self._tick_queues(bt)
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL
        due = await self._tick_queues(bt)

        assert (before, due) == (False, True)

    @pytest.mark.asyncio
    async def test_a_changed_opening_is_written_without_waiting_for_the_keepalive(self):
        """The keepalive adds writes; it holds back none the budget lets through."""
        bt = self._bt()
        bt.clock.monotonic_value = self.WRITTEN_AT + MIN_WRITE_INTERVAL_S
        assert await self._cycle_writes(bt, percent=60) == [60]

    @pytest.mark.parametrize(
        "setup",
        [
            pytest.param({"keepalive": False}, id="no-keepalive-quirk"),
            pytest.param(
                {"output": CalibrationOutput.TARGET_TEMP_BASED}, id="setpoint-driven"
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_valve_without_a_due_keepalive_is_left_alone(self, setup):
        """Only a valve the quirk keeps alive under valve control is repeated.

        A head without the quirk holds what it was written, and a head
        steered through its setpoint holds no valve demand of Better
        Thermostat's.
        """
        bt = self._bt(**setup)
        percent = bt.real_trvs["climate.trv"].last_valve_percent
        bt.clock.monotonic_value = self.WRITTEN_AT + 4 * self.INTERVAL

        assert await self._tick_queues(bt) is False
        assert await self._cycle_writes(bt, percent=percent) == []

    @pytest.mark.asyncio
    async def test_a_closed_valve_is_kept_alive_while_the_intent_heats(self):
        """A head held shut in heat mode is written its 0 % again in time.

        Left to its own controller, a head whose setpoint stays above its
        reading would open the valve Better Thermostat holds shut.
        """
        bt = self._bt(last_percent=0)
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL - 1.0
        before = (await self._tick_queues(bt), await self._cycle_writes(bt, 0))
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL
        due = (await self._tick_queues(bt), await self._cycle_writes(bt, 0))

        assert (before, due) == ((False, []), (True, [0]))

    @pytest.mark.asyncio
    async def test_a_refused_closed_keepalive_waits_for_the_write_spacing(self):
        """A closure the valve still holds gains nothing from going out early.

        A refused 0 % keepalive stays due, but the next cycle inside the
        write spacing does not repeat it; the one after the spacing does.
        """
        bt = self._bt(last_percent=0)
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL
        bt.real_trvs["climate.trv"].last_write_monotonic["valve"] = (
            bt.clock.monotonic_value
        )
        early = await self._cycle_writes(bt, 0, taken=False)
        bt.clock.monotonic_value += MIN_WRITE_INTERVAL_S
        spaced = await self._cycle_writes(bt, 0)

        assert (early, spaced) == ([], [0])

    @pytest.mark.asyncio
    async def test_a_closed_valve_is_left_alone_while_the_intent_is_off(self):
        """A head Better Thermostat holds off is not written its 0 % again.

        It stays shut for as long as nothing calls for heat, and a write
        every interval over those hours would only cost its battery.
        """
        bt = self._bt(last_percent=0)
        bt.call_for_heat = False
        bt.hass.states.get.return_value.state = HVACMode.OFF
        bt.clock.monotonic_value = self.WRITTEN_AT + 4 * self.INTERVAL

        assert await self._tick_queues(bt) is False
        assert await self._cycle_writes(bt, percent=0) == []

    @pytest.mark.asyncio
    async def test_a_head_that_reports_no_state_gets_no_keepalive_cycle(self):
        """A head that is not on the air is due a keepalive nobody can deliver.

        A cycle skips the head, so it stays due, and a tick that queued a
        cycle for it would queue one on every tick until it reports again.
        """
        bt = self._bt()
        bt.hass.states.get.return_value.state = STATE_UNAVAILABLE
        bt.clock.monotonic_value = self.WRITTEN_AT + self.INTERVAL

        assert await self._tick_queues(bt) is False


class TestValveReadbackInEntityUnits:
    """A valve entity is read back on the grid the write scaled onto.

    Each case writes ``percent`` to an entity publishing ``grid`` (min, max,
    step). The held value is what the entity reports once it took the
    write, the lost value one a device that dropped it could report.
    """

    VALVE = "number.valve"

    def _readback(self, grid, percent, reported):
        minimum, maximum, step = grid
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.valve_position_entity = self.VALVE
        trv.valve_position_writable = True
        trv.last_valve_percent = percent
        trv.last_valve_method = "adapter"
        valve = State(
            self.VALVE, reported, {"min": minimum, "max": maximum, "step": step}
        )
        trv_state = bt.hass.states.get.return_value
        bt.hass.states.get.side_effect = lambda entity_id: (
            valve if entity_id == self.VALVE else trv_state
        )
        return _valve_readback(bt, trv, percent)

    @pytest.mark.parametrize(
        ("grid", "percent", "held", "lost"),
        [
            pytest.param((0, 255, 1), 50, "128", "30", id="0-255"),
            pytest.param((0, 100, 20), 30, "40", "80", id="step-20"),
            pytest.param((10, 100, 1), 0, "10", "40", id="minimum-above-zero"),
            pytest.param((0, 100, 10), 30, "20", "70", id="truncated-one-step"),
            pytest.param((0, 99, 1), 100, "99", "50", id="0-99"),
            pytest.param((0, 100, 1), 50, "54", "56", id="0-100-unchanged"),
            pytest.param((0, 255, 1), 50, "138", "142", id="0-255-five-percent"),
            pytest.param((0, 100, 20), 40, "20", "60", id="step-20-one-step-up"),
            pytest.param((0, 100, 100), 100, "100", "0", id="step-spans-the-range"),
            pytest.param(
                (0.005, 0.015, 0.001), 0, "0.005", "0.012", id="hundredths-grid"
            ),
        ],
    )
    def test_a_held_value_holds_and_a_lost_one_diverges(
        self, grid, percent, held, lost
    ):
        """The grid decides what counts as held, not the raw percentage."""
        assert self._readback(grid, percent, held) is ValveReadback.HOLDS
        assert self._readback(grid, percent, lost) is ValveReadback.DIVERGED

    @pytest.mark.parametrize(
        "grid",
        [
            pytest.param((50, 50, 1), id="empty-range"),
            pytest.param((100, 0, 1), id="inverted-range"),
            pytest.param(("low", 100, 1), id="non-numeric"),
            pytest.param((0, float("inf"), 1), id="infinite"),
        ],
    )
    def test_an_entity_without_a_usable_range_is_not_read(self, grid):
        """No range to scale onto gives no value to compare against."""
        assert self._readback(grid, 50, "0") is ValveReadback.UNREADABLE

    def test_a_quirk_number_without_a_usable_range_is_not_read(self):
        """A number the quirk names but that publishes no range is skipped."""
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.last_valve_percent = 50
        trv.last_valve_method = "override"
        number = State(self.VALVE, "0", {"min": 50, "max": 50})
        trv.model_quirks.valve_readings = Mock(
            return_value=[ValveReading(number, 50.0)]
        )
        assert _valve_readback(bt, trv, 50) is ValveReadback.UNREADABLE


class TestAClosedValveReportedOpen:
    """A closed valve is not written again unless the device reports it open."""

    async def _close(self, valve_position, percent=0, answered=False, bt=None):
        bt = bt or _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.last_valve_percent = percent
        trv.valve_position = valve_position
        trv.valve_report_answered = answered
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(
                f"{_CTRL}._get_valve_control",
                return_value=({"valve_percent": percent}, "hvac_off"),
            ),
            patch(f"{_CTRL}.set_valve", autospec=True, return_value=True) as set_valve,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {"system_mode": HVACMode.OFF}
            await control_trv(bt, "climate.trv")
        return [call.args[2] for call in set_valve.await_args_list]

    @pytest.mark.parametrize("valve_position", [60.0, 0.6])
    @pytest.mark.asyncio
    async def test_a_valve_reported_open_again_is_closed_again(self, valve_position):
        """The position is a percentage on some devices and a fraction on others."""
        assert await self._close(valve_position) == [0]

    @pytest.mark.parametrize("valve_position", [None, 0.0])
    @pytest.mark.asyncio
    async def test_a_valve_reported_closed_is_not_written_again(self, valve_position):
        """The device agrees or reports nothing: no write."""
        assert await self._close(valve_position) == []

    @pytest.mark.asyncio
    async def test_a_report_already_answered_is_not_closed_again(self):
        """The cached position stays open until the device reports again."""
        assert await self._close(60.0, answered=True) == []

    @pytest.mark.asyncio
    async def test_an_open_valve_at_its_target_is_not_written_again(self):
        """Only a closed valve is held against the report; 50 % is not rewritten."""
        assert await self._close(0.5, percent=50) == []

    @pytest.mark.asyncio
    async def test_a_valve_holding_its_target_ends_a_refusal_run(self):
        """Refused writes and a failing valve channel end once the valve holds."""
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.refused_valve_writes = 2
        trv.last_valve_method = "adapter"
        trv.unreachable_write_channels = {
            "valve adapter": WriteOutage(
                since=datetime(2026, 12, 7, 8, tzinfo=UTC), reported_at=0.0
            )
        }

        with patch(f"{_CTRL}._valve_repeat_readback", return_value=ValveReadback.HOLDS):
            assert await self._close(0.0, bt=bt) == []

        assert trv.refused_valve_writes == 0
        assert trv.unreachable_write_channels == {}

    @pytest.mark.asyncio
    async def test_a_valve_holding_its_target_ends_a_run_when_a_keepalive_is_due(self):
        """The keepalive still goes out, and the refusals before it are over."""
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.refused_valve_writes = 2
        trv.last_valve_method = "adapter"
        trv.unreachable_write_channels = {
            "valve adapter": WriteOutage(
                since=datetime(2026, 12, 7, 8, tzinfo=UTC), reported_at=0.0
            )
        }

        with (
            patch(f"{_CTRL}._valve_repeat_readback", return_value=ValveReadback.HOLDS),
            patch(f"{_CTRL}._valve_keepalive_due", return_value=True),
        ):
            assert await self._close(0.0, bt=bt) == [0]

        assert trv.refused_valve_writes == 0
        assert trv.unreachable_write_channels == {}

    @pytest.mark.asyncio
    async def test_a_valve_holding_its_target_leaves_the_other_channels_outage(self):
        """Only the channel that put the position there is back in reach."""
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.last_valve_method = "adapter"
        since = datetime(2026, 12, 7, 8, tzinfo=UTC)
        trv.unreachable_write_channels = {
            "valve adapter": WriteOutage(since=since, reported_at=0.0),
            "valve override": WriteOutage(since=since, reported_at=0.0),
        }

        with patch(f"{_CTRL}._valve_repeat_readback", return_value=ValveReadback.HOLDS):
            assert await self._close(0.0, bt=bt) == []

        assert set(trv.unreachable_write_channels) == {"valve override"}


class TestReconcileOnADualRoleEntity:
    """A device named as both a controlled thermostat and the cooler.

    Exactly one channel drives such a device per cycle, so the setpoint and
    mode it reports while the cooling channel has it belong to that channel.
    """

    SHARED_ID = "climate.trv"

    @classmethod
    def _make_shared_bt(cls, *, hvac_mode_decided, **kwargs):
        bt = _make_bt(**kwargs)
        bt.cooler_entity_id = cls.SHARED_ID
        bt.cool_target_temperature = 24.0
        bt.room_temperature = 26.0
        bt._cooler_last_sent = {"hvac_mode_decided": hvac_mode_decided}
        return bt

    @pytest.mark.asyncio
    async def test_a_device_the_cooling_channel_drives_is_not_read_as_diverged(self):
        """The handover is not a lost write, and no cycle can close it.

        The device holds the cooling setpoint while the heating channel's
        commanded value stands unapplied, so the comparison would report a
        divergence for the whole length of every cooling period.
        """
        bt = self._make_shared_bt(
            hvac_mode_decided=HVACMode.COOL,
            reported_target=24.0,
            commanded=21.0,
            trv_mode=HVACMode.COOL,
        )

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_lost_write_is_still_found_while_the_heating_channel_drives(self):
        """Every cycle the cooling channel sits out is reconciled like any other."""
        bt = self._make_shared_bt(
            hvac_mode_decided=HVACMode.OFF, reported_target=18.0, commanded=21.0
        )

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_heating_mode_under_an_off_cooling_decision_is_not_diverged(self):
        """The heating channel's mode is no lost cooling write.

        The cooling channel decided OFF and handed the device to the heating
        channel, which holds it in a heating mode it reconciles as a TRV.
        """
        bt = self._make_shared_bt(
            hvac_mode_decided=HVACMode.OFF, reported_target=21.0, commanded=21.0
        )

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_distinct_cooler_leaves_every_thermostat_reconciled(self):
        """A cooler of its own never shields a thermostat from the tick."""
        bt = _make_bt(reported_target=18.0, commanded=21.0)
        bt.cooler_entity_id = "climate.split_unit"
        bt.cool_target_temperature = 24.0
        bt._cooler_last_sent = {"hvac_mode_decided": HVACMode.COOL}

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_called_once()


class TestReconcileOfADistinctCooler:
    """A cooler of its own is reconciled against the mode the cycle decided.

    The thermostat around it is converged in every case, so a queued cycle is
    the cooler's doing.
    """

    COOLER_ID = "climate.split_unit"

    @classmethod
    def _make_cooler_bt(cls, *, cooler_state, hvac_mode_decided=HVACMode.OFF):
        bt = _make_bt()
        bt.cooler_entity_id = cls.COOLER_ID
        bt.cool_target_temperature = 24.0
        if hvac_mode_decided is not None:
            bt._cooler_last_sent = {"hvac_mode_decided": hvac_mode_decided}
        trv_state = bt.hass.states.get.return_value
        cooler = State(cls.COOLER_ID, cooler_state, {"temperature": 24.0})
        bt.hass.states.get.side_effect = lambda entity_id: (
            cooler if entity_id == cls.COOLER_ID else trv_state
        )
        return bt

    @pytest.mark.asyncio
    async def test_a_cooler_cooling_against_an_off_decision_queues_a_cycle(self):
        """A lost switch-off or a remote press leaves the unit running."""
        bt = self._make_cooler_bt(cooler_state=HVACMode.COOL)

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_cooler_off_against_a_cool_decision_queues_a_cycle(self):
        """A lost switch-on leaves the room warm."""
        bt = self._make_cooler_bt(
            cooler_state=HVACMode.OFF, hvac_mode_decided=HVACMode.COOL
        )

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_cooler_holding_the_decision_queues_nothing(self):
        """A converged cooler costs no cycle."""
        bt = self._make_cooler_bt(cooler_state=HVACMode.OFF)

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cooler_state", [STATE_UNAVAILABLE, STATE_UNKNOWN])
    async def test_a_cooler_that_says_nothing_queues_nothing(self, cooler_state):
        """A cooler that is away has no mode to compare."""
        bt = self._make_cooler_bt(cooler_state=cooler_state)

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_cooler_without_a_decision_queues_nothing(self):
        """Before the first cycle there is no decision to diverge from."""
        bt = self._make_cooler_bt(cooler_state=HVACMode.COOL, hvac_mode_decided=None)

        await reconcile_tick(bt)

        bt.control_queue_task.put_nowait.assert_not_called()


class TestOffsetReconcileHandoff:
    """What the reconciler calls a divergence, the write path re-asserts.

    Both sides compare the device's report against the value last
    written, with the same tolerance, so a queued cycle is not a no-op
    that leaves the tick re-queueing forever.
    """

    @pytest.fixture(autouse=True)
    def _offset_entity_registered_and_enabled(self):
        """The registry holds the calibration number as an enabled entry."""
        registry = make_entity_registry(make_registry_entry("number.offset"))
        with patch(
            "custom_components.better_thermostat.utils.helpers.er.async_get",
            return_value=registry,
        ):
            yield

    def _diverged_offset_bt(
        self, calibration: CalibrationOutput = CalibrationOutput.LOCAL_BASED
    ):
        bt = _control_bt()
        trv = bt.real_trvs["climate.trv"]
        trv.calibration = calibration
        trv.advanced = {
            "calibration_mode": CalibrationMode.DEFAULT,
            "calibration": calibration,
            "no_off_system_mode": False,
        }
        trv.local_temperature_calibration_entity = "number.offset"
        trv.local_calibration_step = 0.5
        trv.last_calibration = 2.0
        trv.last_calibration_requested = 2.0
        trv.calibration_received = True

        trv_state = bt.hass.states.get.return_value
        offset_state = Mock()
        offset_state.state = "0.0"
        offset_state.attributes = dict[str, object]()
        bt.hass.states.get.side_effect = lambda entity_id: (
            offset_state if entity_id == "number.offset" else trv_state
        )
        return bt

    @pytest.mark.asyncio
    async def test_diverged_offset_queues_a_cycle(self):
        """A confirmed offset the device dropped is a divergence."""
        bt = self._diverged_offset_bt()
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.parametrize(
        "calibration",
        [CalibrationOutput.TARGET_TEMP_BASED, CalibrationOutput.DIRECT_VALVE_BASED],
    )
    @pytest.mark.asyncio
    async def test_the_offset_of_a_trv_calibrated_otherwise_is_no_divergence(
        self, calibration
    ):
        """The offset of a TRV calibrated otherwise is the device's own.

        Such a TRV can still carry a calibration entity, and its offset can
        sit anywhere; no control cycle writes to it, so a cycle queued for
        it would change nothing and the tick would queue one on every pass.
        """
        bt = self._diverged_offset_bt(calibration)
        assert bt.real_trvs["climate.trv"].capabilities().supports_offset_write
        await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_queued_cycle_rewrites_the_offset(self):
        """The cycle the tick asks for actually re-sends the offset."""
        bt = self._diverged_offset_bt()
        with (
            patch(f"{_CTRL}.convert_outbound_states") as conv,
            patch(f"{_CTRL}._get_valve_control", return_value=(None, None)),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=0.0),
            patch(
                f"{_CTRL}.set_calibration_offset", autospec=True, return_value=True
            ) as set_off,
            patch(f"{_CTRL}.set_temperature", autospec=True),
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True),
            patch(
                f"{_DELEGATE}.override_set_hvac_mode", autospec=True, return_value=False
            ),
            patch(
                f"{_CTRL}.override_set_temperature", autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            conv.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 2.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(bt, "climate.trv")

        set_off.assert_awaited_once_with(bt, "climate.trv", 2.0)


class TestReleasedDevices:
    """Released devices are neither re-converged nor commanded."""

    @pytest.mark.asyncio
    async def test_a_released_room_queues_no_cycle_for_its_diverging_cooler(self):
        """A cooler the user runs diverges from the room by design."""
        bt = _make_bt()
        bt.devices_released = True
        bt.cooler_entity_id = "climate.cooler"
        with patch(f"{_CTRL}.cooler_mode_diverges", return_value=True):
            await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_held_room_queues_a_cycle_for_its_diverging_cooler(self):
        """The counterpart: a held cooler that diverges is put back."""
        bt = _make_bt()
        bt.devices_released = False
        bt.cooler_entity_id = "climate.cooler"
        with patch(f"{_CTRL}.cooler_mode_diverges", return_value=True):
            await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_cooler_that_is_a_released_trv_queues_no_cycle(self):
        """A device wired as TRV and as cooler, released on its own, is the user's."""
        bt = _make_bt()
        bt.devices_released = False
        bt.cooler_entity_id = "climate.trv"
        bt.released_trvs = {"climate.trv"}
        with patch(f"{_CTRL}.cooler_mode_diverges", return_value=True):
            await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_trv_released_on_its_own_does_not_hold_back_the_cooler(self):
        """The counterpart: another TRV's release leaves the cooler controlled."""
        bt = _make_bt()
        bt.devices_released = False
        bt.cooler_entity_id = "climate.cooler"
        bt.released_trvs = {"climate.trv"}
        with patch(f"{_CTRL}.cooler_mode_diverges", return_value=True):
            await reconcile_tick(bt)
        bt.control_queue_task.put_nowait.assert_called_once()

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_released_trv_is_not_commanded_and_not_missing(self, scope):
        """A released TRV is left alone without counting as unreachable.

        No write goes out, and no reachability retry is scheduled for it.
        """
        bt = _control_bt()
        release_device(bt, "climate.trv", scope)
        with (
            patch(f"{_CTRL}._schedule_reachability_retry") as retry,
            patch(f"{_CTRL}.set_temperature", autospec=True) as set_temperature,
            patch(f"{_DELEGATE}.set_hvac_mode", autospec=True) as set_hvac_mode,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            result = await control_trv(bt, "climate.trv")
        assert result is True
        retry.assert_not_called()
        set_temperature.assert_not_called()
        set_hvac_mode.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_cycles_retry_answers_the_failed_cycles_cause():
    bt = _control_bt()
    failed_cycle = Context()

    with patch("asyncio.sleep", new=AsyncMock()):
        await _requeue_failed_cycle(bt, 30.0, failed_cycle)

    bt.control_queue_task.put_nowait.assert_called_once()
    assert bt.command_contexts.open().parent_id == failed_cycle.id
