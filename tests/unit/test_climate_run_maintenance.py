"""Coverage for BetterThermostat._run_valve_maintenance.

Focus is the state-flag contract around the valve exercise: in_maintenance and
ignore_states MUST always be released (even on error), otherwise the control
loop can stall.  Also covers the re-entry guard, reschedule, and control kick.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import EVENT_STATE_CHANGED, UnitOfTemperature
from homeassistant.core import Event, EventStateChangedData, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import KernelState
from custom_components.better_thermostat.core.fsm.maintenance import (
    MaintenanceDue,
    MaintenanceIdle,
    start_run,
)
from custom_components.better_thermostat.events.trv import trigger_trv_change
from custom_components.better_thermostat.trv import UnreadReport
from tests.factories import ThermostatStandIn, trv_record

_CLIMATE = "custom_components.better_thermostat.climate"
_DELEGATE = "custom_components.better_thermostat.adapters.delegate"
_NEXT = datetime(2026, 1, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def bt():
    """Minimal BetterThermostat mock for the valve-maintenance run."""
    mock = ThermostatStandIn()
    mock.device_name = "Test BT"
    mock.ignore_states = False
    mock.real_trvs = {"climate.trv": trv_record(entity_id="climate.trv")}
    mock.clock = FakeClock(monotonic_value=1000.0)
    mock.kernel_state = KernelState()
    mock.bt_hvac_mode = HVACMode.HEAT
    mock._control_needed_after_maintenance = False
    mock.control_queue_task = MagicMock()
    return mock


def _snapshots():
    """build_trv_snapshots stand-in: one serviced TRV."""
    return MagicMock(return_value=[SimpleNamespace(entity_id="climate.trv")])


@pytest.mark.asyncio
async def test_reentry_guard(bt):
    """A run while the region is RUNNING returns without doing work."""
    bt.kernel_state = replace(
        bt.kernel_state,
        maintenance=start_run(MaintenanceDue(next_due=_NEXT), now_monotonic=900.0),
    )
    with patch(f"{_CLIMATE}.build_trv_snapshots") as snap:
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    snap.assert_not_called()


@pytest.mark.asyncio
async def test_happy_path_resets_flags_and_reschedules(bt):
    """A successful run releases the flags, reschedules, and kicks control."""
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    assert BetterThermostat.in_maintenance.__get__(bt) is False
    assert bt.ignore_states is False
    assert bt.kernel_state.maintenance.next_due == _NEXT
    bt.control_queue_task.put_nowait.assert_called_once_with(bt)


@pytest.mark.asyncio
async def test_a_run_started_by_hand_serves_a_deferred_anomaly_run(bt):
    """The exercise an anomaly waits for is done by whichever run comes first.

    A run the user starts while the anomaly's own one waits for the window
    has exercised the valve, so the cooldown starts with it.
    """
    bt.kernel_state = replace(
        bt.kernel_state,
        maintenance=MaintenanceIdle(next_due=_NEXT, anomaly_run_pending=True),
    )
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    assert bt.kernel_state.maintenance == MaintenanceIdle(
        next_due=_NEXT, last_anomaly_run_monotonic=1000.0
    )


@pytest.mark.asyncio
async def test_a_setpoint_moved_by_maintenance_is_not_left_as_a_turn(bt):
    """The setpoints maintenance moves are its own, not a turn for a cycle to read."""
    trv = bt.real_trvs["climate.trv"]
    trv.unread_report = UnreadReport(
        state_before=State("climate.trv", HVACMode.HEAT, {"temperature": 21.0}),
        hvac_mode_before=HVACMode.HEAT,
    )
    trv.temperature_moved_while_held = True
    trv.switched_on_during_cycle = True
    trv.held_turn = (
        State("climate.trv", HVACMode.HEAT, {"temperature": 5.0}),
        State("climate.trv", HVACMode.HEAT, {"temperature": 30.0}),
    )
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    assert trv.held_turn is None
    assert trv.unread_report is None
    assert trv.temperature_moved_while_held is False
    assert trv.switched_on_during_cycle is False


@pytest.mark.asyncio
async def test_maintenance_restored_setpoint_arms_confirmation_watchdog(bt):
    """Restoring a setpoint after maintenance watches it before accepting TRV presses."""
    bt._temperature_lock = asyncio.Lock()
    trv = bt.real_trvs["climate.trv"]
    trv.commanded_setpoint = 21.0
    scheduled: list[str] = []

    def _capture_task(coro, *, name):
        scheduled.append(name)
        coro.close()
        return MagicMock()

    bt.task_manager = MagicMock(create_task=MagicMock(side_effect=_capture_task))

    async def _setpoint_exercise(
        infos, *, set_temperature_fn, set_hvac_mode_fn, **kwargs
    ):
        await set_temperature_fn("climate.trv", 30.0)
        await set_temperature_fn("climate.trv", 5.0)
        await set_temperature_fn("climate.trv", 21.0)
        await set_hvac_mode_fn("climate.trv", HVACMode.OFF)

    async def _fake_set_temperature(_bt, entity_id, temperature):
        bt.real_trvs[entity_id].commanded_setpoint = temperature

    trv.last_hvac_mode = HVACMode.OFF
    trv.system_mode_received = True

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", _setpoint_exercise),
        patch(f"{_CLIMATE}.adapter_set_temperature", _fake_set_temperature),
        patch(f"{_CLIMATE}.write_hvac_mode", autospec=True, return_value=True),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    assert trv.commanded_setpoint == 21.0
    assert trv.echo_setpoint_values() == [21.0]
    assert trv.target_temperature_received is False
    assert trv.system_mode_received is False
    assert "bt_check_target_temp_climate.trv" in scheduled
    assert "bt_check_system_mode_climate.trv" in scheduled


@pytest.mark.asyncio
async def test_failed_maintenance_restores_previous_commanded_setpoint(bt):
    """An interrupted maintenance run restores the pre-maintenance commanded setpoint."""
    bt._temperature_lock = asyncio.Lock()
    trv = bt.real_trvs["climate.trv"]
    trv.commanded_setpoint = 21.0
    trv.target_temperature_received = True
    bt.task_manager = MagicMock()

    async def _failing_exercise(infos, *, set_temperature_fn, **kwargs):
        await set_temperature_fn("climate.trv", 30.0)
        raise RuntimeError("boom")

    async def _fake_set_temperature(_bt, entity_id, temperature):
        bt.real_trvs[entity_id].commanded_setpoint = temperature

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", _failing_exercise),
        patch(f"{_CLIMATE}.adapter_set_temperature", _fake_set_temperature),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        pytest.raises(RuntimeError, match="boom"),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    assert trv.commanded_setpoint == 21.0
    assert trv.echo_setpoint_values() == [30.0]
    assert trv.target_temperature_received is True
    bt.task_manager.create_task.assert_not_called()


def _configure_trv_event_host(bt, trv, live_state: State) -> None:
    """Populate the ThermostatStandIn fields read during maintenance and TRV events."""
    bt._temperature_lock = asyncio.Lock()
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.return_value = live_state
    bt.entity_id = "climate.test_bt"
    bt.hvac_mode = HVACMode.HEAT
    bt.map_on_hvac_mode = HVACMode.HEAT
    bt.heat_target_temperature = 21.0
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 35.0
    bt.cool_min_temperature = None
    bt.cool_max_temperature = None
    bt.cool_target_temperature = 25.0
    bt.bt_target_temperature_step = 0.5
    bt.window_open = False
    bt.door_open = False
    bt.contact_open = False
    bt.startup_running = False
    bt.bt_update_lock = False
    bt.cooler_entity_id = None
    bt.context = MagicMock()
    bt.async_write_ha_state = MagicMock()
    bt.task_manager = MagicMock()
    bt._clamp_inbound_heat_target = lambda value: (
        BetterThermostat._clamp_inbound_heat_target(bt, value)
    )
    bt._enforce_cool_above_heat = lambda **kwargs: (
        BetterThermostat._enforce_cool_above_heat(bt, **kwargs)
    )
    trv.commanded_setpoint = 21.0
    trv.target_temperature_received = True
    trv.system_mode_received = True
    trv.hvac_mode = HVACMode.HEAT
    trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["no_restore", "restore_cancelled_mid_flight", "restore_unconfirmed"]
)
async def test_cancelled_maintenance_unconfirmed_restore_keeps_echo_for_trigger_trv_change(
    bt, scenario
):
    """An unconfirmed restore after cancelled maintenance keeps the maintenance setpoint as an echo."""
    trv = bt.real_trvs["climate.trv"]
    live_state = State("climate.trv", HVACMode.HEAT, {"temperature": 30.0})
    _configure_trv_event_host(bt, trv, live_state)
    snapshots = MagicMock(
        return_value=[SimpleNamespace(entity_id="climate.trv", setpoint=21.0)]
    )

    async def _exercise(infos, *, set_temperature_fn, **kwargs):
        await set_temperature_fn("climate.trv", 30.0)
        if scenario == "no_restore":
            raise asyncio.CancelledError
        await set_temperature_fn("climate.trv", 21.0)
        raise asyncio.CancelledError

    async def _fake_set_temperature(_bt, entity_id, temperature):
        bt.real_trvs[entity_id].commanded_setpoint = temperature
        if scenario == "restore_cancelled_mid_flight" and temperature == 21.0:
            raise asyncio.CancelledError

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", snapshots),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise),
        patch(f"{_CLIMATE}.adapter_set_temperature", _fake_set_temperature),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        pytest.raises(asyncio.CancelledError),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    assert trv.commanded_setpoint == 21.0
    assert trv.echo_setpoint_values() == [30.0]
    bt.task_manager.create_task.assert_not_called()

    delayed_report = Event(
        EVENT_STATE_CHANGED,
        EventStateChangedData(
            entity_id="climate.trv",
            old_state=State("climate.trv", HVACMode.HEAT, {"temperature": 21.0}),
            new_state=live_state,
        ),
    )
    await trigger_trv_change(bt, delayed_report)
    assert bt.heat_target_temperature == 21.0

    later_id = trv.remember_setpoint_written(21.0)
    trv.remember_setpoint_confirmed(21.0, later_id)
    assert trv.echo_setpoint_values() == []


@pytest.mark.asyncio
async def test_cancelled_maintenance_confirmed_restore_leaves_echoes_unchanged(bt):
    """A confirmed restore before cancellation adds no maintenance setpoint echo."""
    bt._temperature_lock = asyncio.Lock()
    trv = bt.real_trvs["climate.trv"]
    trv.commanded_setpoint = 21.0
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.return_value = State(
        "climate.trv", HVACMode.HEAT, {"temperature": 21.0}
    )
    bt.task_manager = MagicMock()
    snapshots = MagicMock(
        return_value=[SimpleNamespace(entity_id="climate.trv", setpoint=21.0)]
    )

    async def _exercise(infos, *, set_temperature_fn, **kwargs):
        await set_temperature_fn("climate.trv", 30.0)
        await set_temperature_fn("climate.trv", 21.0)
        raise asyncio.CancelledError

    async def _fake_set_temperature(_bt, entity_id, temperature):
        bt.real_trvs[entity_id].commanded_setpoint = temperature

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", snapshots),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise),
        patch(f"{_CLIMATE}.adapter_set_temperature", _fake_set_temperature),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        pytest.raises(asyncio.CancelledError),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    assert trv.commanded_setpoint == 21.0
    assert trv.echo_setpoint_values() == []


@pytest.mark.asyncio
async def test_cancelled_maintenance_mid_first_write_keeps_attempted_setpoint_as_echo(
    bt,
):
    """Cancelling during the first maintenance write preserves that setpoint as an echo."""
    bt._temperature_lock = asyncio.Lock()
    trv = bt.real_trvs["climate.trv"]
    trv.commanded_setpoint = 21.0
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.return_value = State(
        "climate.trv", HVACMode.HEAT, {"temperature": 30.0}
    )
    bt.task_manager = MagicMock()
    snapshots = MagicMock(
        return_value=[SimpleNamespace(entity_id="climate.trv", setpoint=21.0)]
    )

    async def _exercise(infos, *, set_temperature_fn, **kwargs):
        await set_temperature_fn("climate.trv", 30.0)

    async def _fake_set_temperature(_bt, entity_id, temperature):
        bt.real_trvs[entity_id].commanded_setpoint = temperature
        raise asyncio.CancelledError

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", snapshots),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise),
        patch(f"{_CLIMATE}.adapter_set_temperature", _fake_set_temperature),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        pytest.raises(asyncio.CancelledError),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    assert trv.commanded_setpoint == 21.0
    assert trv.echo_setpoint_values() == [30.0]


@pytest.mark.asyncio
async def test_flags_released_even_on_error(bt):
    """If the exercise raises, in_maintenance and ignore_states are still cleared."""
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(
            f"{_CLIMATE}.run_valve_maintenance",
            AsyncMock(side_effect=RuntimeError("boom")),
        ),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        with pytest.raises(RuntimeError):
            await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    assert BetterThermostat.in_maintenance.__get__(bt) is False
    assert bt.ignore_states is False


@pytest.mark.asyncio
async def test_no_control_kick_when_off(bt):
    """In OFF mode no control cycle is queued after maintenance."""
    bt.bt_hvac_mode = HVACMode.OFF
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    bt.control_queue_task.put_nowait.assert_not_called()


@pytest.mark.asyncio
async def test_deferred_control_kicks_even_when_off(bt):
    """A control request deferred during maintenance is honored, even in OFF."""
    bt.bt_hvac_mode = HVACMode.OFF
    bt._control_needed_after_maintenance = True
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    bt.control_queue_task.put_nowait.assert_called_once_with(bt)
    still_needed: bool = bt._control_needed_after_maintenance
    assert still_needed is False


@pytest.mark.asyncio
async def test_failing_control_kick_is_traced(bt, caplog):
    """A control-kick failure is recorded."""
    with (
        caplog.at_level(logging.DEBUG, logger=_CLIMATE),
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        patch(
            f"{_CLIMATE}.request_control_cycle",
            MagicMock(side_effect=RuntimeError("boom")),
        ),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    assert "control cycle request after maintenance failed" in caplog.text
    assert any(record.exc_info for record in caplog.records)


@pytest.mark.asyncio
async def test_failing_control_kick_does_not_mask_the_run(bt):
    """The run's own failure is what the caller sees, not the kick's."""
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(
            f"{_CLIMATE}.run_valve_maintenance",
            AsyncMock(side_effect=ValueError("unreachable TRV")),
        ),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        patch(
            f"{_CLIMATE}.request_control_cycle",
            MagicMock(side_effect=RuntimeError("boom")),
        ),
        pytest.raises(ValueError, match="unreachable TRV"),
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["completed", "raised"])
async def test_a_trv_that_returned_during_maintenance_is_looked_for_after_it(bt, fails):
    """Returned TRVs are looked for once maintenance has ended.

    A TRV startup went ahead without that came back during maintenance was
    left alone then, and it does not necessarily report again soon.
    """
    maintenance_when_looked = []

    async def look():
        maintenance_when_looked.append(
            bt.kernel_state.maintenance.is_blocking(bt.clock.monotonic())
        )

    bt._initialize_arrived_trvs = look
    spawned = []
    bt._spawn_owned = lambda coro, name: spawned.append(coro)
    exercise = AsyncMock(side_effect=RuntimeError("boom") if fails else None)
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", exercise),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        try:
            await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
        except RuntimeError:
            assert fails
    for coro in spawned:
        await coro

    assert maintenance_when_looked == [False]


@pytest.mark.asyncio
async def test_a_maintenance_setpoint_waits_for_a_running_control_write(bt):
    """A setpoint the exercise writes goes out only once the control lock is free.

    A control cycle that was already running when maintenance started reads
    back the value its own setpoint write sent. A maintenance write landing
    in that window would be taken for the control write and watched as such.
    """
    bt._temperature_lock = asyncio.Lock()
    writes = []

    async def _record(_bt, entity_id, temperature):
        writes.append((entity_id, temperature))

    async def _exercise(infos, *, set_temperature_fn, **kwargs):
        await set_temperature_fn("climate.trv", 30.0)

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise),
        patch(f"{_CLIMATE}.adapter_set_temperature", _record),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        async with bt._temperature_lock:
            run = asyncio.create_task(
                BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
            )
            for _ in range(5):
                await asyncio.sleep(0)
            written_while_held = list(writes)
        await run

    assert written_while_held == []
    assert writes == [("climate.trv", 30.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("callback", "adapter", "argument"),
    [
        ("set_valve_fn", "adapter_set_valve", 100),
        ("set_hvac_mode_fn", "write_hvac_mode", "heat"),
    ],
)
async def test_a_maintenance_valve_or_mode_write_waits_for_a_running_control_write(
    bt, callback, adapter, argument
):
    """The exercise moves the valve only between the writes of a control cycle.

    A cycle that was already writing to the TRV when maintenance started
    holds the control lock for all of its writes. A valve or mode command of
    the exercise landing among them would be overwritten by the next one.
    """
    bt._temperature_lock = asyncio.Lock()
    writes = []

    async def _record(_bt, entity_id, value):
        writes.append((entity_id, value))
        return True

    async def _exercise(infos, **callbacks):
        await callbacks[callback]("climate.trv", argument)

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise),
        patch(f"{_CLIMATE}.{adapter}", _record),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
    ):
        async with bt._temperature_lock:
            run = asyncio.create_task(
                BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
            )
            for _ in range(5):
                await asyncio.sleep(0)
            written_while_held = list(writes)
        await run

    assert written_while_held == []
    assert writes == [("climate.trv", argument)]


# ---------------------------------------------------------------------------
# run_valve_maintenance_service: what the user sees when it cannot run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_service_refuses_while_maintenance_runs(bt):
    """A request during a run is refused instead of returning silently."""
    bt.in_maintenance = True
    bt._run_valve_maintenance = AsyncMock()

    with pytest.raises(ServiceValidationError) as refused:
        await BetterThermostat.run_valve_maintenance_service(bt)

    assert refused.value.translation_key == "valve_maintenance_running"
    bt._run_valve_maintenance.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_reports_a_failed_run(bt, caplog):
    """A run that fails surfaces as an error and leaves its cause in the log."""
    bt.in_maintenance = False
    bt.real_trvs = {
        "climate.trv": trv_record(
            entity_id="climate.trv", advanced={"valve_maintenance": True}
        )
    }
    bt._run_valve_maintenance = AsyncMock(side_effect=RuntimeError("adapter gone"))
    bt._spawn_owned = asyncio.create_task

    with pytest.raises(HomeAssistantError) as failed:
        await BetterThermostat.run_valve_maintenance_service(bt)

    assert failed.value.translation_key == "valve_maintenance_failed"
    assert isinstance(failed.value.__cause__, RuntimeError)
    assert "adapter gone" in caplog.text


def _exercise_every_channel():
    """run_valve_maintenance stand-in that drives each write channel once."""

    async def exercise(
        infos, *, set_valve_fn, set_temperature_fn, set_hvac_mode_fn, **kwargs
    ):
        await set_valve_fn("climate.trv", 100)
        await set_temperature_fn("climate.trv", 30.0)
        await set_hvac_mode_fn("climate.trv", HVACMode.HEAT)

    return AsyncMock(side_effect=exercise)


@pytest.mark.parametrize(
    ("quirk_handles", "adapter_writes"),
    [
        pytest.param(True, 0, id="quirk_handles_the_mode"),
        pytest.param(False, 1, id="quirk_leaves_the_mode"),
    ],
)
@pytest.mark.asyncio
async def test_a_run_writes_the_mode_through_the_model_quirk(
    bt, quirk_handles, adapter_writes
):
    """A maintenance mode write goes the way the control cycle sends one.

    The model quirk is asked first, and only a quirk that leaves the mode
    hands it to the adapter.
    """
    bt._temperature_lock = asyncio.Lock()
    quirk_mode_write = AsyncMock(return_value=quirk_handles)
    bt.real_trvs["climate.trv"].model_quirks = SimpleNamespace(
        override_set_hvac_mode=quirk_mode_write
    )
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise_every_channel()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        patch(f"{_CLIMATE}.adapter_set_valve", AsyncMock(return_value=True)),
        patch(f"{_CLIMATE}.adapter_set_temperature", AsyncMock()),
        patch(
            f"{_DELEGATE}.set_hvac_mode", autospec=True, return_value=True
        ) as adapter_mode_write,
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])

    quirk_mode_write.assert_awaited_once_with(bt, "climate.trv", HVACMode.HEAT)
    assert adapter_mode_write.await_count == adapter_writes


@pytest.mark.parametrize(
    ("released", "writes"),
    [pytest.param(True, 0, id="released"), pytest.param(False, 1, id="held")],
)
@pytest.mark.asyncio
async def test_a_run_writes_nothing_while_the_devices_are_released(
    bt, released, writes
):
    """A run under way when the devices are released stops writing to them.

    Its restore at the end is a write as well, and the devices are the
    user's from the release on.
    """
    bt.devices_released = released
    bt._temperature_lock = asyncio.Lock()
    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", _exercise_every_channel()),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        patch(f"{_CLIMATE}.adapter_set_valve", AsyncMock(return_value=True)) as valve,
        patch(f"{_CLIMATE}.adapter_set_temperature", AsyncMock()) as setpoint,
        patch(f"{_CLIMATE}.write_hvac_mode", autospec=True, return_value=True) as mode,
    ):
        await BetterThermostat._run_valve_maintenance(bt, ["climate.trv"])
    assert (valve.await_count, setpoint.await_count, mode.await_count) == (
        writes,
        writes,
        writes,
    )


@pytest.mark.asyncio
async def test_the_service_refuses_while_the_devices_are_released(bt):
    """Valve maintenance on demand is refused while the devices are the user's."""
    bt.devices_released = True
    bt.in_maintenance = False
    with pytest.raises(ServiceValidationError) as raised:
        await BetterThermostat.run_valve_maintenance_service(bt)
    assert raised.value.translation_key == "devices_released"


