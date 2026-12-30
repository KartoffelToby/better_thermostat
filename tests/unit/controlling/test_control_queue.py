"""Tests for control_queue function in utils/controlling.py."""

import asyncio
import contextlib
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate.const import HVACMode
import pytest

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import running_kernel_state
from custom_components.better_thermostat.core.desired import DesiredState, HeatingBlock
from custom_components.better_thermostat.core.fsm.maintenance import MaintenanceRunning
from custom_components.better_thermostat.core.offset_limit import OffsetAtLimit
from custom_components.better_thermostat.core.recorder import FlightRecorder
from custom_components.better_thermostat.core.snapshot import WorldSnapshot
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils import controlling
from custom_components.better_thermostat.utils.controlling import control_queue
from tests.factories import ThermostatStandIn, trv_record, wall_clock_wait


@pytest.fixture(autouse=True)
def _pauses_on_the_wall_clock(monkeypatch):
    """Run the loop's pauses on the event loop; the stand-in's hass runs no timer."""
    monkeypatch.setattr(controlling, "wait_for_ha_timer", wall_clock_wait)


def _tracked_trv(entity_id: str) -> Trv:
    """Build the record the entity keeps for one controlled TRV."""
    return trv_record(entity_id=entity_id)


def _thermostat(
    stand_in: type[ThermostatStandIn] = ThermostatStandIn,
) -> ThermostatStandIn:
    """Build a heating room at rest that one control cycle can observe."""
    bt = stand_in()
    bt.window_sensor_entity_id = None
    bt.attr_hvac_action = None
    bt.clock = FakeClock()
    bt.kernel_state = running_kernel_state()
    bt.flight_recorder = FlightRecorder()
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.heat_target_temperature = 21.0
    bt.cool_target_temperature = None
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.room_temperature = 20.0
    bt.room_temperature_filtered = None
    bt.temperature_slope = None
    bt.call_for_heat = True
    bt.preset_mode = None
    bt.tolerance = 0.3
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.calculate_heat_loss = AsyncMock()
    return bt


def _idle_room(
    *,
    ignore_states: bool = False,
    in_maintenance: bool = False,
    stand_in: type[ThermostatStandIn] = ThermostatStandIn,
) -> ThermostatStandIn:
    """Build a room whose loop is free to take the next request."""
    bt = _thermostat(stand_in)
    bt.device_name = "test_thermostat"
    if stand_in is ThermostatStandIn:
        bt.in_maintenance = in_maintenance
    bt.ignore_states = ignore_states
    bt.startup_running = False
    bt.calculate_heating_power = AsyncMock()
    bt.cooler_entity_id = None
    bt.real_trvs = dict[str, Trv]()
    return bt


class _HeldPolls:
    """Count the times the loop finds itself held and parks on the hold event."""

    def __init__(self) -> None:
        self.count = 0
        self._patches = contextlib.ExitStack()

    def __enter__(self) -> _HeldPolls:
        inner = controlling._end_offset_at_limit_runs

        def counting(*args, **kwargs):
            self.count += 1
            return inner(*args, **kwargs)

        self._patches.enter_context(
            patch.object(controlling, "_end_offset_at_limit_runs", new=counting)
        )
        return self

    def __exit__(self, *exc_info) -> None:
        self._patches.close()


_MAINTENANCE_RUNTIME_SECONDS = 0.05


class _MaintainedRoom(ThermostatStandIn):
    """A room whose maintenance hold follows its kernel region and clock.

    The entity derives ``in_maintenance`` the same way: a running region
    blocks until it is older than the maximum runtime.
    """

    @property
    def in_maintenance(self) -> bool:
        return self.kernel_state.maintenance.is_blocking(
            self.clock.monotonic(), controlling.MAX_RUN_S
        )


def _room_in_maintenance(*, ignore_states: bool) -> ThermostatStandIn:
    """Build an idle room whose valve maintenance run started at time zero."""
    bt = _idle_room(ignore_states=ignore_states, stand_in=_MaintainedRoom)
    running = MaintenanceRunning(running_since=0.0, next_due=datetime.now(UTC))
    bt.kernel_state = replace(bt.kernel_state, maintenance=running)
    return bt


