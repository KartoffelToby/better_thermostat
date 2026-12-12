"""Startup grace window for degraded-mode annunciation.

startup() arms the degraded-mode grace deadline on the lifecycle region
before any degraded-mode check can run, so an optional sensor that is still
unavailable while startup is in progress stays quiet. The INITIALISING ->
STARTING transition in _finalize_startup carries that same deadline, and the
first control cycle (which runs a lifecycle tick) does not promote the
region straight to RUNNING. While the grace window is active,
check_and_update_degraded_mode defers the degraded-mode warning and the
Home Assistant repair issue; both fire once the window has elapsed.
"""

import asyncio
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import State
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import KernelState
from custom_components.better_thermostat.core.fsm.lifecycle import (
    LifecyclePhase,
    tick as lifecycle_tick,
)
from custom_components.better_thermostat.utils.watcher import (
    STARTUP_DEGRADED_GRACE_PERIOD,
    check_and_update_degraded_mode,
)
from tests.factories import ThermostatStandIn, trv_record

_CLIMATE = "custom_components.better_thermostat.climate"
_WATCHER = "custom_components.better_thermostat.utils.watcher"
SENSOR_ID = "sensor.room_temp"
TRV_ID = "climate.test_trv"
WEATHER_ID = "weather.home"


def _startup_bt():
    """Build a minimal BetterThermostat mock for _finalize_startup."""
    mock = ThermostatStandIn()
    mock.device_name = "Test BT"
    mock.is_removed = False
    mock.kernel_state = KernelState()
    mock.clock = FakeClock()
    type(mock).startup_running = BetterThermostat.startup_running
    mock.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, advanced={})}
    mock.entity_ids = [TRV_ID]
    mock.all_trvs = None
    mock.all_entities = dict[str, None]()
    mock.sensor_entity_id = SENSOR_ID
    mock.humidity_sensor_entity_id = None
    mock.window_sensor_entity_id = None
    mock.door_sensor_entity_id = None
    mock.cooler_entity_id = None
    mock.outdoor_sensor_entity_id = None
    mock.weather_entity_id = None
    mock.unavailable_sensors = list[str]()
    # Real containers, not MagicMock attributes: the battery path reads both
    # and a MagicMock answers every lookup with a truthy stand-in, which
    # sends it down branches this mock never meant to exercise.
    mock.devices_states = dict[str, dict[str, object]]()
    mock._next_battery_read = dict[str, float]()
    mock._degraded_warning_emitted = False
    mock._degraded_grace_until = None
    mock._async_unsub_state_changed = None
    mock._trigger_time = AsyncMock()
    mock._trigger_check_weather = AsyncMock()
    mock._startup_control_trvs = AsyncMock()
    mock._initialize_arrived_trvs = AsyncMock()
    mock._hand_over_room_sensor_state = AsyncMock()
    mock._hand_over_humidity_state = AsyncMock()
    mock._hand_over_contact_states = AsyncMock()
    mock.async_update_ha_state = AsyncMock()
    mock.in_maintenance = False
    mock.control_queue_task = asyncio.Queue(maxsize=1)
    mock.hass = MagicMock()
    return mock


async def _run_finalize_startup(
    bt, *, patch_degraded_check=True, failed_at_startup=frozenset()
):
    """Run _finalize_startup with the external hooks patched."""
    patches = [
        patch(f"{_CLIMATE}.await_critical_entities", AsyncMock()),
        patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
        patch(f"{_CLIMATE}.await_optional_sensors", AsyncMock()),
        patch(f"{_CLIMATE}.async_track_time_interval", MagicMock()),
        patch(f"{_CLIMATE}.async_track_state_change_event", MagicMock()),
        patch(f"{_CLIMATE}.async_track_time_change", MagicMock()),
        patch(f"{_CLIMATE}.asyncio.sleep", AsyncMock()),
    ]
    if patch_degraded_check:
        patches.append(patch(f"{_CLIMATE}.check_and_update_degraded_mode", AsyncMock()))
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await BetterThermostat._finalize_startup(bt, failed_at_startup)


def _startup_loop_bt():
    """Build a mock for startup() with an unavailable optional weather entity."""
    bt = _startup_bt()
    bt.weather_entity_id = WEATHER_ID
    bt.version = "1.0.0"
    bt._check_entities_ready = MagicMock(return_value=True)
    bt._collect_trv_states = MagicMock(return_value=[])
    bt._resolve_temperature_range = MagicMock()
    bt._initialize_sensors = MagicMock()
    bt._restore_state = AsyncMock()
    bt._validate_hvac_mode = MagicMock()
    bt._initialize_trvs = AsyncMock()
    bt._finalize_startup = AsyncMock()

    def states_get(entity_id):
        if entity_id == SENSOR_ID:
            return State(SENSOR_ID, "21.0")
        return None

    bt.hass.states.get.side_effect = states_get
    return bt