@pytest.mark.asyncio
async def test_a_run_writes_nothing_to_a_trv_released_on_its_own(bt):
    """A run under way writes to the TRVs still controlled and not to a released one.

    The TRV is released while the run is going on, so its restore at the end
    is not sent either.
    """
    bt.real_trvs = {
        entity_id: trv_record(entity_id=entity_id)
        for entity_id in ("climate.trv", "climate.other")
    }
    bt.released_trvs = {"climate.trv"}
    bt._temperature_lock = asyncio.Lock()

    async def exercise(
        infos, *, set_valve_fn, set_temperature_fn, set_hvac_mode_fn, **kwargs
    ):
        for entity_id in ("climate.trv", "climate.other"):
            await set_valve_fn(entity_id, 100)
            await set_temperature_fn(entity_id, 30.0)
            await set_hvac_mode_fn(entity_id, HVACMode.HEAT)

    with (
        patch(f"{_CLIMATE}.build_trv_snapshots", _snapshots()),
        patch(f"{_CLIMATE}.run_valve_maintenance", AsyncMock(side_effect=exercise)),
        patch(f"{_CLIMATE}.compute_next_maintenance", MagicMock(return_value=_NEXT)),
        patch(f"{_CLIMATE}.adapter_set_valve", AsyncMock(return_value=True)) as valve,
        patch(f"{_CLIMATE}.adapter_set_temperature", AsyncMock()) as setpoint,
        patch(f"{_CLIMATE}.write_hvac_mode", autospec=True, return_value=True) as mode,
    ):
        await BetterThermostat._run_valve_maintenance(
            bt, ["climate.trv", "climate.other"]
        )

    for write in (valve, setpoint, mode):
        assert [call.args[1] for call in write.await_args_list] == ["climate.other"]