async def _stop(task: asyncio.Task[None]) -> None:
    """Cancel the queue consumer and wait until it has unwound."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class TestControlQueue:
    """Test control_queue function."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "hold", ["in_maintenance", "ignore_states", "startup_running"]
    )
    async def test_a_held_loop_takes_no_request_until_released(self, hold):
        """A queued request waits while the loop is held, then runs.

        A valve maintenance run, a cycle already in flight and a running
        startup each hold the loop. Once the hold lifts, the same request is
        processed, so it was the hold that kept it waiting.
        """
        mock_self = _idle_room()
        setattr(mock_self, hold, True)
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with _HeldPolls() as polls:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)

            assert queue.qsize() == 1
            mock_self.calculate_heating_power.assert_not_called()

            setattr(mock_self, hold, False)
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        mock_self.calculate_heating_power.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "hold", ["in_maintenance", "ignore_states", "startup_running"]
    )
    async def test_a_held_loop_ends_the_run_of_cycles_at_the_offset_limit(self, hold):
        """A hold runs no control cycle, so no run at the offset limit spans it.

        The run counts unbroken cycles, and its window is measured from its
        first one; a run carried over an hour-long hold would be reported by
        the first cycle after it.
        """
        mock_self = _idle_room()
        trv = trv_record(entity_id="climate.trv")
        trv.calibration_offset_at_limit = OffsetAtLimit(5.0, 0.0)
        mock_self.real_trvs = {"climate.trv": trv}
        setattr(mock_self, hold, True)
        mock_self.control_queue_task = asyncio.Queue()

        with _HeldPolls() as polls:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)
            await _stop(queue_task)

        assert trv.calibration_offset_at_limit is None

    @pytest.mark.asyncio
    async def test_processes_task_from_queue(self):
        """A queued request runs one control pass."""
        mock_self = _idle_room()
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        queue_task = asyncio.create_task(control_queue(mock_self))
        await asyncio.wait_for(queue.join(), timeout=1)
        await _stop(queue_task)

        mock_self.calculate_heating_power.assert_called_once()
        mock_self.calculate_heat_loss.assert_called_once()

    @pytest.mark.asyncio
    async def test_handles_calculate_heating_power_exception(self):
        """A failing heating-power estimate does not end the pass."""
        mock_self = _idle_room()
        mock_self.calculate_heating_power = AsyncMock(
            side_effect=ValueError("Test error")
        )
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        queue_task = asyncio.create_task(control_queue(mock_self))
        await asyncio.wait_for(queue.join(), timeout=1)
        await _stop(queue_task)

        mock_self.calculate_heating_power.assert_called_once()
        mock_self.calculate_heat_loss.assert_called_once()

    @pytest.mark.asyncio
    async def test_calls_control_cooler_when_exists(self):
        """A configured cooler is controlled on the cycle's snapshot."""
        mock_self = _idle_room()
        mock_self.cooler_entity_id = "climate.cooler"
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with patch(
            "custom_components.better_thermostat.utils.controlling.control_cooler",
            new=AsyncMock(),
        ) as mock_control_cooler:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        mock_control_cooler.assert_called_once()
        assert mock_control_cooler.call_args.args[0] is mock_self
        assert isinstance(mock_control_cooler.call_args.args[1], WorldSnapshot)

    @pytest.mark.asyncio
    async def test_handles_control_cooler_exception(self):
        """A failing cooler pass does not end the pass."""
        mock_self = _idle_room()
        mock_self.cooler_entity_id = "climate.cooler"
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with patch(
            "custom_components.better_thermostat.utils.controlling.control_cooler",
            new=AsyncMock(side_effect=ValueError("Test error")),
        ) as mock_control_cooler:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        mock_control_cooler.assert_called_once()
        assert mock_self.ignore_states is False

    @pytest.mark.asyncio
    async def test_runs_control_trv_in_parallel(self):
        """Every TRV is controlled once per pass."""
        mock_self = _idle_room()
        mock_self.real_trvs = {
            entity_id: _tracked_trv(entity_id)
            for entity_id in ("climate.trv1", "climate.trv2", "climate.trv3")
        }
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with patch(
            "custom_components.better_thermostat.utils.controlling.control_trv",
            new=AsyncMock(return_value=True),
        ) as mock_control_trv:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        called_trvs = [call.args[1] for call in mock_control_trv.call_args_list]
        assert sorted(called_trvs) == ["climate.trv1", "climate.trv2", "climate.trv3"]

    @pytest.mark.asyncio
    async def test_every_trv_of_a_pass_is_driven_by_the_same_cycle(self):
        """The pass computes one cycle and hands that object to every TRV.

        A TRV group's controller steps once per cycle object, so a TRV handed
        a cycle of its own would step the controller again within the pass.
        """
        mock_self = _idle_room()
        mock_self.real_trvs = {
            entity_id: _tracked_trv(entity_id)
            for entity_id in ("climate.trv1", "climate.trv2")
        }
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with (
            patch(
                "custom_components.better_thermostat.utils.controlling.compute_control_cycle",
                side_effect=lambda _bt: (Mock(), Mock(devices_released=False)),
            ) as mock_cycle,
            patch(
                "custom_components.better_thermostat.utils.controlling.control_trv",
                new=AsyncMock(return_value=True),
            ) as mock_control_trv,
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        assert mock_cycle.call_count == 1
        cycles = [call.kwargs["cycle"] for call in mock_control_trv.call_args_list]
        assert len(cycles) == 2
        assert cycles[0] is cycles[1] is not None

    @pytest.mark.asyncio
    async def test_handles_control_trv_exceptions(self):
        """A TRV that raises does not keep the others from being controlled."""
        mock_self = _idle_room()
        mock_self.real_trvs = {
            entity_id: _tracked_trv(entity_id)
            for entity_id in ("climate.trv1", "climate.trv2")
        }
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        attempted = []

        async def _side_effect(self_arg, entity_id, cycle=None):
            """The first TRV raises once; every other call succeeds."""
            attempted.append(entity_id)
            if len(attempted) == 1:
                raise ValueError("Test error")
            return True

        with patch(
            "custom_components.better_thermostat.utils.controlling.control_trv",
            new=AsyncMock(side_effect=_side_effect),
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(
                lambda: {"climate.trv1", "climate.trv2"} <= set(attempted)
            )
            await _stop(queue_task)

    @pytest.mark.asyncio
    async def test_retries_when_result_false(self):
        """A TRV that reports failure gets the cycle requested again."""
        mock_self = _idle_room()
        mock_self.real_trvs = {"climate.trv1": _tracked_trv("climate.trv1")}
        queue = asyncio.Queue(maxsize=10)
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with (
            patch(
                "custom_components.better_thermostat.utils.controlling.control_trv",
                new=AsyncMock(return_value=False),
            ) as mock_control_trv,
            # The failed-cycle backoff is collapsed so the retry follows at once.
            patch(
                "custom_components.better_thermostat.utils.controlling.FAILED_CYCLE_BACKOFF_S",
                0,
            ),
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: mock_control_trv.await_count > 1)
            await _stop(queue_task)

    @pytest.mark.asyncio
    async def test_handles_queue_full_when_retrying(self):
        """A retry coalesces with a pending request in a single-slot queue."""
        mock_self = _idle_room()
        mock_self.real_trvs = {"climate.trv1": _tracked_trv("climate.trv1")}
        queue = asyncio.Queue(maxsize=1)
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with (
            patch(
                "custom_components.better_thermostat.utils.controlling.control_trv",
                new=AsyncMock(return_value=False),
            ) as mock_control_trv,
            # The failed-cycle backoff is collapsed so the retry follows at once.
            patch(
                "custom_components.better_thermostat.utils.controlling.FAILED_CYCLE_BACKOFF_S",
                0,
            ),
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: mock_control_trv.await_count > 2)
            await _stop(queue_task)

        assert queue.qsize() <= 1

    @pytest.mark.asyncio
    async def test_sets_ignore_states_during_processing(self):
        """Inbound device reports are held off while a pass runs."""
        mock_self = _idle_room()
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue

        ignore_states_values = []

        async def capture_ignore_states():
            ignore_states_values.append(mock_self.ignore_states)

        mock_self.calculate_heating_power.side_effect = capture_ignore_states
        await queue.put(mock_self)

        queue_task = asyncio.create_task(control_queue(mock_self))
        await asyncio.wait_for(queue.join(), timeout=1)
        await _stop(queue_task)

        assert ignore_states_values == [True]
        assert mock_self.ignore_states is False

    @pytest.mark.asyncio
    async def test_finally_block_resets_ignore_states(self):
        """Stopping the loop releases a hold on inbound reports."""
        mock_self = _idle_room(ignore_states=True)
        mock_self.control_queue_task = asyncio.Queue()

        with _HeldPolls() as polls:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)
            await _stop(queue_task)

        assert mock_self.ignore_states is False

    @pytest.mark.asyncio
    async def test_does_not_reset_ignore_states_if_in_maintenance(self):
        """Stopping the loop during maintenance leaves the hold to maintenance.

        The maintenance run set ``ignore_states`` itself and releases it when
        it ends.
        """
        mock_self = _idle_room(ignore_states=True, in_maintenance=True)
        mock_self.control_queue_task = asyncio.Queue()

        with _HeldPolls() as polls:
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)
            await _stop(queue_task)

        assert mock_self.ignore_states is True

    @pytest.mark.asyncio
    async def test_an_item_whose_cycle_ran_is_marked_done(self):
        """An item whose cycle ran leaves the queue joinable.

        The queue counts an item as unfinished until the worker acknowledges
        it, and ``join`` is what reads that count. Every item taken has to be
        acknowledged once its cycle is over, or the count never clears.
        """
        mock_self = _thermostat()
        mock_self.device_name = "test_thermostat"
        mock_self.in_maintenance = False
        mock_self.ignore_states = False
        mock_self.startup_running = False
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.cooler_entity_id = None
        mock_self.real_trvs = dict[str, Trv]()

        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        queue_task = asyncio.create_task(control_queue(mock_self))
        try:
            await asyncio.wait_for(queue.join(), timeout=1)
        finally:
            queue_task.cancel()
            try:
                await queue_task
            except asyncio.CancelledError:
                pass

        mock_self.calculate_heating_power.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_item_cancelled_mid_flight_is_still_marked_done(self):
        """Cancellation lands between taking an item and finishing with it.

        The worker is cancelled when the entity goes away, and it is
        suspended inside the work far more often than between two items. The
        item it had taken stays counted as unfinished until it is
        acknowledged, so a shutdown that waits on that count never returns.
        """
        started = asyncio.Event()

        async def never_finishes():
            started.set()
            await asyncio.Event().wait()

        mock_self = _thermostat()
        mock_self.device_name = "test_thermostat"
        mock_self.in_maintenance = False
        mock_self.ignore_states = False
        mock_self.startup_running = False
        mock_self.calculate_heating_power = never_finishes
        mock_self.cooler_entity_id = None
        mock_self.real_trvs = dict[str, Trv]()

        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(["climate.trv"])

        queue_task = asyncio.create_task(control_queue(mock_self))
        await asyncio.wait_for(started.wait(), timeout=1)
        queue_task.cancel()
        try:
            await queue_task
        except asyncio.CancelledError:
            pass

        await asyncio.wait_for(queue.join(), timeout=1)