@pytest.mark.asyncio
async def test_startup_arms_grace_before_the_first_degraded_check(caplog):
    """A dead optional sensor stays quiet during startup and warns post-grace.

    startup() runs a degraded-mode check before _finalize_startup arms the
    STARTING transition; the grace deadline must already be on the lifecycle
    region at that point, or the warning and the repair issue fire while
    startup is still in progress.
    """
    bt = _startup_loop_bt()
    start = bt.clock.now()

    with (
        patch(f"{_WATCHER}.ir.async_create_issue") as create_issue,
        patch(f"{_WATCHER}.get_battery_status", MagicMock()),
    ):
        await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)

        # The grace deadline is armed on the (still INITIALISING) lifecycle
        # region, so the in-startup degraded check saw an active window.
        assert bt._degraded_grace_until == start + STARTUP_DEGRADED_GRACE_PERIOD
        assert bt.kernel_state.lifecycle.phase == LifecyclePhase.INITIALISING
        assert bt.kernel_state.lifecycle.grace_until == bt._degraded_grace_until
        assert bt.kernel_state.control_mode.degraded is True
        assert not any("Entering degraded mode" in r.message for r in caplog.records)
        create_issue.assert_not_called()
        assert bt._degraded_warning_emitted is False

        # The window still expires: with the sensor dead past the deadline,
        # the warning and the repair issue fire.
        bt.clock.advance(STARTUP_DEGRADED_GRACE_PERIOD.total_seconds() + 1)
        with patch(
            "custom_components.better_thermostat.utils.watcher.async_fire_logbook_entry",
            AsyncMock(),
        ):
            await check_and_update_degraded_mode(bt)

        assert any("Entering degraded mode" in r.message for r in caplog.records)
        create_issue.assert_called_once()
        warned: bool = bt._degraded_warning_emitted
        assert warned is True


@pytest.mark.asyncio
async def test_startup_finished_carries_the_deadline_armed_at_startup_begin():
    """_finalize_startup does not restart an already armed grace window."""
    bt = _startup_bt()
    armed = bt.clock.now() + STARTUP_DEGRADED_GRACE_PERIOD
    bt._degraded_grace_until = armed
    bt.kernel_state = replace(
        bt.kernel_state, lifecycle=replace(bt.kernel_state.lifecycle, grace_until=armed)
    )
    bt.clock.advance(60)

    await _run_finalize_startup(bt)

    assert bt._degraded_grace_until == armed
    assert bt.kernel_state.lifecycle.phase == LifecyclePhase.STARTING
    assert bt.kernel_state.lifecycle.grace_until == armed


@pytest.mark.asyncio
async def test_finalize_startup_arms_grace_before_the_startup_triggers():
    """The startup triggers already see an active grace window."""
    bt = _startup_bt()
    seen = {}

    async def capture(_event):
        seen["in_grace"] = bt.kernel_state.lifecycle.in_grace(bt.clock.now())

    bt._trigger_time = AsyncMock(side_effect=capture)

    await _run_finalize_startup(bt)

    assert seen["in_grace"] is True


@pytest.mark.asyncio
async def test_grace_is_armed_with_the_starting_transition():
    """The lifecycle carries the grace deadline as soon as STARTING begins."""
    bt = _startup_bt()
    start = bt.clock.now()
    await _run_finalize_startup(bt)

    assert bt.kernel_state.lifecycle.phase == LifecyclePhase.STARTING
    assert bt._degraded_grace_until == start + STARTUP_DEGRADED_GRACE_PERIOD
    assert bt.kernel_state.lifecycle.grace_until == bt._degraded_grace_until
    assert bt.kernel_state.lifecycle.in_grace(bt.clock.now()) is True


@pytest.mark.asyncio
async def test_grace_survives_a_lifecycle_tick_until_it_elapses():
    """A tick keeps STARTING during the window and promotes RUNNING after."""
    bt = _startup_bt()
    await _run_finalize_startup(bt)

    ticked = lifecycle_tick(bt.kernel_state.lifecycle, bt.clock.now())
    assert ticked.phase == LifecyclePhase.STARTING
    assert ticked.in_grace(bt.clock.now()) is True

    bt.clock.advance(STARTUP_DEGRADED_GRACE_PERIOD.total_seconds() + 1)
    assert ticked.in_grace(bt.clock.now()) is False
    assert lifecycle_tick(ticked, bt.clock.now()).phase == LifecyclePhase.RUNNING