@pytest.mark.parametrize(
    ("released", "serviced"),
    [
        pytest.param({"climate.trv"}, ["climate.other"], id="one_released"),
        pytest.param({"climate.trv", "climate.other"}, None, id="every_released"),
    ],
)
@pytest.mark.asyncio
async def test_the_service_leaves_a_released_trv_out(bt, released, serviced):
    """On demand, the run exercises the TRVs still controlled.

    A request that would exercise released TRVs only is refused and names
    them.
    """
    bt.in_maintenance = False
    bt.real_trvs = {
        entity_id: trv_record(entity_id=entity_id, advanced={"valve_maintenance": True})
        for entity_id in ("climate.trv", "climate.other")
    }
    bt.released_trvs = released
    bt._run_valve_maintenance = AsyncMock()
    bt._spawn_owned = asyncio.create_task

    if serviced is None:
        with pytest.raises(ServiceValidationError) as raised:
            await BetterThermostat.run_valve_maintenance_service(bt)
        assert raised.value.translation_key == "trv_released"
        assert raised.value.translation_placeholders == {
            "device_name": "Test BT",
            "entity": "climate.trv, climate.other",
        }
        bt._run_valve_maintenance.assert_not_awaited()
    else:
        await BetterThermostat.run_valve_maintenance_service(bt)
        bt._run_valve_maintenance.assert_awaited_once_with(serviced)