async def _wait_until(predicate, timeout=5.0):
    """Yield to the event loop until a predicate holds.

    Parameters
    ----------
    predicate : Callable[[], bool]
        the condition the caller is waiting for. It is re-read on every loop
        iteration, so the wait ends on the first pass through the loop that
        satisfies it rather than after a fixed budget.
    timeout : float
        the wall-clock ceiling the wait may not exceed, in seconds. Reaching
        it means the condition never came true, which is a failure rather than
        a slow machine.

    Returns
    -------
    None
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError(f"condition not met within {timeout}s")
        await asyncio.sleep(0)


class TestControlQueueOnADualRoleEntity:
    """Dispatch of a device named as both a controlled thermostat and the cooler.

    Such a device takes one mode and one setpoint, so exactly one channel
    drives it per cycle. The cooling decision control_cooler latched is what
    says which.
    """

    SHARED_ID = "climate.reversible_ac"
    _CTRL = "custom_components.better_thermostat.utils.controlling"

    @classmethod
    def _make_self(cls, *, hvac_mode_decided, real_trvs=None):
        mock_self = _thermostat()
        mock_self.device_name = "test_thermostat"
        mock_self.in_maintenance = False
        mock_self.ignore_states = False
        mock_self.startup_running = False
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.calculate_heat_loss = AsyncMock()
        mock_self.cooler_entity_id = cls.SHARED_ID
        mock_self.real_trvs = (
            {cls.SHARED_ID: _tracked_trv(cls.SHARED_ID)}
            if real_trvs is None
            else real_trvs
        )
        mock_self._cooler_last_sent = {"hvac_mode_decided": hvac_mode_decided}
        mock_self.control_queue_task = asyncio.Queue()
        return mock_self

    @classmethod
    async def _run_one_cycle(cls, mock_self, until=None):
        """Run one queued control cycle and stop the loop again.

        Parameters
        ----------
        mock_self : Mock
            the stand-in entity the cycle is queued on and run against
        until : Callable[[], bool] or None
            what marks the cycle under test as finished. A cycle whose TRV
            controls all succeed marks the queued item done and puts nothing
            back, so ``Queue.join`` returns exactly when it completes and None
            selects that wait. A cycle that fails schedules a retry that puts
            the item back, so those cases pass a predicate over what the
            assertions read instead.

        Returns
        -------
        None
        """
        await mock_self.control_queue_task.put(mock_self)
        with patch(
            f"{cls._CTRL}.compute_control_cycle",
            return_value=(Mock(), DesiredState(call_for_heat=True)),
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            try:
                if until is None:
                    await asyncio.wait_for(
                        mock_self.control_queue_task.join(), timeout=5
                    )
                else:
                    await _wait_until(until)
            finally:
                queue_task.cancel()
                try:
                    await queue_task
                except asyncio.CancelledError:
                    pass

    @pytest.mark.parametrize(
        ("awaiting", "cooler_passes"),
        [
            pytest.param(True, 0, id="awaiting"),
            pytest.param(False, 1, id="initialised"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_cooler_awaiting_initialization_is_not_controlled(
        self, awaiting, cooler_passes
    ):
        """A cooler that is also a TRV still being set up gets no cooling pass.

        The cooling channel writes a mode and a setpoint to the same device the
        heating channel leaves alone until its initialisation is done.
        """
        mock_self = self._make_self(hvac_mode_decided="heat")
        mock_self.real_trvs[self.SHARED_ID].awaiting_initialization = awaiting

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()) as control_cooler,
            patch(f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)),
        ):
            await self._run_one_cycle(mock_self)

        assert control_cooler.await_count == cooler_passes

    @pytest.mark.asyncio
    async def test_the_heating_channel_stands_down_while_cooling_owns_the_device(self):
        """A cycle the cooling channel drives dispatches no heating control."""
        mock_self = self._make_self(hvac_mode_decided="cool")

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()),
            patch(
                f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)
            ) as mock_control_trv,
        ):
            await self._run_one_cycle(mock_self)

        mock_control_trv.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_heating_channel_drives_the_device_on_every_other_cycle(self):
        """A cooling decision of OFF leaves the device to the heating channel."""
        mock_self = self._make_self(hvac_mode_decided="off")

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()),
            patch(
                f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)
            ) as mock_control_trv,
        ):
            await self._run_one_cycle(mock_self)

        assert mock_control_trv.call_count == 1
        assert mock_control_trv.call_args_list[0][0][1] == self.SHARED_ID

    @pytest.mark.asyncio
    async def test_a_cooling_pass_that_raised_leaves_the_device_to_the_heating_channel(
        self,
    ):
        """A latch no cycle wrote is not read as a handover.

        The cooling pass raised before it decided, so the decision standing
        there belongs to an earlier cycle and says nothing about this one.
        """
        mock_self = self._make_self(hvac_mode_decided="cool")

        with (
            patch(
                f"{self._CTRL}.control_cooler",
                new=AsyncMock(side_effect=ValueError("cooler unreachable")),
            ),
            patch(
                f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)
            ) as mock_control_trv,
        ):
            await self._run_one_cycle(mock_self)

        assert mock_control_trv.call_count == 1
        assert mock_control_trv.call_args_list[0][0][1] == self.SHARED_ID

    @pytest.mark.asyncio
    async def test_a_failing_trv_is_named_correctly_when_a_device_was_skipped(
        self, caplog
    ):
        """The error names the device that failed, not the one left out.

        The results of the dispatched controls line up with the devices that
        were dispatched, which is a shorter list than the configured ones as
        soon as one of them goes to the cooling channel.
        """
        radiator = "climate.radiator"
        mock_self = self._make_self(
            hvac_mode_decided="cool",
            real_trvs={
                self.SHARED_ID: _tracked_trv(self.SHARED_ID),
                radiator: _tracked_trv(radiator),
            },
        )

        def _errors():
            return [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()),
            patch(
                f"{self._CTRL}.control_trv",
                new=AsyncMock(side_effect=ValueError("valve unreachable")),
            ),
            caplog.at_level("ERROR"),
        ):
            # The cycle fails its only dispatched control and schedules its own
            # retry, so the wait ends on the first failure report and the first
            # pass is what the assertions below are about.
            await self._run_one_cycle(mock_self, until=lambda: bool(_errors()))

        errors = _errors()
        assert any(radiator in message for message in errors)
        assert not any(self.SHARED_ID in message for message in errors)

    @pytest.mark.asyncio
    async def test_a_distinct_cooler_leaves_every_trv_dispatched(self):
        """An installation without the overlap dispatches every thermostat."""
        mock_self = self._make_self(
            hvac_mode_decided="cool",
            real_trvs={"climate.radiator": _tracked_trv("climate.radiator")},
        )
        mock_self.cooler_entity_id = "climate.split_unit"

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()),
            patch(
                f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)
            ) as mock_control_trv,
        ):
            await self._run_one_cycle(mock_self)

        assert mock_control_trv.call_count == 1
        assert mock_control_trv.call_args_list[0][0][1] == "climate.radiator"

    @pytest.mark.asyncio
    async def test_the_heating_band_still_advances_on_a_cycle_that_dispatches_nothing(
        self,
    ):
        """The hysteresis band is advanced by the cycle, not by a device.

        With the shared device as the room's only one, a cooling cycle
        dispatches no heating control at all, and the band would otherwise rest
        on the state the last heating cycle left it in.
        """
        mock_self = self._make_self(hvac_mode_decided="cool")

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()),
            patch(f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)),
        ):
            await self._run_one_cycle(mock_self)

        mock_self._commit_hvac_action.assert_called_once_with(
            mock_self._compute_hvac_action_pure.return_value
        )

    @pytest.mark.asyncio
    async def test_a_cycle_that_dispatches_nothing_still_counts_as_a_control_cycle(
        self,
    ):
        """The control watchdog reads a cooling run as a running loop.

        Leaving the room's only device to the cooling channel is a decision the
        cycle reached, and a cooling run outlasts the watchdog window easily.
        """
        mock_self = self._make_self(hvac_mode_decided="cool")
        mock_self.clock.advance(1234.0)

        with (
            patch(f"{self._CTRL}.control_cooler", new=AsyncMock()),
            patch(f"{self._CTRL}.control_trv", new=AsyncMock(return_value=True)),
        ):
            await self._run_one_cycle(mock_self)

        assert mock_self.kernel_state.last_control_monotonic == 1234.0


class TestControlQueueWithReleasedDevices:
    """A cycle while the devices are released commands none of them."""

    TRV_ID = "climate.radiator"
    COOLER_ID = "climate.air_conditioner"
    _CTRL = "custom_components.better_thermostat.utils.controlling"

    @classmethod
    def _make_self(cls, *, released: bool) -> ThermostatStandIn:
        mock_self = _thermostat()
        mock_self.device_name = "test_thermostat"
        mock_self.in_maintenance = False
        mock_self.ignore_states = False
        mock_self.startup_running = False
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.cooler_entity_id = cls.COOLER_ID
        mock_self.real_trvs = {cls.TRV_ID: _tracked_trv(cls.TRV_ID)}
        mock_self.devices_released = released
        mock_self.control_queue_task = asyncio.Queue()
        return mock_self

    @classmethod
    async def _run_one_cycle(cls, mock_self, cycle):
        """Run one queued cycle on ``cycle`` and return what it dispatched.

        The cooler and TRV controls, the mode cache refresh and the heating
        action advance come back as the mocks that stood in for them.
        """
        await mock_self.control_queue_task.put(mock_self)
        with (
            patch(f"{cls._CTRL}.compute_control_cycle", return_value=cycle),
            patch(f"{cls._CTRL}.control_cooler", new=AsyncMock()) as control_cooler,
            patch(
                f"{cls._CTRL}.control_trv", new=AsyncMock(return_value=True)
            ) as control_trv,
            patch(f"{cls._CTRL}.refresh_cached_trv_modes") as refresh_modes,
            patch(f"{cls._CTRL}.advance_hvac_action") as advance_action,
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            try:
                await asyncio.wait_for(mock_self.control_queue_task.join(), timeout=5)
            finally:
                queue_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await queue_task
        return control_cooler, control_trv, refresh_modes, advance_action

    @pytest.mark.asyncio
    async def test_a_released_cycle_commands_neither_the_cooler_nor_a_trv(self):
        """The kernel's release reaches no device, and the cycle still counts.

        The mode caches are left as the devices report them: the cycle
        commanded nothing they could be waiting for. The room's own heating
        action advances as in any cycle, so it does not stand still on what
        it showed when the devices were released.
        """
        mock_self = self._make_self(released=True)
        mock_self.clock.advance(10.0)

        cooler, trv, refresh_modes, advance_action = await self._run_one_cycle(
            mock_self, (Mock(), DesiredState(call_for_heat=True, devices_released=True))
        )

        cooler.assert_not_awaited()
        trv.assert_not_awaited()
        refresh_modes.assert_not_called()
        advance_action.assert_called_once_with(mock_self)
        assert mock_self.kernel_state.last_control_monotonic == 10.0
        assert mock_self.ignore_states is False

    @pytest.mark.asyncio
    async def test_without_a_decision_the_release_still_holds(self):
        """A cycle whose decision failed falls back on the room's own flag."""
        mock_self = self._make_self(released=True)

        cooler, trv, _, _ = await self._run_one_cycle(mock_self, None)

        cooler.assert_not_awaited()
        trv.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_held_cycle_commands_the_cooler_and_the_trvs(self):
        """The counterpart: held devices are commanded."""
        mock_self = self._make_self(released=False)

        cooler, trv, refresh_modes, _ = await self._run_one_cycle(
            mock_self, (Mock(), DesiredState(call_for_heat=True))
        )

        cooler.assert_awaited_once()
        trv.assert_awaited_once()
        refresh_modes.assert_called_once()