@pytest.mark.asyncio
async def test_post_grace_recheck_uses_the_deadline_armed_at_startup_finish():
    """The degraded recheck task is scheduled with the armed deadline."""
    bt = _startup_bt()
    await _run_finalize_startup(bt)

    recheck_calls = [
        call
        for call in bt._post_grace_recheck.call_args_list
        if call.args[0] == bt._degraded_grace_until
    ]
    assert bt._degraded_grace_until is not None
    assert recheck_calls, "no post-grace recheck scheduled with the armed deadline"


@pytest.mark.asyncio
async def test_degraded_sensor_stays_silent_during_grace_and_warns_after(caplog):
    """An unavailable sensor defers warning and repair issue until grace ends."""
    bt = _startup_bt()
    # Every entity reads as unavailable, so the degraded check sees the room
    # sensor missing while the TRV offers no usable internal temperature.
    bt.hass.states.get.return_value = None

    with patch(
        "custom_components.better_thermostat.utils.watcher.ir.async_create_issue"
    ) as create_issue:
        await _run_finalize_startup(bt, patch_degraded_check=False)

        assert bt.kernel_state.control_mode.degraded is True
        assert not any("Entering degraded mode" in r.message for r in caplog.records)
        create_issue.assert_not_called()
        assert bt._degraded_warning_emitted is False

        bt.clock.advance(STARTUP_DEGRADED_GRACE_PERIOD.total_seconds() + 1)
        with patch(
            "custom_components.better_thermostat.utils.watcher.async_fire_logbook_entry",
            AsyncMock(),
        ):
            await check_and_update_degraded_mode(bt)

        assert any("Entering degraded mode" in r.message for r in caplog.records)
        create_issue.assert_called_once()
        warned: bool = bt._degraded_warning_emitted
        assert warned is True


@pytest.mark.asyncio
async def test_startup_hands_the_trvs_it_failed_to_initialise_on():
    """The pass after startup knows which TRVs startup has just tried."""
    bt = _startup_loop_bt()
    bt._initialize_trvs = AsyncMock(return_value={TRV_ID})

    with (
        patch(f"{_WATCHER}.ir.async_create_issue"),
        patch(f"{_WATCHER}.get_battery_status", MagicMock()),
    ):
        await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)

    bt._finalize_startup.assert_awaited_once_with({TRV_ID})


_HELD_BACK_AT = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
_OFFSET_ID = "number.test_trv_temperature_offset"


def _held_back_trv(bt, *, updated: set[str]) -> None:
    """Leave TRV_ID held back by its offset; ``updated`` reported since."""
    trv = bt.real_trvs[TRV_ID]
    trv.awaiting_initialization = True
    trv.initialization_held_back_on = (
        (TRV_ID, _HELD_BACK_AT),
        (_OFFSET_ID, _HELD_BACK_AT),
    )
    states = {
        TRV_ID: State(TRV_ID, "heat", last_updated=_HELD_BACK_AT),
        _OFFSET_ID: State(_OFFSET_ID, "unavailable", last_updated=_HELD_BACK_AT),
    }
    for entity_id in updated:
        states[entity_id] = State(
            entity_id, "0.0", last_updated=_HELD_BACK_AT + timedelta(seconds=5)
        )
    bt.hass.states.get.side_effect = states.get


@pytest.mark.asyncio
async def test_finalize_startup_does_not_try_a_failed_trv_again_at_once():
    """A TRV startup has just left awaiting, with nothing new, waits.

    Trying it again here would use up one of its attempts on a cause that
    is still there, and its adapter waits would hold up the window and door
    listeners registered after this pass.
    """
    bt = _startup_bt()
    _held_back_trv(bt, updated=set())

    await _run_finalize_startup(bt, failed_at_startup={TRV_ID})

    bt._initialize_arrived_trvs.assert_awaited_once_with(skip={TRV_ID})


@pytest.mark.parametrize("updated", [TRV_ID, _OFFSET_ID], ids=["trv", "offset"])
@pytest.mark.asyncio
async def test_finalize_startup_tries_a_failed_trv_that_has_reported_since(updated):
    """A report that came in before the TRV listener existed is not lost.

    The TRV, or the offset entity that held it back, updated its state
    after startup's attempt failed and before anything listened to it, so
    the look after the subscription tries the TRV again.
    """
    bt = _startup_bt()
    _held_back_trv(bt, updated={updated})

    await _run_finalize_startup(bt, failed_at_startup={TRV_ID})

    bt._initialize_arrived_trvs.assert_awaited_once_with(skip=set())