class TestControlQueueWithATrvReleasedOnItsOwn:
    """A cycle commands the TRVs still controlled and passes a released one over."""

    RELEASED = "climate.by_hand"
    CONTROLLED = "climate.radiator"
    COOLER_ID = "climate.air_conditioner"
    _CTRL = "custom_components.better_thermostat.utils.controlling"

    @classmethod
    def _make_self(cls, released: set[str]) -> ThermostatStandIn:
        mock_self = TestControlQueueWithReleasedDevices._make_self(released=False)
        mock_self.real_trvs = {
            entity_id: _tracked_trv(entity_id)
            for entity_id in (cls.RELEASED, cls.CONTROLLED)
        }
        mock_self.released_trvs = released
        return mock_self

    @pytest.mark.asyncio
    async def test_only_the_controlled_trv_is_commanded(self):
        """The released TRV gets no control pass; the other TRV and the cooler do.

        A released TRV counts towards neither the cycle's failures nor its
        mode caches: the cache refresh passes it over.
        """
        mock_self = self._make_self({self.RELEASED})

        (
            cooler,
            trv,
            refresh_modes,
            _,
        ) = await TestControlQueueWithReleasedDevices._run_one_cycle(
            mock_self, (Mock(), DesiredState(call_for_heat=True))
        )

        cooler.assert_awaited_once()
        assert [call.args[1] for call in trv.await_args_list] == [self.CONTROLLED]
        refresh_modes.assert_called_once_with(mock_self)

    @pytest.mark.asyncio
    async def test_a_cycle_ends_the_run_at_the_offset_limit_of_a_released_trv(self):
        """A TRV the cycle passes over has no unbroken run of cycles to continue.

        The run of the controlled TRV is control_trv's to follow, which this
        cycle stands in for.
        """
        mock_self = self._make_self({self.RELEASED})
        for entity_id in (self.RELEASED, self.CONTROLLED):
            mock_self.real_trvs[entity_id].calibration_offset_at_limit = OffsetAtLimit(
                5.0, 0.0
            )

        await TestControlQueueWithReleasedDevices._run_one_cycle(
            mock_self, (Mock(), DesiredState(call_for_heat=True))
        )

        assert mock_self.real_trvs[self.RELEASED].calibration_offset_at_limit is None
        assert mock_self.real_trvs[
            self.CONTROLLED
        ].calibration_offset_at_limit == OffsetAtLimit(5.0, 0.0)

    @pytest.mark.asyncio
    async def test_every_trv_released_keeps_the_cooler_and_counts_as_a_cycle(self):
        """No TRV is commanded, the cooler still is, and the cycle counts.

        The room's heating action advances once, as in a cycle that
        dispatches no TRV, and the watchdog reads a running loop.
        """
        mock_self = self._make_self({self.RELEASED, self.CONTROLLED})
        mock_self.clock.advance(10.0)

        (
            cooler,
            trv,
            _,
            advance_action,
        ) = await TestControlQueueWithReleasedDevices._run_one_cycle(
            mock_self,
            (
                Mock(),
                DesiredState(
                    call_for_heat=True, heating_blocked_by=HeatingBlock.DEVICES_RELEASED
                ),
            ),
        )

        cooler.assert_awaited_once()
        trv.assert_not_awaited()
        advance_action.assert_called_once_with(mock_self)
        assert mock_self.kernel_state.last_control_monotonic == 10.0

    @pytest.mark.asyncio
    async def test_a_cooler_that_is_a_released_trv_is_not_commanded(self):
        """A device wired as TRV and as cooler is released in both roles."""
        mock_self = self._make_self({self.RELEASED})
        mock_self.cooler_entity_id = self.RELEASED

        cooler, trv, _, _ = await TestControlQueueWithReleasedDevices._run_one_cycle(
            mock_self, (Mock(), DesiredState(call_for_heat=True))
        )

        cooler.assert_not_awaited()
        assert [call.args[1] for call in trv.await_args_list] == [self.CONTROLLED]

    @pytest.mark.parametrize(
        ("released", "held"),
        [({"climate.by_hand"}, True), (set(), False)],
        ids=["released", "none"],
    )
    @pytest.mark.asyncio
    async def test_the_learners_stay_held_while_a_trv_is_released(self, released, held):
        """A cycle ends the hold only once no TRV is released."""
        mock_self = self._make_self(released)
        mock_self.learning_held = True

        await TestControlQueueWithReleasedDevices._run_one_cycle(
            mock_self, (Mock(), DesiredState(call_for_heat=True))
        )

        assert mock_self.learning_held is held


class TestHeldLoopWaitsWithoutPolling:
    """A held loop waits for the hold to lift, not for a polling interval."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "hold", ["in_maintenance", "ignore_states", "startup_running"]
    )
    async def test_a_held_loop_sleeps_no_interval(self, hold):
        """The loop parks on the hold and runs the request once it lifts.

        No ``asyncio.sleep`` runs while the loop is held, so the request is
        taken as soon as the hold lifts and not on the next poll.
        """
        mock_self = _idle_room()
        setattr(mock_self, hold, True)
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)
        intervals: list[float] = []
        inner = asyncio.sleep

        async def recording(delay, result=None):
            if delay > 0:
                intervals.append(delay)
            return await inner(delay, result)

        with _HeldPolls() as polls, patch("asyncio.sleep", new=recording):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)
            setattr(mock_self, hold, False)
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        assert intervals == []
        mock_self.calculate_heating_power.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_run_reaching_its_maximum_runtime_releases_the_held_loop(self):
        """The clock passing the maximum runtime lifts the hold the run held.

        Nothing reports the end of a dead run and nothing signals the hold;
        the loop's own deadline wakes it, and the request queued meanwhile
        runs.
        """
        mock_self = _room_in_maintenance(ignore_states=False)
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with (
            patch.object(controlling, "MAX_RUN_S", _MAINTENANCE_RUNTIME_SECONDS),
            _HeldPolls() as polls,
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)
            mock_self.calculate_heating_power.assert_not_called()

            mock_self.clock.advance(_MAINTENANCE_RUNTIME_SECONDS)
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        mock_self.calculate_heating_power.assert_called_once()

    @pytest.mark.asyncio
    async def test_an_expired_run_does_not_wake_a_loop_another_hold_keeps(self):
        """A loop still held by a cycle flag parks once instead of spinning.

        Valve maintenance raises ``ignore_states`` as well. A run past its
        maximum runtime no longer holds the loop, but the flag does; the loop
        waits for the flag to change, and takes the request once it drops.
        """
        mock_self = _room_in_maintenance(ignore_states=True)
        mock_self.clock.advance(1.0)
        queue = asyncio.Queue()
        mock_self.control_queue_task = queue
        await queue.put(mock_self)

        with (
            patch.object(controlling, "MAX_RUN_S", _MAINTENANCE_RUNTIME_SECONDS),
            _HeldPolls() as polls,
        ):
            queue_task = asyncio.create_task(control_queue(mock_self))
            await _wait_until(lambda: polls.count >= 1)
            await asyncio.sleep(_MAINTENANCE_RUNTIME_SECONDS)
            for _ in range(20):
                await asyncio.sleep(0)
            assert polls.count == 1

            mock_self.ignore_states = False
            await asyncio.wait_for(queue.join(), timeout=1)
            await _stop(queue_task)

        mock_self.calculate_heating_power.assert_called_once()
