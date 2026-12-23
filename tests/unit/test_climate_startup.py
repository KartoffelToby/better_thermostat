"""Tests for the startup() submethods extracted from BetterThermostat.startup().

Covers: _check_entities_ready, _collect_trv_states, _resolve_temperature_range,
_initialize_sensors, _seed_cool_target_from_cooler, _finalize_startup,
_restore_state, _validate_hvac_mode.
"""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
import importlib
import json
import logging
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    PRESET_NONE,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat import climate as climate_module
from custom_components.better_thermostat.adapters.delegate import (
    set_temperature as delegate_set_temperature,
)
from custom_components.better_thermostat.climate import (
    DEFAULT_FALLBACK_TEMPERATURE,
    BetterThermostat,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import KernelState
from custom_components.better_thermostat.core.target_change import ChangeCause
from custom_components.better_thermostat.events.temperature import (
    PLATEAU_ACCEPT_WINDOW,
    trigger_temperature_change,
)
from custom_components.better_thermostat.model_fixes import default as default_quirk
from custom_components.better_thermostat.model_fixes.types import (
    OffsetResetNotSentError,
)
from custom_components.better_thermostat.utils.const import (
    ATTR_STATE_CALL_FOR_HEAT,
    ATTR_STATE_HEAT_LOSS,
    ATTR_STATE_HEATING_POWER,
    ATTR_STATE_MAIN_MODE,
    ATTR_STATE_PRESET_COOL_TEMPERATURE,
    ATTR_STATE_PRESET_COOL_TEMPERATURES,
    ATTR_STATE_PRESET_HEAT_TEMPERATURES,
    ATTR_STATE_PRESET_TEMPERATURE,
    CONF_HOMEMATICIP,
    DEFAULT_TARGET_TEMP,
    MAX_HEAT_LOSS,
    MAX_HEATING_POWER,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.entry_schema import TrvSettings
from custom_components.better_thermostat.utils.helpers import resolve_inbound_setpoint
from custom_components.better_thermostat.utils.preset_manager import PresetManager
from custom_components.better_thermostat.utils.retry import CommandCancelledError
from custom_components.better_thermostat.utils.state_manager import (
    FilterState,
    StateManager,
    ThermalStats,
)
from custom_components.better_thermostat.utils.target_changes import attribute_changes
from custom_components.better_thermostat.utils.watcher import BatteryReading
from tests.factories import (
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    make_trv,
    trv_record,
)

IGNORED_OFFSET_QUIRK = importlib.import_module(
    "custom_components.better_thermostat.model_fixes.20480"
)

SENSOR_ID = "sensor.room_temp"
TRV_ID = "climate.test_trv"
TRV_ID_2 = "climate.test_trv_2"
COOLER_ID = "climate.cooler"
WINDOW_ID = "binary_sensor.window"
DOOR_ID = "binary_sensor.door"
HUMIDITY_ID = "sensor.humidity"
OUTDOOR_ID = "sensor.outdoor_temp"

# The calibration type of a TRV whose offset lives on its own calibration
# entity. Only this type makes startup read the device's offset and the bounds
# it accepts.
LOCAL_CALIBRATION = CalibrationOutput.LOCAL_BASED


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _discard_background_work(coro, *, name):
    """Close a coroutine handed to ``_spawn_owned`` instead of running it."""
    coro.close()
    return DEFAULT


@pytest.fixture
def bt():
    """Create a mock BetterThermostat with sensible defaults."""
    mock = ThermostatStandIn(spec=BetterThermostat)
    # The coroutine handed over was created by the caller; a mock that drops
    # it leaves it unawaited.
    mock._spawn_owned = MagicMock(side_effect=_discard_background_work)
    mock.clock = FakeClock()
    mock.kernel_state = KernelState()
    mock._degraded_grace_until = None
    # The learned state is loaded, from a store that holds none yet.
    mock.state_mgr = StateManager(MagicMock(), "test_entry")
    mock.state_loaded = True
    mock.hass = MagicMock()
    # climate entities publish no unit attribute, so every temperature read off
    # a child state resolves through the system unit.
    mock.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    mock.device_name = "Test BT"
    mock.entity_id = "climate.test_bt"
    mock.available = True
    mock.sensor_entity_id = SENSOR_ID
    # Production holds Trv objects here, not raw dicts: a fixture that maps to
    # a dict passes attribute reads straight through MagicMock and hides
    # whatever the code under test asks of a member.
    mock.real_trvs = {
        TRV_ID: trv_record(
            entity_id=TRV_ID, calibration=None, model="SomeModel", advanced={}
        )
    }
    mock.cooler_entity_id = None
    mock.outdoor_sensor_entity_id = None
    mock.flow_sensor_entity_id = None
    mock.humidity_sensor_entity_id = None
    mock.window_sensor_entity_id = None
    mock.door_sensor_entity_id = None
    mock.has_contact_sensor = False
    mock.all_entities = dict[str, None]()
    mock.unavailable_sensors = list[str]()
    mock.degraded_mode = False
    mock.bt_min_temp = 5.0
    mock.bt_max_temp = 30.0
    mock.cool_min_temperature = None
    mock.cool_max_temperature = None
    mock.heat_target_temperature = 21.0
    mock.configured_min_temperature = None
    mock.configured_max_temperature = None
    mock.bt_target_temperature_step = None
    mock._configured_temperature_step = None
    mock.cool_target_temperature = None
    mock.bt_hvac_mode = None
    mock.room_temperature_filtered = None
    mock.room_temperature_ema = None
    mock._room_temperature_ema_monotonic = None
    mock.room_temperature_ema_tau_seconds = 300.0
    mock.temperature_slope = None
    mock._current_humidity = None
    mock.window_open = None
    mock.contact_open = None
    mock.last_main_hvac_mode = None
    mock.call_for_heat = None
    mock.heating_power = 0.01
    mock.heat_loss_rate = 0.01
    from custom_components.better_thermostat.utils.preset_manager import PresetManager

    mock.preset_mgr = PresetManager(
        mode="none",
        temperatures={"none": 20.0, "comfort": 22.0, "eco": 18.0},
        enabled_presets=["comfort", "eco"],
    )
    mock.preset_modes = ["none", "comfort", "eco"]
    mock.version = "1.0.0"
    mock.startup_running = True
    mock.in_maintenance = False
    # The seed is the one collaborator whose effect on the instance the cooler
    # assertions read back, so it runs for real while staying observable, and so
    # do the two rules it delegates to.
    mock._seed_cool_target_from_cooler.side_effect = lambda log_source: (
        BetterThermostat._seed_cool_target_from_cooler(mock, log_source)
    )
    mock._seed_cool_target.side_effect = lambda setpoint, entity_id: (
        BetterThermostat._seed_cool_target(mock, setpoint, entity_id)
    )
    mock._seed_cool_target_from_preset.side_effect = lambda entity_id, reason: (
        BetterThermostat._seed_cool_target_from_preset(mock, entity_id, reason)
    )
    mock._enforce_cool_above_heat.side_effect = lambda **kwargs: (
        BetterThermostat._enforce_cool_above_heat(mock, **kwargs)
    )
    mock._bound_target_to_range = lambda value: BetterThermostat._bound_target_to_range(
        mock, value
    )
    mock._bound_cool_target_to_range = lambda value: (
        BetterThermostat._bound_cool_target_to_range(mock, value)
    )
    mock._onto_target_grid = lambda value: BetterThermostat._onto_target_grid(
        mock, value
    )
    mock._refresh_temperature_range = lambda: (
        BetterThermostat._refresh_temperature_range(mock)
    )
    mock._applied_target = lambda value, **kwargs: BetterThermostat._applied_target(
        mock, value, **kwargs
    )
    mock._unavailable_trvs = lambda: BetterThermostat._unavailable_trvs(mock)
    mock._first_plausible_trv_temperature = lambda: (
        BetterThermostat._first_plausible_trv_temperature(mock)
    )
    mock._restore_targets_before_preset = lambda old_state, old_preset: (
        BetterThermostat._restore_targets_before_preset(mock, old_state, old_preset)
    )
    return mock


@pytest.fixture
def plateau_bt(bt, hass):
    """A thermostat whose plateau timer is scheduled on a real event loop.

    The plateau path only exists once a reading has been accepted, so the
    baseline reading is fed through the production handler rather than
    assigned, and the TRV write the timer performs is observable on the
    quirk the handler delegates to.
    """
    bt.hass = hass
    bt.startup_running = False
    bt._control_task = None
    bt._window_task = None
    bt._door_task = None
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    bt.in_maintenance = False
    bt._control_needed_after_maintenance = False
    bt.last_external_sensor_change = dt_util.now() - timedelta(hours=2)
    # Startup left the room on a temperature the baseline reading moves
    # significantly away from.
    bt.room_temperature = 19.0
    bt.prev_stable_temperature = None
    bt.last_change_direction = 0
    bt.accum_delta = 0.0
    bt.accum_dir = 0
    bt.pending_temperature = None
    bt.pending_since = None
    bt.plateau_timer_cancel = None
    bt._temperature_filter_lock = None
    bt.is_removed = False
    bt._owned_tasks = set()
    bt._final_flush_task = None
    bt.all_trvs = [{"advanced": {CONF_HOMEMATICIP: False}}]
    # Production holds Trv objects here. A MagicMock in their place answers
    # every attribute read, so a member field the code under test asks for
    # by the wrong name still comes back with something.
    quirks = MagicMock()
    quirks.maybe_set_external_temperature = AsyncMock()
    bt.real_trvs = {
        TRV_ID: trv_record(
            entity_id=TRV_ID,
            calibration=None,
            model_quirks=quirks,
            model="SomeModel",
            advanced={},
        )
    }
    return bt


def _make_trv_state(entity_id=TRV_ID, state="heat", attrs=None):
    """Build a TRV State with typical attributes."""
    default_attrs = {
        "min_temp": 5.0,
        "max_temp": 30.0,
        "target_temp_step": 0.5,
        ATTR_TEMPERATURE: 21.0,
        "current_temperature": 20.0,
    }
    if attrs:
        default_attrs.update(attrs)
    return State(entity_id, state, attributes=default_attrs)


def _make_no_off_trv(entity_id):
    """Build a Trv for a device that never reports "off".

    ``min_temp`` is left empty on purpose: ``_initialize_trvs`` fills it only
    after the startup mode is decided, so this is the shape the startup path
    actually sees.
    """
    return trv_record(
        entity_id=entity_id,
        calibration=None,
        model="SomeModel",
        advanced={"no_off_system_mode": True, "child_lock": False},
    )


def _make_sensor_state(temperature="21.5", state_val=None):
    """Build a sensor State."""
    return State(SENSOR_ID, state_val or temperature)


def _make_cooler_state(attrs, state="cool"):
    """Build a cooler State with the given setpoint attributes."""
    return State(COOLER_ID, state, attributes=attrs)


def _install_states(bt, states):
    """Route ``bt.hass.states.get`` to a per-entity mapping."""
    bt.hass.states.get.side_effect = states.get


# ---------------------------------------------------------------------------
# 0. startup() retry loop unload behavior
# ---------------------------------------------------------------------------


class TestStartupUnloadBailout:
    """The startup retry loop exits when the entity is removed."""

    @pytest.mark.asyncio
    async def test_returns_immediately_when_already_removed(self, bt):
        """Return before any readiness check when the entity is removed."""
        bt.is_removed = True
        bt.startup_running = True

        await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)

        bt._check_entities_ready.assert_not_called()
        bt._collect_trv_states.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_when_removed_during_retry_sleep(self, bt):
        """Exit the retry loop when removal happens while sleeping."""
        bt.is_removed = False
        bt.startup_running = True
        bt._check_entities_ready.return_value = False

        async def fake_wait(_hass, _entity_ids, _seconds):
            bt.is_removed = True
            return False

        with (
            # Each pass of the wait branch reports on the critical entities;
            # against a mocked thermostat that check has nothing to read, and
            # this test is about the bail-out, not about the reporting.
            patch(
                "custom_components.better_thermostat.climate.check_critical_entities",
                new_callable=AsyncMock,
            ),
            patch(
                "custom_components.better_thermostat.climate.wait_for_change",
                side_effect=fake_wait,
            ) as mock_sleep,
        ):
            await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)

        mock_sleep.assert_awaited_once()
        bt._collect_trv_states.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_when_removed_before_trv_initialization(self, bt):
        """Stop before writing to TRVs when removal happens during restore."""
        bt.is_removed = False
        bt.startup_running = True
        bt._check_entities_ready.return_value = True

        async def fake_restore_state(_states):
            bt.is_removed = True

        bt._restore_state.side_effect = fake_restore_state

        with patch(
            "custom_components.better_thermostat.climate.check_and_update_degraded_mode",
            new=AsyncMock(),
        ):
            await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)

        bt._initialize_trvs.assert_not_called()
        bt._finalize_startup.assert_not_called()

    @pytest.mark.asyncio
    async def test_will_remove_from_hass_stops_startup_loop(self, bt):
        """Unload stops the lifecycle so the loop condition terminates."""
        bt._control_task = None
        bt._window_task = None
        bt._door_task = None
        bt.plateau_timer_cancel = None
        bt._owned_tasks = set()
        bt._final_flush_task = None

        await BetterThermostat.async_will_remove_from_hass(bt)

        assert bt.kernel_state.lifecycle.startup_running is False

    @pytest.mark.asyncio
    async def test_will_remove_from_hass_stops_the_offset_return_watch(self, bt):
        """A TRV held back for its offset entity stops watching it on unload."""
        bt._control_task = None
        bt._window_task = None
        bt._door_task = None
        bt.plateau_timer_cancel = None
        bt._owned_tasks = set()
        bt._final_flush_task = None
        stop = MagicMock()
        bt.real_trvs = {
            "climate.held": trv_record(
                entity_id="climate.held", stop_offset_return_watch=stop
            )
        }

        await BetterThermostat.async_will_remove_from_hass(bt)

        stop.assert_called_once_with()


# ---------------------------------------------------------------------------
# 0b. what an unload has to withdraw from hass
# ---------------------------------------------------------------------------


# Half the significance threshold, so this reading reaches the TRVs through
# the plateau timer and through no other accept path.
SUB_THRESHOLD_TEMP = 20.05


async def _feed_sensor_reading(entity, temperature):
    """Publish one external temperature reading and hand it to the handler.

    Home Assistant stores the sensor's state before its change event is
    handled, and the plateau timer reads the stored state back.
    """
    entity.hass.states.async_set(SENSOR_ID, str(temperature))
    event = MagicMock()
    event.data = {"new_state": State(SENSOR_ID, str(temperature))}
    await trigger_temperature_change(entity, event)


def _external_temperature_writes(entity):
    """Return the TRV write an accepted reading performs."""
    return entity.real_trvs[TRV_ID].model_quirks.maybe_set_external_temperature


async def _arm_plateau_timer(entity):
    """Establish a baseline reading, then leave a plateau timer pending."""
    await _feed_sensor_reading(entity, 20.0)
    _external_temperature_writes(entity).assert_awaited_once()
    _external_temperature_writes(entity).reset_mock()

    # The accepted reading is a minute old, so the debounce interval the
    # timer re-checks when it fires has long passed.
    entity.last_external_sensor_change = dt_util.now() - timedelta(seconds=60)

    await _feed_sensor_reading(entity, SUB_THRESHOLD_TEMP)
    assert entity.plateau_timer_cancel is not None
    assert entity.pending_temperature == SUB_THRESHOLD_TEMP
    _external_temperature_writes(entity).assert_not_awaited()


def _pass_the_plateau_window(hass):
    """Advance the loop past the plateau window so a pending timer fires."""
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=PLATEAU_ACCEPT_WINDOW + 5)
    )


class TestPlateauTimerOnRemoval:
    """A pending plateau timer must not outlive the entity that armed it.

    The timer is scheduled on hass, so nothing about the unload stops it on
    its own: it fires against the torn-down instance and writes to devices
    the entity no longer drives.
    """

    @pytest.mark.asyncio
    async def test_armed_timer_fires_while_the_entity_lives(self, hass, plateau_bt):
        """The window elapsing accepts the reading and writes it to the TRV."""
        await _arm_plateau_timer(plateau_bt)

        _pass_the_plateau_window(hass)
        await hass.async_block_till_done()

        _external_temperature_writes(plateau_bt).assert_awaited_once_with(
            plateau_bt, TRV_ID, SUB_THRESHOLD_TEMP
        )

    @pytest.mark.asyncio
    async def test_armed_timer_writes_nothing_after_removal(self, hass, plateau_bt):
        """Removal withdraws the timer, so the window passes without a write."""
        await _arm_plateau_timer(plateau_bt)

        await BetterThermostat.async_will_remove_from_hass(plateau_bt)

        _pass_the_plateau_window(hass)
        await hass.async_block_till_done()

        _external_temperature_writes(plateau_bt).assert_not_awaited()
        assert plateau_bt.plateau_timer_cancel is None

    @pytest.mark.asyncio
    async def test_the_timer_goes_before_the_workers_are_awaited(
        self, hass, plateau_bt
    ):
        """Shutting the workers down yields, and a due timer fires in that gap.

        Every `await` in the teardown hands the loop back, so a timer still
        armed at that point gets its turn and writes to devices the entity is
        in the middle of letting go of.
        """
        await _arm_plateau_timer(plateau_bt)
        order = []
        withdraw_timer = plateau_bt.plateau_timer_cancel

        def record_timer_withdrawal():
            order.append("timer")
            withdraw_timer()

        plateau_bt.plateau_timer_cancel = record_timer_withdrawal

        async def never_finishes():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                order.append("worker")
                raise

        plateau_bt._control_task = hass.async_create_task(never_finishes())
        await asyncio.sleep(0)

        await BetterThermostat.async_will_remove_from_hass(plateau_bt)

        assert order == ["timer", "worker"]


# ---------------------------------------------------------------------------
# 0c. background tasks the entity owns
# ---------------------------------------------------------------------------


@pytest.fixture
def owned_task_bt(bt, hass):
    """A thermostat whose background tasks run on a real event loop.

    Spawning and teardown are both under test here, so the helper that
    starts a task runs for real while staying observable, and no queue
    worker is started, leaving the teardown only the spawned work to
    answer for.
    """
    bt.hass = hass
    bt._control_task = None
    bt._window_task = None
    bt._door_task = None
    bt.plateau_timer_cancel = None
    bt.is_removed = False
    bt._owned_tasks = set()
    bt._final_flush_task = None
    # A first start: Home Assistant saved no state for the thermostat.
    bt.async_get_last_available_state = AsyncMock(return_value=None)
    bt._spawn_owned = lambda coro, *, name: BetterThermostat._spawn_owned(
        bt, coro, name=name
    )
    # A first start: nothing was saved before it.
    bt.async_get_last_available_state = AsyncMock(return_value=None)
    return bt


def _record_readings_into(entity, readings):
    """Make the reading handler append to ``readings`` after one loop turn.

    The turn matters: the handler has to be suspended, not finished, when
    the removal starts, or there is nothing left for the removal to stop.
    """

    async def handle(event):
        await asyncio.sleep(0)
        readings.append(event)

    entity._handle_temperature_reading = AsyncMock(side_effect=handle)


class TestOwnedBackgroundTasks:
    """Work the entity started must end when the entity is removed.

    Home Assistant cancels background tasks when the core shuts down, not
    when a single entity goes away, so an entity that unloads on its own
    leaves them running. Several of them write to TRVs, and a write that
    lands after the unload comes from a thermostat the user no longer has.
    """

    @pytest.mark.asyncio
    async def test_a_dispatched_reading_reaches_the_handler(self, hass, owned_task_bt):
        """A reading dispatched by a live entity is handled."""
        readings: list[object] = []
        _record_readings_into(owned_task_bt, readings)
        event = MagicMock()

        await BetterThermostat._trigger_temperature_change(owned_task_bt, event)
        await hass.async_block_till_done()

        assert readings == [event]

    @pytest.mark.asyncio
    async def test_removal_drops_a_reading_still_in_flight(self, hass, owned_task_bt):
        """A reading dispatched before the removal must not be handled after it.

        Handling it writes the room temperature to TRVs the entity has
        already let go of, so the reading has to die with its entity.
        """
        readings: list[object] = []
        _record_readings_into(owned_task_bt, readings)

        await BetterThermostat._trigger_temperature_change(owned_task_bt, MagicMock())
        assert readings == []

        await BetterThermostat.async_will_remove_from_hass(owned_task_bt)
        await hass.async_block_till_done()

        assert readings == []

    @pytest.mark.asyncio
    async def test_work_handed_over_after_the_removal_began_never_starts(
        self, hass, owned_task_bt
    ):
        """A task started after the removal is not in the set the removal cancels.

        The removal reads ``_owned_tasks`` once and cancels what it finds.
        Anything added afterwards is invisible to it and goes on writing to
        TRVs the entity has already let go of.
        """
        started = asyncio.Event()

        async def write_to_a_trv():
            started.set()

        # Home Assistant runs the on-remove callbacks, which set the flag,
        # before it awaits async_will_remove_from_hass.
        owned_task_bt.is_removed = True
        await BetterThermostat.async_will_remove_from_hass(owned_task_bt)

        task = BetterThermostat._spawn_owned(
            owned_task_bt, write_to_a_trv(), name="bt_late_write"
        )
        await hass.async_block_till_done()

        assert task is None
        assert not started.is_set()
        assert owned_task_bt._owned_tasks == set()

    @pytest.mark.asyncio
    async def test_a_dispatcher_suspended_across_the_removal_starts_nothing(
        self, hass, owned_task_bt
    ):
        """A dispatcher that was mid-await when the removal ran spawns nothing.

        Every dispatcher checks the entity, awaits its watcher checks and only
        then hands work over. The removal fits in that gap, which makes the
        dispatcher's own check stale by the time it spawns.
        """
        handled = []
        in_the_watcher_check = asyncio.Event()
        release_the_watcher_check = asyncio.Event()

        async def suspend_until_released(entity):
            in_the_watcher_check.set()
            await release_the_watcher_check.wait()

        async def handle_the_contact_change(entity, event):
            handled.append(event)

        with (
            patch(
                "custom_components.better_thermostat.climate.check_and_update_degraded_mode",
                side_effect=suspend_until_released,
            ),
            patch(
                "custom_components.better_thermostat.climate.check_critical_entities",
                new=AsyncMock(return_value=True),
            ),
        ):
            dispatch = hass.async_create_task(
                BetterThermostat._trigger_contact_change(
                    owned_task_bt, MagicMock(), handle_the_contact_change, "window"
                )
            )
            await in_the_watcher_check.wait()

            owned_task_bt.is_removed = True
            await BetterThermostat.async_will_remove_from_hass(owned_task_bt)

            release_the_watcher_check.set()
            await dispatch
            await hass.async_block_till_done()

        assert handled == []
        assert owned_task_bt._owned_tasks == set()

    @pytest.mark.asyncio
    async def test_a_timer_firing_in_flight_is_cancelled_by_the_removal(
        self, hass, owned_task_bt
    ):
        """A periodic tick already running when the entity goes must be stopped.

        Unsubscribing an interval ends the next firing, not the one already
        running. These ticks re-send setpoints and the external temperature,
        so one that outlives the unload drives TRVs the entity has let go of.
        """
        reached_the_trv = asyncio.Event()
        writing = asyncio.Event()

        async def keeps_writing(now):
            writing.set()
            await asyncio.sleep(0)
            reached_the_trv.set()

        BetterThermostat._start_owned_timer_work(
            owned_task_bt, keeps_writing, "bt_test_tick", dt_util.utcnow()
        )
        await writing.wait()

        await BetterThermostat.async_will_remove_from_hass(owned_task_bt)
        await hass.async_block_till_done()

        assert not reached_the_trv.is_set()
        assert owned_task_bt._owned_tasks == set()

    @pytest.mark.asyncio
    async def test_a_finished_task_stops_being_tracked(self, hass, owned_task_bt):
        """Tracking must end when the work does.

        A thermostat handles a reading every few seconds for months on end.
        Holding on to every task it ever started would grow without bound
        for the sake of a teardown that has nothing left to cancel.
        """
        readings: list[object] = []
        _record_readings_into(owned_task_bt, readings)

        await BetterThermostat._trigger_temperature_change(owned_task_bt, MagicMock())
        assert len(owned_task_bt._owned_tasks) == 1

        await hass.async_block_till_done()
        # The task drops itself from a callback the loop runs after it ends.
        await asyncio.sleep(0)

        assert owned_task_bt._owned_tasks == set()

    @pytest.mark.asyncio
    async def test_adding_the_entity_binds_its_task_manager(self, hass, owned_task_bt):
        """Tasks the control loop spawns run as Home Assistant background tasks."""
        state_mgr = MagicMock()
        state_mgr.load = AsyncMock()
        state_mgr.flush = AsyncMock()
        owned_task_bt.all_trvs = list[TrvSettings]()
        owned_task_bt._unique_id = "uid"
        owned_task_bt._config_entry_id = "entry"
        owned_task_bt.entity_id = "climate.bt_test"
        owned_task_bt.state_mgr = state_mgr
        owned_task_bt.state_loaded = False

        async def idle_worker(_entity):
            await asyncio.Event().wait()

        module = "custom_components.better_thermostat.climate"
        with (
            patch(f"{module}.control_queue", side_effect=idle_worker),
            patch(f"{module}.migrate_v0_stores", new=AsyncMock()),
        ):
            assert owned_task_bt.task_manager.hass is None
            await BetterThermostat.async_added_to_hass(owned_task_bt)

        assert owned_task_bt.task_manager.hass is hass
        await BetterThermostat.async_will_remove_from_hass(owned_task_bt)
        await hass.async_block_till_done()

    @pytest.mark.asyncio
    async def test_removal_keeps_the_last_state_write(self, hass, owned_task_bt):
        """The save the removal itself performs must not be cancelled with the rest.

        It is the only record the next start has of the learned thermal
        model and the target the user last set; dropping it silently resets
        the thermostat to its defaults on the next restart.
        """
        state_mgr = MagicMock()
        state_mgr.load = AsyncMock()
        state_mgr.flush = AsyncMock()
        owned_task_bt.all_trvs = list[TrvSettings]()
        owned_task_bt._unique_id = "uid"
        owned_task_bt._config_entry_id = "entry"
        owned_task_bt.entity_id = "climate.bt_test"
        owned_task_bt.state_mgr = state_mgr
        owned_task_bt.state_loaded = False

        async def idle_worker(_entity):
            await asyncio.Event().wait()

        module = "custom_components.better_thermostat.climate"
        with (
            patch(f"{module}.control_queue", side_effect=idle_worker),
            patch(f"{module}.migrate_v0_stores", new=AsyncMock()),
        ):
            await BetterThermostat.async_added_to_hass(owned_task_bt)

        save_on_removal = next(
            call.args[0]
            for call in owned_task_bt.async_on_remove.call_args_list
            if getattr(call.args[0], "__name__", "") == "on_remove"
        )
        readings: list[object] = []
        _record_readings_into(owned_task_bt, readings)
        await BetterThermostat._trigger_temperature_change(owned_task_bt, MagicMock())

        # Home Assistant runs the registered removal callbacks after the
        # entity's own teardown, so the save is written last.
        await BetterThermostat.async_will_remove_from_hass(owned_task_bt)
        save_on_removal()
        await hass.async_block_till_done()

        assert readings == []
        state_mgr.flush.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_removal_stops_the_timed_copy_retry_before_the_flush(
        self, hass, owned_task_bt
    ):
        """No timed copy retry outlives the entity.

        The flush still tries the copy once. A timer left running would
        write into the store the next entity for the same entry reads.
        """
        state_mgr = MagicMock()
        state_mgr.load = AsyncMock()
        state_mgr.flush = AsyncMock()
        owned_task_bt.all_trvs = list[TrvSettings]()
        owned_task_bt._unique_id = "uid"
        owned_task_bt._config_entry_id = "entry"
        owned_task_bt.entity_id = "climate.bt_test"
        owned_task_bt.state_mgr = state_mgr
        owned_task_bt.state_loaded = False

        async def idle_worker(_entity):
            await asyncio.Event().wait()

        module = "custom_components.better_thermostat.climate"
        with (
            patch(f"{module}.control_queue", side_effect=idle_worker),
            patch(f"{module}.migrate_v0_stores", new=AsyncMock()),
        ):
            await BetterThermostat.async_added_to_hass(owned_task_bt)

        save_on_removal = next(
            call.args[0]
            for call in owned_task_bt.async_on_remove.call_args_list
            if getattr(call.args[0], "__name__", "") == "on_remove"
        )
        await BetterThermostat.async_will_remove_from_hass(owned_task_bt)
        save_on_removal()
        await hass.async_block_till_done()

        lifecycle = [
            name
            for name, _args, _kwargs in state_mgr.mock_calls
            if name in {"close", "flush"}
        ]
        assert lifecycle == ["close", "flush"]


class TestLoadingTheStoredState:
    """The entity takes over the learned state only once it is loaded."""

    @staticmethod
    def _loading(bt, during_load=None):
        """Wire the entity to a store whose load runs ``during_load`` first."""
        state_mgr = MagicMock()
        state_mgr.clamped_thermal.return_value = ThermalStats(heating_power=0.05)
        state_mgr.filters = FilterState()

        async def load():
            if during_load is not None:
                during_load()

        state_mgr.load = AsyncMock(side_effect=load)
        state_mgr.flush = AsyncMock()
        bt.all_trvs = list[TrvSettings]()
        bt._unique_id = "uid"
        bt._config_entry_id = "entry"
        bt.entity_id = "climate.bt_test"
        bt.state_mgr = state_mgr
        bt.state_loaded = False
        bt.heating_power = 0.01
        bt._hydrate_thermal_from_state = lambda: (
            BetterThermostat._hydrate_thermal_from_state(bt)
        )
        return state_mgr

    @staticmethod
    def _on_remove(bt):
        return next(
            call.args[0]
            for call in bt.async_on_remove.call_args_list
            if getattr(call.args[0], "__name__", "") == "on_remove"
        )

    @pytest.mark.asyncio
    async def test_a_rename_finds_the_state_in_memory_only_after_the_load(
        self, hass, owned_task_bt
    ):
        """Before the load a rename is left to it; after the load it is not."""
        bt = owned_task_bt
        seen_during_load = []
        state_mgr = self._loading(
            bt,
            during_load=lambda: seen_during_load.append(
                BetterThermostat.state_in_memory.__get__(bt)
            ),
        )

        assert BetterThermostat.state_in_memory.__get__(bt) is None
        with patch(
            "custom_components.better_thermostat.climate.migrate_v0_stores",
            new=AsyncMock(),
        ):
            await BetterThermostat.async_added_to_hass(bt)

        assert seen_during_load == [None]
        assert bt.state_loaded is True
        assert BetterThermostat.state_in_memory.__get__(bt) is state_mgr
        assert bt.heating_power == 0.05
        await BetterThermostat.async_will_remove_from_hass(bt)
        await hass.async_block_till_done()

    @pytest.mark.asyncio
    async def test_a_removal_during_the_load_saves_nothing(self, hass, owned_task_bt):
        """The load of a removed entity is closed and neither saved nor applied."""
        bt = owned_task_bt

        def remove_during_load():
            self._on_remove(bt)()

        state_mgr = self._loading(bt, during_load=remove_during_load)
        with patch(
            "custom_components.better_thermostat.climate.migrate_v0_stores",
            new=AsyncMock(),
        ):
            await BetterThermostat.async_added_to_hass(bt)
        await hass.async_block_till_done()

        assert bt.state_loaded is False
        assert BetterThermostat.state_in_memory.__get__(bt) is None
        state_mgr.close.assert_called_once_with()
        state_mgr.flush.assert_not_awaited()
        state_mgr.forget_thermostats_except.assert_not_called()
        assert bt._final_flush_task is None
        assert bt.heating_power == 0.01

    @pytest.mark.asyncio
    async def test_a_removal_after_the_load_saves_the_state(self, hass, owned_task_bt):
        """Once the state is loaded, the removal writes it and lets go of it."""
        bt = owned_task_bt
        state_mgr = self._loading(bt)
        with patch(
            "custom_components.better_thermostat.climate.migrate_v0_stores",
            new=AsyncMock(),
        ):
            await BetterThermostat.async_added_to_hass(bt)

        await BetterThermostat.async_will_remove_from_hass(bt)
        self._on_remove(bt)()
        await hass.async_block_till_done()

        assert BetterThermostat.state_in_memory.__get__(bt) is None
        state_mgr.close.assert_called_once_with()
        state_mgr.flush.assert_awaited_once()


# ---------------------------------------------------------------------------
# 1. _check_entities_ready
# ---------------------------------------------------------------------------


class TestCheckEntitiesReady:
    """Tests for _check_entities_ready."""

    @pytest.mark.parametrize(
        "sensor",
        [
            None,
            State(SENSOR_ID, STATE_UNAVAILABLE),
            State(SENSOR_ID, STATE_UNKNOWN),
            State(SENSOR_ID, "not a number", {"unit_of_measurement": "°C"}),
            State(SENSOR_ID, "126.5", {"unit_of_measurement": "°C"}),
        ],
        ids=["absent", "unavailable", "unknown", "non-numeric", "implausible"],
    )
    def test_a_missing_room_sensor_is_waited_for_inside_the_grace_window(
        self, bt, sensor
    ):
        """A sensor without a usable reading is not replaced inside the window.

        A slow sensor looks exactly like a dead one at boot, and one that
        turns up in time, or settles on a plausible value, is the one the
        room should start on.
        """
        _arm_grace(bt, remaining=timedelta(seconds=30))
        bt.hass.states.get.return_value = _make_trv_state()

        assert BetterThermostat._check_entities_ready(bt, sensor) is False

    def test_trv_none_returns_false(self, bt):
        """Return False when TRV state is None."""
        sensor = _make_sensor_state()
        bt.hass.states.get.return_value = None
        result = BetterThermostat._check_entities_ready(bt, sensor)
        assert result is False

    def test_trv_unavailable_returns_false(self, bt):
        """Return False when TRV is unavailable."""
        sensor = _make_sensor_state()
        bt.hass.states.get.return_value = State(TRV_ID, STATE_UNAVAILABLE)
        result = BetterThermostat._check_entities_ready(bt, sensor)
        assert result is False

    def test_trv_unknown_returns_false(self, bt):
        """An entity saying nothing leaves its device unaccounted for."""
        sensor = _make_sensor_state()
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID)}
        bt.hass.states.get.return_value = State(TRV_ID, STATE_UNKNOWN)
        result = BetterThermostat._check_entities_ready(bt, sensor)
        assert result is False

    def test_a_model_that_reports_unknown_while_driven_is_ready(self, bt):
        """Waiting for a TRV that is already taking commands never ends.

        A TRV driven through a mode its climate entity does not describe
        reports ``unknown`` for as long as that mode holds, so the startup
        loop would keep waiting for a device that is right there.
        """
        from custom_components.better_thermostat.model_fixes import ZWA021
        from custom_components.better_thermostat.utils.const import CalibrationOutput

        sensor = _make_sensor_state()
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                model_quirks=ZWA021,
                advanced={"calibration": CalibrationOutput.DIRECT_VALVE_BASED},
            )
        }
        bt.hass.states.get.return_value = State(TRV_ID, STATE_UNKNOWN)
        result = BetterThermostat._check_entities_ready(bt, sensor)
        assert result is True

    def test_all_ready_returns_true(self, bt):
        """Return True when all entities are ready."""
        sensor = _make_sensor_state()
        bt.hass.states.get.return_value = _make_trv_state()
        result = BetterThermostat._check_entities_ready(bt, sensor)
        assert result is True

    def test_multiple_trvs_second_unavailable(self, bt):
        """Inside the grace window every TRV is waited for.

        A TRV whose integration is still loading at boot looks exactly like
        one that is gone, and only one initialised with the others is set up
        in full by startup.
        """
        sensor = _make_sensor_state()
        _arm_grace(bt, remaining=timedelta(seconds=30))
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }

        def side_effect(entity_id):
            if entity_id == TRV_ID:
                return _make_trv_state()
            return State(TRV_ID_2, STATE_UNAVAILABLE)

        bt.hass.states.get.side_effect = side_effect
        result = BetterThermostat._check_entities_ready(bt, sensor)
        assert result is False

    def test_one_trv_gone_after_the_grace_window_lets_startup_go_ahead(
        self, bt, caplog
    ):
        """Once the grace window has closed, the TRVs that are there suffice.

        Waiting on would leave the room without its window and sensor
        listeners and its reachable TRVs uncontrolled for as long as the one
        TRV stays away. The TRV that is left behind is named.
        """
        sensor = _make_sensor_state()
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        _two_trvs_second_gone(bt)

        with caplog.at_level(logging.WARNING):
            result = BetterThermostat._check_entities_ready(bt, sensor)

        assert result is True
        assert TRV_ID_2 in caplog.text
        assert TRV_ID not in caplog.text.replace(TRV_ID_2, "")

    def test_every_trv_gone_after_the_grace_window_keeps_waiting(self, bt):
        """A room without a single TRV to drive does not start.

        There is nothing to command, and the temperature range and the mode
        startup reads off the TRVs would have nothing to be read from.
        """
        sensor = _make_sensor_state()
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }
        bt.hass.states.get.side_effect = lambda entity_id: State(
            entity_id, STATE_UNAVAILABLE
        )

        assert BetterThermostat._check_entities_ready(bt, sensor) is False

    @pytest.mark.parametrize(
        ("released_trvs", "ready"),
        [
            pytest.param(set(), True, id="none_released"),
            pytest.param({TRV_ID}, False, id="only_the_available_trv_released"),
            pytest.param({TRV_ID, TRV_ID_2}, True, id="every_trv_released"),
        ],
    )
    def test_a_released_trv_is_not_one_the_room_starts_on(
        self, bt, released_trvs, ready
    ):
        """Past the window, the room needs a TRV it controls, or none to control.

        The first TRV reports and the second is gone. Released, the first
        leaves no TRV to start on, and the room waits as one whose TRVs are
        all gone does; with both released it starts.
        """
        sensor = _make_sensor_state()
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        _two_trvs_second_gone(bt)
        bt.released_trvs = released_trvs

        assert BetterThermostat._check_entities_ready(bt, sensor) is ready

    @pytest.mark.parametrize(
        ("devices_released", "released_trvs", "ready"),
        [
            pytest.param(False, {TRV_ID}, False, id="one_trv_released"),
            pytest.param(False, {TRV_ID, TRV_ID_2}, True, id="every_trv_released"),
            pytest.param(True, set(), True, id="devices_released"),
        ],
    )
    def test_a_room_with_every_trv_released_starts_without_them(
        self, bt, devices_released, released_trvs, ready
    ):
        """A room that controls no TRV does not wait for one after the window.

        With a TRV still under control the room waits for it, as above;
        with every TRV released, one by one or with the room's devices, it
        starts on its saved state.
        """
        sensor = _make_sensor_state()
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }
        bt.devices_released = devices_released
        bt.released_trvs = released_trvs
        bt.hass.states.get.side_effect = lambda entity_id: State(
            entity_id, STATE_UNAVAILABLE
        )

        assert BetterThermostat._check_entities_ready(bt, sensor) is ready

    @pytest.mark.parametrize(
        "sensor",
        [None, State(SENSOR_ID, STATE_UNAVAILABLE), State(SENSOR_ID, STATE_UNKNOWN)],
        ids=["absent", "unavailable", "unknown"],
    )
    def test_a_missing_room_sensor_lets_startup_go_ahead_after_the_grace_window(
        self, bt, caplog, sensor
    ):
        """Past the grace window a TRV temperature stands in for the sensor.

        The room controls on the TRV's internal temperature when its sensor
        drops out at runtime, so a sensor that is already gone at boot must
        not keep it from starting at all. The missing sensor is named.
        """
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        bt.hass.states.get.return_value = _make_trv_state()

        with caplog.at_level(logging.WARNING):
            result = BetterThermostat._check_entities_ready(bt, sensor)

        assert result is True
        assert SENSOR_ID in caplog.text

    @pytest.mark.parametrize(
        "current_temperature", [None, 126.5], ids=["no_reading", "implausible"]
    )
    def test_a_missing_room_sensor_without_a_trv_temperature_keeps_waiting(
        self, bt, current_temperature
    ):
        """Without the sensor, a room needs a TRV temperature to control on.

        Starting on no reading at all would regulate the room on a made-up
        default temperature.
        """
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        bt.hass.states.get.return_value = _make_trv_state(
            attrs={"current_temperature": current_temperature}
        )

        assert BetterThermostat._check_entities_ready(bt, None) is False

    def test_a_missing_room_sensor_ignores_the_reading_of_an_unavailable_trv(self, bt):
        """Only a TRV that is there can stand in for the room sensor.

        The reachable TRV reports no temperature, and the one that does is
        unavailable, so there is nothing live to control on.
        """
        _arm_grace(bt, remaining=timedelta(seconds=-1))
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }
        _install_states(
            bt,
            {
                TRV_ID: _make_trv_state(TRV_ID, state=STATE_UNAVAILABLE),
                TRV_ID_2: _make_trv_state(
                    TRV_ID_2, attrs={"current_temperature": None}
                ),
            },
        )

        assert BetterThermostat._check_entities_ready(bt, None) is False


def _arm_grace(bt, *, remaining: timedelta) -> None:
    """Arm the critical grace window to end ``remaining`` from the clock's now."""
    now = bt.clock.now()
    bt._critical_grace_until = now + remaining


def _two_trvs_second_gone(bt) -> None:
    """Give ``bt`` two TRVs, the first ready and the second unavailable."""
    bt.real_trvs = {
        TRV_ID: trv_record(entity_id=TRV_ID),
        TRV_ID_2: trv_record(entity_id=TRV_ID_2),
    }

    def side_effect(entity_id):
        if entity_id == TRV_ID:
            return _make_trv_state()
        return State(TRV_ID_2, STATE_UNAVAILABLE)

    bt.hass.states.get.side_effect = side_effect


# ---------------------------------------------------------------------------
# 2. _collect_trv_states
# ---------------------------------------------------------------------------


class TestCollectTrvStates:
    """Tests for _collect_trv_states."""

    @pytest.mark.parametrize(
        ("released_trvs", "read"),
        [
            pytest.param(set(), [TRV_ID, TRV_ID_2, COOLER_ID], id="none_released"),
            pytest.param({TRV_ID}, [TRV_ID_2, COOLER_ID], id="one_released"),
            pytest.param(
                {TRV_ID, TRV_ID_2}, [TRV_ID, TRV_ID_2, COOLER_ID], id="every_released"
            ),
        ],
    )
    def test_a_trv_released_on_its_own_is_not_read(self, bt, released_trvs, read):
        """Startup takes nothing from a TRV the user has, unless all of them are.

        With every TRV released the room reads them, as a room whose devices
        are released does. The separate cooler is read either way.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }
        bt.released_trvs = released_trvs
        bt.hass.states.get.side_effect = _make_trv_state

        result = BetterThermostat._collect_trv_states(bt)

        assert [state.entity_id for state in result] == read

    def test_a_cooler_that_is_a_released_trv_is_not_read(self, bt):
        """A device wired as TRV and as cooler, released, is left out in both roles."""
        bt.cooler_entity_id = TRV_ID
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }
        bt.released_trvs = {TRV_ID}
        bt.hass.states.get.side_effect = _make_trv_state

        result = BetterThermostat._collect_trv_states(bt)

        assert [state.entity_id for state in result] == [TRV_ID_2]

    @pytest.mark.parametrize(
        ("released_trvs", "taken"),
        [
            pytest.param({TRV_ID}, (TRV_ID_2, 18.0), id="one_released"),
            pytest.param({TRV_ID, TRV_ID_2}, (TRV_ID, 23.0), id="every_released"),
        ],
    )
    def test_the_temperature_stand_in_skips_a_released_trv(
        self, bt, released_trvs, taken
    ):
        """Without a room sensor, the room starts on a TRV it controls."""
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }
        bt.released_trvs = released_trvs
        readings = {TRV_ID: 23.0, TRV_ID_2: 18.0}
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id, attrs={"current_temperature": readings[entity_id]}
        )

        assert BetterThermostat._first_plausible_trv_temperature(bt) == taken

    def test_collects_single_trv(self, bt):
        """Collect state for a single TRV."""
        trv_state = _make_trv_state()
        bt.hass.states.get.return_value = trv_state
        result = BetterThermostat._collect_trv_states(bt)
        assert len(result) == 1
        assert result[0] is trv_state

    def test_includes_cooler_when_available(self, bt):
        """Include cooler entity in collected states."""
        bt.cooler_entity_id = COOLER_ID
        cooler_state = State(COOLER_ID, "cool", {"min_temp": 18, "max_temp": 28})
        trv_state = _make_trv_state()

        def side_effect(entity_id):
            if entity_id == TRV_ID:
                return trv_state
            if entity_id == COOLER_ID:
                return cooler_state
            return None

        bt.hass.states.get.side_effect = side_effect
        result = BetterThermostat._collect_trv_states(bt)
        assert len(result) == 2
        assert cooler_state in result

    def test_skips_unavailable_cooler(self, bt):
        """Test Skips unavailable cooler."""
        bt.cooler_entity_id = COOLER_ID
        trv_state = _make_trv_state()

        def side_effect(entity_id):
            if entity_id == TRV_ID:
                return trv_state
            if entity_id == COOLER_ID:
                return State(COOLER_ID, STATE_UNAVAILABLE)
            return None

        bt.hass.states.get.side_effect = side_effect
        result = BetterThermostat._collect_trv_states(bt)
        assert len(result) == 1

    def test_missing_trv_state_skipped(self, bt):
        """Test Missing trv state skipped."""
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2),
        }

        def side_effect(entity_id):
            if entity_id == TRV_ID:
                return _make_trv_state()
            return None

        bt.hass.states.get.side_effect = side_effect
        result = BetterThermostat._collect_trv_states(bt)
        assert len(result) == 1

    def test_a_trv_awaiting_initialization_is_left_out(self, bt):
        """A TRV startup went ahead without contributes no state.

        Its state was unavailable when startup read the others, and what is
        read from these states, the range, the restored target and the mode,
        would be read off a device that has not been set up.
        """
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2, awaiting_initialization=True),
        }
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        result = BetterThermostat._collect_trv_states(bt)

        assert [state.entity_id for state in result] == [TRV_ID]


# ---------------------------------------------------------------------------
# 3. _resolve_temperature_range
# ---------------------------------------------------------------------------


class TestResolveTemperatureRange:
    """Tests for _resolve_temperature_range."""

    def test_normal_range(self, bt):
        """Test Normal range."""
        states = [_make_trv_state(attrs={"min_temp": 5.0, "max_temp": 30.0})]
        BetterThermostat._resolve_temperature_range(bt, states)
        assert bt.bt_min_temp == 5.0
        assert bt.bt_max_temp == 30.0

    def test_min_greater_than_max(self, bt):
        """When heater min > cooler max, range is still set."""
        states = [_make_trv_state(attrs={"min_temp": 20.0, "max_temp": 15.0})]
        # Set attributes so reduce_attribute returns the right values
        bt.bt_min_temp = None
        bt.bt_max_temp = None
        BetterThermostat._resolve_temperature_range(bt, states)
        # min_temp=20, max_temp=15 → warning
        assert bt.bt_min_temp == 20.0
        assert bt.bt_max_temp == 15.0

    def test_step_already_set_not_overwritten(self, bt):
        """Test Step already set not overwritten."""
        bt.bt_target_temperature_step = 1.0
        states = [_make_trv_state(attrs={"target_temp_step": 0.5})]
        BetterThermostat._resolve_temperature_range(bt, states)
        assert bt.bt_target_temperature_step == 1.0

    def test_step_none_gets_resolved(self, bt):
        """Test Step none gets resolved."""
        bt.bt_target_temperature_step = None
        states = [_make_trv_state(attrs={"target_temp_step": 0.5})]
        BetterThermostat._resolve_temperature_range(bt, states)
        assert bt.bt_target_temperature_step == 0.5


# ---------------------------------------------------------------------------
# 4. _initialize_sensors
# ---------------------------------------------------------------------------


class TestInitializeSensors:
    """Tests for _initialize_sensors."""

    def test_sensor_ok_sets_room_temperature(self, bt):
        """A healthy sensor reading sets the room temperature."""
        sensor = _make_sensor_state("21.5")
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.room_temperature is not None
        assert SENSOR_ID in bt.all_entities

    def test_sensor_unavailable_falls_back_to_trv(self, bt):
        """Test Sensor unavailable falls back to trv."""
        sensor = State(SENSOR_ID, STATE_UNAVAILABLE)
        trv_state = _make_trv_state(attrs={"current_temperature": 19.5})
        bt.hass.states.get.return_value = trv_state
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.room_temperature is not None

    def test_no_sensor_no_trv_uses_default(self, bt):
        """Test No sensor no trv uses default."""
        sensor = State(SENSOR_ID, STATE_UNAVAILABLE)
        # TRV has no current_temperature
        trv_state = _make_trv_state(attrs={"current_temperature": None})
        bt.hass.states.get.return_value = trv_state
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.room_temperature == DEFAULT_FALLBACK_TEMPERATURE

    def test_implausible_sensor_value_falls_back_to_trv(self, bt):
        """AVM 126.5 °C marker from the room sensor falls back to a TRV reading."""
        sensor = _make_sensor_state("126.5")
        trv_state = _make_trv_state(attrs={"current_temperature": 19.5})
        bt.hass.states.get.return_value = trv_state
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.room_temperature == 19.5

    def test_implausible_trv_value_falls_back_to_default(self, bt):
        """If both sensor and TRV are implausible, the default fallback is used."""
        sensor = State(SENSOR_ID, STATE_UNAVAILABLE)
        trv_state = _make_trv_state(attrs={"current_temperature": 126.5})
        bt.hass.states.get.return_value = trv_state
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.room_temperature == DEFAULT_FALLBACK_TEMPERATURE

    def test_implausible_sensor_implausible_trv_uses_default(self, bt):
        """Implausible sensor AND implausible TRV → default fallback."""
        sensor = _make_sensor_state("127.0")
        trv_state = _make_trv_state(attrs={"current_temperature": 126.5})
        bt.hass.states.get.return_value = trv_state
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.room_temperature == DEFAULT_FALLBACK_TEMPERATURE

    def test_window_open_detected(self, bt):
        """Test Window open detected."""
        bt.window_sensor_entity_id = WINDOW_ID
        sensor = _make_sensor_state("20.0")

        def side_effect(entity_id):
            if entity_id == WINDOW_ID:
                return State(WINDOW_ID, "on")
            return None

        bt.hass.states.get.side_effect = side_effect
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.kernel_state.window.effective_open is True
        assert WINDOW_ID in bt.all_entities

    def test_window_none_defaults_closed(self, bt):
        """Test Window none defaults closed."""
        bt.window_sensor_entity_id = None
        sensor = _make_sensor_state("20.0")
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.kernel_state.window.effective_open is False

    def test_door_open_detected(self, bt):
        """Test Door open detected."""
        bt.door_sensor_entity_id = DOOR_ID
        sensor = _make_sensor_state("20.0")

        def side_effect(entity_id):
            if entity_id == DOOR_ID:
                return State(DOOR_ID, "on")
            return None

        bt.hass.states.get.side_effect = side_effect
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.kernel_state.door.effective_open is True
        assert DOOR_ID in bt.all_entities

    def test_door_none_defaults_closed(self, bt):
        """Test Door none defaults closed."""
        bt.door_sensor_entity_id = None
        sensor = _make_sensor_state("20.0")
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.kernel_state.door.effective_open is False

    def test_door_unavailable_assumes_closed(self, bt):
        """Test Door sensor unavailable at startup counts as closed."""
        bt.door_sensor_entity_id = DOOR_ID
        sensor = _make_sensor_state("20.0")

        def side_effect(entity_id):
            if entity_id == DOOR_ID:
                return State(DOOR_ID, "unavailable")
            return None

        bt.hass.states.get.side_effect = side_effect
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt.kernel_state.door.effective_open is False

    def test_humidity_sensor_initialized(self, bt):
        """Test Humidity sensor initialized."""
        bt.humidity_sensor_entity_id = HUMIDITY_ID
        sensor = _make_sensor_state("20.0")
        bt.hass.states.get.return_value = State(HUMIDITY_ID, "55.0")
        BetterThermostat._initialize_sensors(bt, sensor)
        assert HUMIDITY_ID in bt.all_entities

    def test_unreadable_humidity_stays_unknown(self, bt):
        """A humidity that does not parse is not reported as 0 %.

        0 % is a reading a room can publish, so a sensor whose value cannot be
        read has to stay unknown instead of being answered with a number.
        """
        bt.humidity_sensor_entity_id = HUMIDITY_ID
        bt._current_humidity = 55.0
        sensor = _make_sensor_state("20.0")
        bt.hass.states.get.return_value = State(HUMIDITY_ID, "not-a-number")
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt._current_humidity is None

    def test_humidity_sensor_without_state_stays_unknown(self, bt):
        """A humidity sensor that has not published yet stays unknown.

        This is the only pass that reads the sensor at startup, so a sensor
        without a state has to leave the humidity unset here.
        """
        bt.humidity_sensor_entity_id = HUMIDITY_ID
        bt._current_humidity = 55.0
        sensor = _make_sensor_state("20.0")
        bt.hass.states.get.return_value = None
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt._current_humidity is None

    def test_unavailable_humidity_sensor_stays_unknown(self, bt):
        """An unavailable humidity sensor leaves the humidity unset."""
        bt.humidity_sensor_entity_id = HUMIDITY_ID
        bt._current_humidity = 55.0
        sensor = _make_sensor_state("20.0")
        bt.hass.states.get.return_value = State(HUMIDITY_ID, STATE_UNAVAILABLE)
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt._current_humidity is None

    def test_without_a_humidity_sensor_no_reading_is_published(self, bt):
        """A thermostat without a humidity sensor reports no humidity.

        0 % is a humidity a room can publish, so answering "no sensor" with a
        number presents an absent measurement as a measured one.
        """
        bt.humidity_sensor_entity_id = None
        bt._current_humidity = 55.0
        sensor = _make_sensor_state("20.0")
        BetterThermostat._initialize_sensors(bt, sensor)
        assert bt._current_humidity is None

    def test_ema_initialized_with_room_temperature(self, bt):
        """The EMA starts from the room temperature."""
        sensor = _make_sensor_state("21.5")
        with patch(
            "custom_components.better_thermostat.climate._update_room_temperature_ema"
        ) as update_ema:
            BetterThermostat._initialize_sensors(bt, sensor)
        update_ema.assert_called_once_with(bt, 21.5)


# ---------------------------------------------------------------------------
# 5. Cooling target seeded from the cooler
# ---------------------------------------------------------------------------


async def _run_startup(bt, restored_target, restored_cool_target=None):
    """Run startup() with a restore step that installs the restored targets."""
    bt.is_removed = False
    bt._check_entities_ready.return_value = True

    async def _restore(_states):
        bt.heat_target_temperature = restored_target
        if restored_cool_target is not None:
            bt.cool_target_temperature = restored_cool_target

    bt._restore_state.side_effect = _restore
    with patch(f"{_CLIMATE}.check_and_update_degraded_mode", AsyncMock()):
        await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)


class TestStartupCoolTargetSeed:
    """startup() takes a cooling target off the cooler once the restore is done.

    The cooler's own setpoint is the only value that can fill a cooling target
    nothing else supplies, and it is read where both the temperature range and
    the heating target are final: the range is what the value is clamped into,
    the heating target what it is ordered against.
    """

    @pytest.mark.asyncio
    async def test_single_setpoint_cooler_seeds_the_cool_target(self, bt):
        """A cooler driven through a single setpoint is read from temperature."""
        bt.cooler_entity_id = COOLER_ID
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature == 24.0

    @pytest.mark.asyncio
    async def test_the_seed_is_bounded_by_the_cooler_range(self, bt):
        """A cooler setpoint above the heads' maximum is taken as reported."""
        bt.cooler_entity_id = COOLER_ID
        bt.cool_min_temperature = 16.0
        bt.cool_max_temperature = 35.0
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 33.0})})

        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature == 33.0

    @pytest.mark.asyncio
    async def test_range_only_cooler_seeds_from_target_temperature_high(self, bt):
        """A range-only cooler publishes an empty temperature and a range.

        Its setpoint sits in target_temp_high, so reading only temperature
        would leave the cool target unset for the whole session.
        """
        bt.cooler_entity_id = COOLER_ID
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {
                        ATTR_TEMPERATURE: None,
                        "target_temp_low": 19.0,
                        "target_temp_high": 25.5,
                    }
                )
            },
        )

        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature == 25.5

    @pytest.mark.asyncio
    async def test_unavailable_cooler_leaves_the_cool_target_unknown(self, bt):
        """An unavailable cooler contributes no setpoint to this read.

        The device may not have reported in yet, or it may have dropped off
        again; either way there is nothing to take, and the cool target stays
        unknown for the re-read at the end of startup to pick up.
        """
        bt.cooler_entity_id = COOLER_ID
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 24.0}, state=STATE_UNAVAILABLE
                )
            },
        )

        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature is None

    @pytest.mark.asyncio
    async def test_setpoint_inside_the_configured_range_is_taken_unchanged(
        self, bt, caplog
    ):
        """A setpoint clearing both bounds and the heating target is adopted as is.

        Nothing about such a value has to be corrected, so it reaches the
        cooling channel exactly as the device reports it and no correction is
        annunciated.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        caplog.set_level(logging.WARNING)
        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature == 24.0
        assert bt.heat_target_temperature == 21.0
        assert caplog.text == ""

    @pytest.mark.asyncio
    async def test_setpoint_outside_the_configured_range_is_clamped(self, bt, caplog):
        """A cooler reporting below the configured minimum is brought into range.

        Better Thermostat advertises the overlap of the ranges its devices
        advertise, and a cooler that was unreachable while that overlap was
        derived contributed no bounds to it. The heating target is well clear of
        the value, so the clamp is the only correction, and it is annunciated
        because the clamped value is written back to the device.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_min_temp = 18.0
        bt.bt_target_temperature_step = 0.5
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 16.0})})

        caplog.set_level(logging.WARNING)
        await _run_startup(bt, restored_target=15.0)

        assert bt.cool_target_temperature == 18.0
        assert (
            "reported setpoint 16.0 outside of range while the cool target is "
            "unknown, taking 18.0 as the cool target" in caplog.text
        )

    @pytest.mark.asyncio
    async def test_setpoint_is_ordered_against_the_restored_heating_target(self, bt):
        """The heating target the restore installs is the one that bounds the seed.

        Reading the cooler before the restore would order the value against the
        construction default instead, and the pair Better Thermostat ends up
        holding would have the cooling target below the heating one.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.heat_target_temperature = DEFAULT_TARGET_TEMP
        bt.bt_target_temperature_step = 0.5
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 20.0})})

        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature == 21.5
        assert bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    async def test_restored_preset_cool_target_is_not_overwritten(self, bt):
        """A preset carries a cooling target the user chose, so it is kept.

        The device is only asked for a target nothing else supplies, and a
        restored preset supplies one.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        await _run_startup(bt, restored_target=21.0, restored_cool_target=26.0)

        assert bt.cool_target_temperature == 26.0

    @pytest.mark.asyncio
    async def test_no_cooler_configured_leaves_the_cool_target_unknown(self, bt):
        """Without a cooling channel there is no device to take a target from.

        Every state lookup answers with a readable setpoint here, so the absent
        cooling channel is the only thing that can leave the target unknown: a
        read that went ahead without one would find a value and store it.
        """
        bt.cooler_entity_id = None
        bt.hass.states.get.return_value = _make_cooler_state({ATTR_TEMPERATURE: 24.0})

        await _run_startup(bt, restored_target=21.0)

        assert bt.cool_target_temperature is None
        bt._seed_cool_target.assert_not_called()

    @pytest.mark.asyncio
    async def test_unreadable_step_is_logged_against_this_read(self, bt, caplog):
        """The read names itself when the cooler's step cannot be converted.

        The second startup read, at the cooler's listener registration, resolves
        the step through the same helper. Naming this one after the method it
        runs in is what keeps an entry the two could both have produced
        attributable to one of them.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 24.0, "target_temp_step": "unavailable"}
                )
            },
        )

        caplog.set_level(logging.DEBUG)
        await _run_startup(bt, restored_target=21.0)

        assert "Could not convert 'unavailable' to float in startup()" in caplog.text
        assert bt.cool_target_temperature == 24.0

    @pytest.mark.asyncio
    async def test_unreadable_setpoint_is_logged_against_this_read(self, bt, caplog):
        """The read names itself when the cooler's setpoint cannot be converted.

        The step and the setpoint are resolved through two separate helpers,
        and this read hands its own name to both of them, so whichever of the
        two attributes a cooler publishes unreadably is reported against the
        read that asked for it.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: "n/a"})})

        caplog.set_level(logging.DEBUG)
        await _run_startup(bt, restored_target=21.0)

        assert "Could not convert 'n/a' to float in startup()" in caplog.text
        assert bt.cool_target_temperature is None


# ---------------------------------------------------------------------------
# 6. TRV attribute initialization (_initialize_trvs)
# ---------------------------------------------------------------------------


class TestInitializeTrvCurrentTemperature:
    """Startup must not fabricate a TRV-internal temperature.

    A seeded value would feed SENSOR_FALLBACK as if it were live and
    keep the fail-soft ladder's HOLD rung unreachable, and a falsy-or
    fallback would swallow a real reading of 0.0.
    """

    def _trv_only_bt(self, bt, attrs, unit="°C"):
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        bt.hass.config.units.temperature_unit = unit
        bt.hass.states.get.return_value = _make_trv_state(attrs=attrs)
        return bt

    async def _run(self, bt):
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.climate.control_trv",
                AsyncMock(return_value=True),
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

    @pytest.mark.asyncio
    async def test_missing_reading_stays_none(self, bt):
        """No reading at startup leaves the field unset."""
        bt = self._trv_only_bt(bt, {"current_temperature": None})
        await self._run(bt)
        assert bt.real_trvs[TRV_ID].current_temperature is None

    @pytest.mark.asyncio
    async def test_zero_reading_is_kept(self, bt):
        """A legitimate 0.0° reading is a reading, not a missing value."""
        bt = self._trv_only_bt(bt, {"current_temperature": 0.0})
        await self._run(bt)
        assert bt.real_trvs[TRV_ID].current_temperature == 0.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marker_temperature", [126.5, 127.0])
    async def test_implausible_startup_reading_is_dropped(self, bt, marker_temperature):
        """AVM marker values must not seed the cache for the first control cycle."""
        bt = self._trv_only_bt(bt, {"current_temperature": marker_temperature})
        await self._run(bt)
        assert bt.real_trvs[TRV_ID].current_temperature is None


class TestInitializeTrvEchoSetpoints:
    """Startup takes the device's own setpoint as the one it may echo."""

    def _trv_only_bt(self, bt, attrs):
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        bt.hass.config.units.temperature_unit = "°C"
        bt.hass.states.get.return_value = _make_trv_state(attrs=attrs)
        return bt

    async def _run(self, bt):
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.climate.control_trv",
                AsyncMock(return_value=True),
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

    @pytest.mark.asyncio
    async def test_the_setpoint_the_device_holds_at_startup_may_echo(self, bt):
        """The device's own setpoint is the one value a report may carry."""
        bt = self._trv_only_bt(bt, {ATTR_TEMPERATURE: 20.0})
        await self._run(bt)
        assert bt.real_trvs[TRV_ID].commanded_setpoint == 20.0
        assert bt.real_trvs[TRV_ID].confirmed_setpoint == 20.0
        assert bt.real_trvs[TRV_ID].echo_setpoint_values() == []

    @pytest.mark.asyncio
    async def test_no_setpoint_at_startup_leaves_nothing_to_echo(self, bt):
        """A device publishing no setpoint gives startup nothing to remember."""
        bt = self._trv_only_bt(bt, {ATTR_TEMPERATURE: None})
        await self._run(bt)
        assert bt.real_trvs[TRV_ID].commanded_setpoint is None
        assert bt.real_trvs[TRV_ID].echo_setpoint_values() == []


class TestInitializeTrvRangeFallback:
    """A device that publishes no range is given 5 to 30 °C, on any system.

    The fallback is Better Thermostat's own range, stated in the Celsius it
    computes in. It stands in for a value the device never published, so no
    unit the device might have published in applies to it.
    """

    def _trv_only_bt(self, bt, unit, state):
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        bt.hass.config.units.temperature_unit = unit
        bt.hass.states.get.return_value = state
        return bt

    async def _run(self, bt):
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.climate.control_trv",
                AsyncMock(return_value=True),
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "unit",
        [
            pytest.param(UnitOfTemperature.CELSIUS, id="celsius"),
            pytest.param(UnitOfTemperature.FAHRENHEIT, id="fahrenheit"),
        ],
    )
    @pytest.mark.parametrize(
        "published",
        [
            pytest.param(State(TRV_ID, "heat", {}), id="no_range_attributes"),
            pytest.param(None, id="no_state"),
        ],
    )
    async def test_a_device_without_a_range_gets_5_to_30_celsius(
        self, bt, unit, published
    ):
        """The range fallback is 5 to 30 °C whatever the system unit."""
        bt = self._trv_only_bt(bt, unit, published)
        await self._run(bt)
        trv = bt.real_trvs[TRV_ID]
        assert (trv.min_temp, trv.max_temp) == (5.0, 30.0)


class TestInitializeTrvCalibrationFallback:
    """The offset read's gaps are filled without overwriting its answers.

    A TRV that carries its own offset has startup read that offset and the
    window the device accepts, and every offset the control loop later
    writes is rounded to the step and clamped into that window. What the
    read leaves unset the fallback fills — the offset at 0, the step at
    0.5 — and what it did deliver it keeps, so a device that answered part
    of the way is not reset to a value it never declared. A read that fails
    outright ends the same way, and startup carries on to the rest of the
    TRV's attributes.
    """

    def _offset_trv_bt(self, bt):
        """Wire the thermostat to one TRV that carries its own offset."""
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID, calibration=LOCAL_CALIBRATION)
        }
        bt.hass.states.get.return_value = _make_trv_state()
        # The fallback is what these tests read back off the TRV, so it runs
        # for real while the rest of the instance stays a stand-in.
        bt._set_trv_calibration_defaults.side_effect = lambda trv: (
            BetterThermostat._set_trv_calibration_defaults(bt, trv)
        )
        return bt

    async def _run(self, bt, failure):
        """Initialize the TRV against an offset read that raises."""
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset",
                autospec=True,
                side_effect=failure,
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

    async def _run_bounds_failure(self, bt, calibration_offset, failure):
        """Initialize the TRV against a read that raises after the offset."""
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset",
                autospec=True,
                return_value=calibration_offset,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_min_calibration_offset",
                autospec=True,
                side_effect=failure,
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

    async def _run_complete_read(self, bt, calibration_offset, minimum, maximum, step):
        """Initialize the TRV against a read that answers every question."""
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset",
                autospec=True,
                return_value=calibration_offset,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_min_calibration_offset",
                autospec=True,
                return_value=minimum,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_max_calibration_offset",
                autospec=True,
                return_value=maximum,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset_step",
                autospec=True,
                return_value=step,
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

    @pytest.mark.asyncio
    async def test_offset_read_that_times_out_leaves_the_offset_at_zero(
        self, bt, caplog
    ):
        """A device that does not answer leaves the offset where it started.

        The startup has to reach a defined calibration one way or another:
        carrying an unanswered read forward as an offset would apply a
        correction the device was never asked about.
        """
        bt = self._offset_trv_bt(bt)
        caplog.set_level(logging.WARNING)

        await self._run(bt, TimeoutError())

        assert bt.real_trvs[TRV_ID].last_calibration == 0
        assert f"Timeout getting offsets for TRV {TRV_ID}" in caplog.text

    @pytest.mark.asyncio
    async def test_offset_read_that_fails_leaves_the_offset_at_zero(self, bt, caplog):
        """A read the device refuses lands the same offset as a timeout."""
        bt = self._offset_trv_bt(bt)
        caplog.set_level(logging.WARNING)

        await self._run(bt, HomeAssistantError("device did not answer"))

        assert bt.real_trvs[TRV_ID].last_calibration == 0
        assert f"Error getting offsets for TRV {TRV_ID}: device did not answer" in (
            caplog.text
        )

    @pytest.mark.asyncio
    async def test_a_read_that_fails_after_the_offset_keeps_that_offset(
        self, bt, caplog
    ):
        """An offset the device did deliver survives the same failure.

        The bounds the device accepts are read inside the same budget as the
        offset, so a failure there lands on the same fallback. The offset is
        no longer a gap by then, and filling it would discard a live reading
        the first control cycle needs to recognise the device as converged.
        """
        bt = self._offset_trv_bt(bt)
        caplog.set_level(logging.WARNING)

        await self._run_bounds_failure(
            bt, 1.5, HomeAssistantError("device did not answer")
        )

        assert f"Error getting offsets for TRV {TRV_ID}" in caplog.text
        assert bt.real_trvs[TRV_ID].last_calibration == 1.5

    @pytest.mark.asyncio
    async def test_a_missing_step_is_filled_without_touching_the_bounds(self, bt):
        """A device that declares no offset step is given one.

        An adapter answers with no step whenever the calibration entity it
        would read it from is absent, and the offset writer rounds every
        command to that step. The fallback supplies 0.5 for it, while the
        bounds the same read did deliver stay as the device declared them.
        """
        bt = self._offset_trv_bt(bt)

        await self._run_complete_read(bt, 1.5, -6.0, 6.0, None)

        trv = bt.real_trvs[TRV_ID]
        assert trv.local_calibration_step == 0.5
        assert trv.last_calibration == 1.5
        assert trv.min_local_calibration == -6.0
        assert trv.max_local_calibration == 6.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("quirks", "warned"),
        [(IGNORED_OFFSET_QUIRK, True), (default_quirk, False)],
        ids=["offset_ignored", "offset_applied"],
    )
    async def test_an_offset_calibration_on_a_head_that_ignores_it_is_reported(
        self, bt, caplog, quirks, warned
    ):
        """An entry calibrating by offset a head that ignores it names the fix."""
        bt = self._offset_trv_bt(bt)
        bt.real_trvs[TRV_ID].model = "20480"
        bt.real_trvs[TRV_ID].model_quirks = quirks
        caplog.set_level(logging.WARNING)

        await self._run_complete_read(bt, 0.0, -12.7, 12.7, 0.1)

        assert (
            f"TRV {TRV_ID} (model 20480) ignores its calibration offset" in caplog.text
        ) is warned

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure", [TimeoutError(), HomeAssistantError("device did not answer")]
    )
    async def test_a_failed_offset_read_still_reads_the_trv_attributes(
        self, bt, failure
    ):
        """The failure stays inside the offset read; startup carries on."""
        bt = self._offset_trv_bt(bt)

        await self._run(bt, failure)

        assert bt.real_trvs[TRV_ID].max_temp == 30.0
        assert bt.real_trvs[TRV_ID].current_temperature == 20.0


_OFFSET_READS = (
    "get_calibration_offset",
    "get_min_calibration_offset",
    "get_max_calibration_offset",
    "get_calibration_offset_step",
)


class TestInitializeTrvReadsOffsetsOnlyForOffsetTrvs:
    """Startup reads the device's offset only where BT calibrates through it.

    A TRV calibrated through its setpoint or its valve, or configured for
    no calibration, gets no offset written, so its offset and the bounds
    around it are not read; it starts from the neutral defaults.
    """

    async def _run(self, bt, calibration):
        """Initialize one TRV of ``calibration`` and return the offset reads.

        The TRV carries a calibration entity, so what decides the reads is
        the calibration type alone.
        """
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                calibration=calibration,
                local_temperature_calibration_entity="number.trv_offset",
            )
        }
        bt.hass.states.get.return_value = _make_trv_state()
        bt._set_trv_calibration_defaults.side_effect = lambda trv: (
            BetterThermostat._set_trv_calibration_defaults(bt, trv)
        )
        reads = {
            name: AsyncMock(return_value=answer)
            for name, answer in zip(_OFFSET_READS, (1.5, -5.0, 5.0, 0.1), strict=True)
        }
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.calibration.calibration_entity_disabled",
                return_value=False,
            ),
            patch.multiple("custom_components.better_thermostat.climate", **reads),
        ):
            await BetterThermostat._initialize_trvs(bt)
        return reads

    @pytest.mark.parametrize(
        "calibration",
        [
            CalibrationOutput.TARGET_TEMP_BASED,
            CalibrationOutput.DIRECT_VALVE_BASED,
            None,
        ],
    )
    @pytest.mark.asyncio
    async def test_a_trv_without_offset_calibration_reads_no_offset(
        self, bt, calibration
    ):
        """No offset read reaches the adapter; the defaults stand."""
        reads = await self._run(bt, calibration)

        for read in reads.values():
            read.assert_not_awaited()
        trv = bt.real_trvs[TRV_ID]
        assert (
            trv.last_calibration,
            trv.min_local_calibration,
            trv.max_local_calibration,
            trv.local_calibration_step,
        ) == (0, -7, 7, 0.5)

    @pytest.mark.parametrize(
        "calibration",
        [LOCAL_CALIBRATION, CalibrationOutput.HYBRID],
        ids=["offset", "hybrid"],
    )
    @pytest.mark.asyncio
    async def test_an_offset_trv_reads_its_offset_and_bounds(self, bt, calibration):
        """An offset or hybrid TRV with a calibration entity takes what it reports."""
        reads = await self._run(bt, calibration)

        for read in reads.values():
            read.assert_awaited_once_with(bt, TRV_ID)
        trv = bt.real_trvs[TRV_ID]
        assert (
            trv.last_calibration,
            trv.min_local_calibration,
            trv.max_local_calibration,
            trv.local_calibration_step,
        ) == (1.5, -5.0, 5.0, 0.1)

    @pytest.mark.asyncio
    async def test_hybrid_without_an_offset_channel_keeps_the_defaults(self, bt):
        """Hybrid with nothing to write an offset to does not read one."""
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                calibration=CalibrationOutput.HYBRID,
                local_temperature_calibration_entity=None,
            )
        }
        bt.hass.states.get.return_value = _make_trv_state()
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.calibration.calibration_entity_disabled",
                return_value=False,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset",
                autospec=True,
                return_value=1.5,
            ) as reading,
        ):
            await BetterThermostat._initialize_trvs(bt)

        reading.assert_not_awaited()
        trv = bt.real_trvs[TRV_ID]
        assert (
            trv.min_local_calibration,
            trv.max_local_calibration,
            trv.local_calibration_step,
        ) == (-7, 7, 0.5)

    @pytest.mark.asyncio
    async def test_hybrid_with_an_unavailable_offset_keeps_the_defaults(self, bt):
        """Hybrid with an offset entity that is not live does not read one."""
        offset_entity = "number.trv_offset"
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                calibration=CalibrationOutput.HYBRID,
                local_temperature_calibration_entity=offset_entity,
            )
        }

        def _states(entity_id):
            if entity_id == offset_entity:
                return State(offset_entity, STATE_UNAVAILABLE)
            return _make_trv_state()

        bt.hass.states.get.side_effect = _states
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.calibration.calibration_entity_disabled",
                return_value=False,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset",
                autospec=True,
                return_value=1.5,
            ) as reading,
        ):
            await BetterThermostat._initialize_trvs(bt)

        reading.assert_not_awaited()
        trv = bt.real_trvs[TRV_ID]
        assert (
            trv.min_local_calibration,
            trv.max_local_calibration,
            trv.local_calibration_step,
        ) == (-7, 7, 0.5)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [TimeoutError(), HomeAssistantError("device did not answer")],
        ids=["timeout", "error"],
    )
    async def test_a_failed_hybrid_offset_read_leaves_the_metadata_unloaded(
        self, bt, failure
    ):
        """A failed Hybrid startup read must not split against the ±7 defaults."""
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                calibration=CalibrationOutput.HYBRID,
                local_temperature_calibration_entity="number.trv_offset",
            )
        }
        bt.hass.states.get.return_value = _make_trv_state()
        bt._set_trv_calibration_defaults.side_effect = lambda trv: (
            BetterThermostat._set_trv_calibration_defaults(bt, trv)
        )
        with (
            patch("custom_components.better_thermostat.climate.init", autospec=True),
            patch(
                "custom_components.better_thermostat.climate.initial_tweak",
                autospec=True,
            ),
            patch(
                "custom_components.better_thermostat.calibration.calibration_entity_disabled",
                return_value=False,
            ),
            patch(
                "custom_components.better_thermostat.climate.get_calibration_offset",
                autospec=True,
                side_effect=failure,
            ),
        ):
            await BetterThermostat._initialize_trvs(bt)

        trv = bt.real_trvs[TRV_ID]
        assert trv.offset_metadata_loaded is False
        assert (
            trv.min_local_calibration,
            trv.max_local_calibration,
            trv.local_calibration_step,
        ) == (-7, 7, 0.5)


# ---------------------------------------------------------------------------
# 7. _restore_state
# ---------------------------------------------------------------------------


class TestRestoreState:
    """Tests for _restore_state."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("ema_name", "slope_name"),
        [
            pytest.param(
                "room_temperature_filtered",
                "temperature_slope_kelvin_per_min",
                id="current",
            ),
            pytest.param("external_temp_ema", "temp_slope_K_min", id="written_by_1_9"),
        ],
    )
    async def test_a_restored_filter_does_not_replace_the_seeded_one(
        self, bt, ema_name, slope_name
    ):
        """The filtered reading and slope a state carries are not taken over.

        A state attribute carries no time, so the filter it holds may be
        hours old. Startup seeds the filter from the live reading before the
        state is restored, and the seed stands under either attribute name.
        """
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ema_name: "20.5",
            slope_name: "0.0012",
            ATTR_TEMPERATURE: 21.0,
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()
        bt.room_temperature_ema = 18.25
        bt.room_temperature_filtered = 18.25
        bt.temperature_slope = None

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        assert bt.room_temperature_ema == 18.25
        assert bt.room_temperature_filtered == 18.25
        assert bt.temperature_slope is None

    @pytest.mark.parametrize(
        ("stored", "expected"),
        [
            pytest.param((0.012345, 0.001234), (0.012345, 0.001234), id="store"),
            pytest.param((None, None), (0.0123, 0.00123), id="attributes"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_store_keeps_the_learned_rates_at_full_precision(
        self, bt, stored, expected
    ):
        """The rates the store holds win over the rounded state attributes.

        The attributes publish the rates rounded for display; they fill in
        only for an entry whose store carries none yet.
        """
        old = State(
            "climate.bt_test",
            "heat",
            {
                ATTR_STATE_HEATING_POWER: 0.0123,
                ATTR_STATE_HEAT_LOSS: 0.00123,
                ATTR_TEMPERATURE: 21.0,
            },
        )
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()
        bt.state_mgr = MagicMock()
        bt.state_mgr.clamped_thermal.return_value = ThermalStats(*stored)
        bt.heating_power, bt.heat_loss_rate = stored

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert (bt.heating_power, bt.heat_loss_rate) == expected

    @pytest.mark.asyncio
    async def test_target_clamped_to_minimum(self, bt):
        """A restored target below the minimum comes back as the minimum."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 2.0}  # below min
        bt._saved_state = old
        bt.bt_min_temp = 5.0
        bt.bt_max_temp = 30.0
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_target_temperature == 5.0

    @pytest.mark.asyncio
    async def test_target_clamped_to_maximum(self, bt):
        """A restored target above the maximum comes back as the maximum."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 35.0}  # above max
        bt._saved_state = old
        bt.bt_min_temp = 5.0
        bt.bt_max_temp = 30.0
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_target_temperature == 30.0

    @pytest.mark.asyncio
    async def test_restores_preset_mode(self, bt):
        """Test Restores preset mode."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 22.0, "preset_mode": "comfort"}
        bt._saved_state = old
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        assert bt.preset_mgr.mode == "comfort"

    @pytest.mark.asyncio
    async def test_restores_preset_cool_temperature_mapping(self, bt):
        """Restore user-customized cooling preset temperatures from state."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 22.0,
            ATTR_STATE_PRESET_COOL_TEMPERATURES: json.dumps(
                {"comfort": 25.5, "eco": "26.0", "unknown": 10.0}
            ),
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}
        bt._preset_cool_temperatures = {"comfort": 24.0, "eco": 27.0}

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt._preset_cool_temperatures == {"comfort": 25.5, "eco": 26.0}

    @pytest.mark.asyncio
    async def test_a_state_written_by_1_9_restores_the_presets(self, bt):
        """Only the deprecated bt_-prefixed names present: the presets come back."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 22.0,
            "preset_mode": "comfort",
            "bt_preset_cool_temperature": 24.5,
            "bt_preset_cool_temperatures": json.dumps({"comfort": 25.5}),
            "bt_preset_heat_temperatures": json.dumps({"comfort": 21.5}),
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}
        bt._preset_cool_temperatures = {"comfort": 24.0, "eco": 27.0}

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt._preset_cool_temperature == 24.5
        assert bt._preset_cool_temperatures["comfort"] == 25.5
        assert bt.preset_mgr.temperatures["comfort"] == 21.5

    @pytest.mark.asyncio
    async def test_the_current_preset_name_wins_over_the_deprecated_one(self, bt):
        """Both names present: the value under the current name is restored."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 22.0,
            ATTR_STATE_PRESET_HEAT_TEMPERATURES: json.dumps({"comfort": 21.5}),
            "bt_preset_heat_temperatures": json.dumps({"comfort": 19.0}),
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.preset_mgr.temperatures["comfort"] == 21.5

    @pytest.mark.asyncio
    async def test_restored_preset_applies_persisted_cool_target(self, bt):
        """A restored preset applies its persisted cool target, not the default."""
        bt.cooler_entity_id = COOLER_ID
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 24.0, "eco": 27.0}
        bt._preset_cool_temperature = None
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 22.0,
            "preset_mode": "comfort",
            ATTR_STATE_PRESET_COOL_TEMPERATURES: json.dumps({"comfort": 25.5}),
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt._preset_cool_temperatures["comfort"] == 25.5
        assert bt.cool_target_temperature == 25.5

    @pytest.mark.asyncio
    async def test_a_preset_no_longer_offered_hands_back_both_targets(self, bt):
        """A saved preset that is gone leaves the room on the targets before it.

        Away replaced a 21 °C heating and a 25 °C cooling target. With away
        no longer offered the thermostat comes back without a preset, on
        those two targets, and keeps none of them to hand back later.
        """
        bt.cooler_entity_id = COOLER_ID
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 24.0, "eco": 27.0}
        bt._preset_cool_temperature = None
        bt.preset_mgr.enabled_presets = ["comfort", "eco"]
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}
        old = State(
            "climate.bt_test",
            "heat_cool",
            {
                ATTR_TARGET_TEMP_LOW: 16.0,
                ATTR_TARGET_TEMP_HIGH: 28.0,
                "preset_mode": "away",
                ATTR_STATE_PRESET_TEMPERATURE: 21.0,
                ATTR_STATE_PRESET_COOL_TEMPERATURE: 25.0,
            },
        )
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.preset_mgr.mode == "none"
        assert bt.heat_target_temperature == 21.0
        assert bt.cool_target_temperature == 25.0
        assert bt.preset_mgr.saved_temperature is None
        assert bt._preset_cool_temperature is None

    @pytest.mark.asyncio
    async def test_a_restored_preset_off_the_step_applies_the_targets_it_applied_before(
        self, bt
    ):
        """A preset stored between two steps comes back as the targets it applied.

        Comfort heats to the 72 °F a user typed, 22.22 °C, and cools to
        77.5 °F, 25.28 °C. Selecting it puts both on the configured 0.5 °C
        step, 22 °C and 25.5 °C. After a restart the restored preset applies
        those same two targets, not the stored values beneath them.
        """
        bt.cooler_entity_id = COOLER_ID
        bt._configured_temperature_step = 0.5
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 25.28, "eco": 27.0}
        bt._preset_cool_temperature = None
        bt.preset_mgr.temperatures = {"none": 20.0, "comfort": 22.222, "eco": 18.0}
        bt.control_queue_task = asyncio.Queue(maxsize=1)

        await BetterThermostat.async_set_preset_mode(bt, "comfort")
        selected = (bt.heat_target_temperature, bt.cool_target_temperature)

        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: selected[0],
            "preset_mode": "comfort",
            ATTR_STATE_PRESET_HEAT_TEMPERATURES: json.dumps(
                {"none": 20.0, "comfort": 22.222, "eco": 18.0}
            ),
            ATTR_STATE_PRESET_COOL_TEMPERATURES: json.dumps({"comfort": 25.28}),
        }
        bt._saved_state = old
        bt.heat_target_temperature = DEFAULT_TARGET_TEMP
        bt.cool_target_temperature = None

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert selected == (22.0, 25.5)
        assert (bt.heat_target_temperature, bt.cool_target_temperature) == selected
        assert bt.preset_mgr.mode == "comfort"

    @pytest.mark.asyncio
    async def test_a_restored_cooling_preset_is_held_to_the_cooling_range(self, bt):
        """A restored cooling preset above the heads' maximum is not cut to it.

        The heads span 5 to 30 °C and the cooler 16 to 35 °C. Comfort cools to
        33 °C, which the cooler holds, so the restored preset applies 33 °C.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.cool_min_temperature = 16.0
        bt.cool_max_temperature = 35.0
        bt._preset_cool_temperatures = {"comfort": 33.0}
        bt._preset_cool_temperature = None
        bt.control_queue_task = asyncio.Queue(maxsize=1)

        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 22.0,
            "preset_mode": "comfort",
            ATTR_STATE_PRESET_HEAT_TEMPERATURES: json.dumps(
                {"none": 20.0, "comfort": 22.0, "eco": 18.0}
            ),
            ATTR_STATE_PRESET_COOL_TEMPERATURES: json.dumps({"comfort": 33.0}),
        }
        bt._saved_state = old
        bt.heat_target_temperature = DEFAULT_TARGET_TEMP
        bt.cool_target_temperature = None

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.preset_mgr.mode == "comfort"
        assert (bt.heat_target_temperature, bt.cool_target_temperature) == (22.0, 33.0)

    @pytest.mark.asyncio
    async def test_a_preset_below_a_bound_off_the_step_applies_one_target(self, bt):
        """A preset below the range applies the same target on every path.

        The range starts at 68.5 °F, 20.28 °C, between two steps of the
        configured 0.5 °C, and Eco is stored at 18 °C. Selecting Eco, setting
        the target it applied or Eco's stored 18 °C directly, as Eco's number
        does, and restoring Eco after a restart all land on 20.5 °C, the step
        nearest the bound inside the range, and Eco stays active throughout.
        """
        bt.bt_min_temp = 20.28
        bt._configured_temperature_step = 0.5
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.hvac_mode = HVACMode.HEAT
        bt.control_queue_task = asyncio.Queue()

        await BetterThermostat.async_set_preset_mode(bt, "eco")
        selected = bt.heat_target_temperature

        for requested in (selected, 18.0):
            await BetterThermostat.async_set_temperature(
                bt, **{ATTR_TEMPERATURE: requested}
            )
            assert bt.heat_target_temperature == selected
            assert bt.preset_mgr.mode == "eco"

        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: selected,
            "preset_mode": "eco",
            ATTR_STATE_PRESET_HEAT_TEMPERATURES: json.dumps(
                {"none": 20.0, "comfort": 22.0, "eco": 18.0}
            ),
        }
        bt._saved_state = old
        bt.heat_target_temperature = DEFAULT_TARGET_TEMP

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert selected == 20.5
        assert bt.heat_target_temperature == selected
        assert bt.preset_mgr.mode == "eco"

    def _cooling_bt(self, bt, minimum, maximum):
        """Configure *bt* with a cooling channel and a real ordering method."""
        bt.cooler_entity_id = COOLER_ID
        bt.bt_min_temp = minimum
        bt.bt_max_temp = maximum
        bt.bt_target_temperature_step = 0.5
        bt.hvac_mode = HVACMode.OFF
        bt._preset_cool_temperature = None
        bt._enforce_cool_above_heat = lambda **kwargs: (
            BetterThermostat._enforce_cool_above_heat(bt, **kwargs)
        )
        return bt

    @pytest.mark.asyncio
    async def test_restored_preset_pair_below_the_minimum_is_bounded_and_ordered(
        self, bt
    ):
        """A stored preset pair under the minimum is bounded, then ordered.

        A preset stored while the cooler was unavailable carries the pair the
        range in force then allowed. Re-injecting it verbatim publishes two
        targets the configured range does not contain, and the ordering is not
        revisited because Better Thermostat comes back OFF.
        """
        bt = self._cooling_bt(bt, 20.0, 30.0)
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 10.0, "eco": 27.0}
        bt.preset_mgr.temperatures = {"comfort": 9.0, "eco": 18.0}
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 9.0, "preset_mode": "comfort"}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 20.0
        assert bt.cool_target_temperature == 20.5
        assert bt.bt_min_temp <= bt.heat_target_temperature <= bt.bt_max_temp
        assert bt.bt_min_temp <= bt.cool_target_temperature <= bt.bt_max_temp
        assert bt.cool_target_temperature > bt.heat_target_temperature

    @pytest.mark.asyncio
    async def test_restored_preset_cool_target_above_the_maximum_is_bounded(self, bt):
        """A stored preset cooling target over the maximum comes back bounded.

        The ordering leaves it alone because it already clears the heating
        target, so the range bound is the only thing that holds it.
        """
        bt = self._cooling_bt(bt, 16.0, 26.0)
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 35.0, "eco": 27.0}
        bt.preset_mgr.temperatures = {"comfort": 20.0, "eco": 18.0}
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 20.0, "preset_mode": "comfort"}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 20.0
        assert bt.cool_target_temperature == 26.0
        assert bt.bt_min_temp <= bt.cool_target_temperature <= bt.bt_max_temp
        assert bt.cool_target_temperature > bt.heat_target_temperature

    @pytest.mark.asyncio
    async def test_restored_preset_heating_target_above_the_maximum_is_bounded(
        self, bt
    ):
        """A stored preset heating target over the maximum comes back bounded."""
        bt = self._cooling_bt(bt, 16.0, 26.0)
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 25.0, "eco": 27.0}
        bt.preset_mgr.temperatures = {"comfort": 31.0, "eco": 18.0}
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 31.0, "preset_mode": "comfort"}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 26.0
        assert bt.bt_min_temp <= bt.heat_target_temperature <= bt.bt_max_temp

    @pytest.mark.asyncio
    async def test_restored_preset_pair_is_not_ordered_without_a_cooler(self, bt):
        """Without a cooling channel there is no pair to order."""
        bt = self._cooling_bt(bt, 16.0, 26.0)
        bt.cooler_entity_id = None
        bt.cool_target_temperature = 18.0
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 25.0, "eco": 27.0}
        bt.preset_mgr.temperatures = {"comfort": 22.0, "eco": 18.0}
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 22.0, "preset_mode": "comfort"}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 22.0
        assert bt.cool_target_temperature == 18.0

    @pytest.mark.asyncio
    async def test_a_saved_range_restores_both_targets(self, bt):
        """A thermostat with a cooler comes back on the pair it published.

        Home Assistant writes `temperature` for an entity offering a single
        target and the two bounds of a range for one offering a range. A
        thermostat with a cooler offers the range, so those two bounds are the
        whole record of the pair the user set.
        """
        bt = self._cooling_bt(bt, 16.0, 30.0)
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 24.0, "eco": 27.0}
        bt.preset_mgr.temperatures = dict[str, float]()
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TARGET_TEMP_LOW: 20.0, ATTR_TARGET_TEMP_HIGH: 23.0}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 20.0
        assert bt.cool_target_temperature == 23.0

    @pytest.mark.asyncio
    async def test_a_saved_single_target_restores_without_a_cooling_target(self, bt):
        """A thermostat without a cooler reads the one key it published.

        The heating target of a single-target thermostat sits in
        `temperature`, and there is no cooling channel for a second one.
        """
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 22.5}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 22.5
        assert bt.cool_target_temperature is None

    @pytest.mark.asyncio
    async def test_a_restored_cooling_target_survives_the_cooler_read(self, bt):
        """The cooler's setpoint fills a cooling target that nothing else supplies.

        The read off the device runs after the restore and is what a cooling
        target comes from when the saved state holds none. A target the restore
        did supply is the user's own choice and stays.
        """
        bt = self._cooling_bt(bt, 16.0, 30.0)
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 24.0, "eco": 27.0}
        bt.preset_mgr.temperatures = dict[str, float]()
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 26.0})})
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TARGET_TEMP_LOW: 20.0, ATTR_TARGET_TEMP_HIGH: 23.0}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])
        seeded = BetterThermostat._seed_cool_target_from_cooler(bt, "startup()")

        assert seeded is False
        assert bt.cool_target_temperature == 23.0

    @pytest.mark.asyncio
    async def test_a_saved_range_below_the_minimum_is_bounded_and_ordered(self, bt):
        """A pair bounded onto one value is pushed apart again.

        Both targets are bounded into the configured range, so a pair saved
        under a wider one can land on the same value. The pair is published as
        a range and written to the devices from there, and two targets meeting
        would run the cooler against the heads.
        """
        bt = self._cooling_bt(bt, 20.0, 30.0)
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 24.0, "eco": 27.0}
        bt.preset_mgr.temperatures = dict[str, float]()
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TARGET_TEMP_LOW: 9.0, ATTR_TARGET_TEMP_HIGH: 10.0}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 20.0
        assert bt.cool_target_temperature == 20.5

    @pytest.mark.asyncio
    async def test_a_saved_fahrenheit_range_restores_as_celsius(self, bt):
        """A saved range is read in the unit Home Assistant wrote it in.

        Better Thermostat reports its own targets in Celsius, and Home
        Assistant converts an entity's targets into the system unit on the way
        into the state it saves. On a Fahrenheit installation the pair comes
        back as Fahrenheit, so reading it as Celsius would restore the room to
        a target the configured range has to bound away.
        """
        bt = self._cooling_bt(bt, 16.0, 30.0)
        bt.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        bt._preset_cool_temperatures = {"none": 24.0, "comfort": 24.0, "eco": 27.0}
        bt.preset_mgr.temperatures = dict[str, float]()
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TARGET_TEMP_LOW: 68.0, ATTR_TARGET_TEMP_HIGH: 73.4}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 20.0
        assert bt.cool_target_temperature == 23.0

    @pytest.mark.asyncio
    async def test_restores_heating_power_clamped(self, bt):
        """Test Restores heating power clamped."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 21.0,
            ATTR_STATE_HEATING_POWER: "999.0",  # way above max
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heating_power == MAX_HEATING_POWER

    @pytest.mark.asyncio
    async def test_no_old_state_uses_trv_defaults(self, bt):
        """Without a stored state the target is taken from the TRV's setpoint."""
        bt._saved_state = None
        bt.heat_target_temperature = DEFAULT_TARGET_TEMP

        states = [_make_trv_state(attrs={ATTR_TEMPERATURE: 20.0})]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_target_temperature == 20.0

    @pytest.mark.asyncio
    async def test_call_for_heat_not_restored(self, bt):
        """call_for_heat is an observation, not UI state.

        A stored False is ignored and the safe default (True) keeps
        ruling until the first live prediction.
        """
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 21.0, ATTR_STATE_CALL_FOR_HEAT: False}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()
        bt.call_for_heat = True

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        call_for_heat: bool = bt.call_for_heat
        assert call_for_heat is True

    @pytest.mark.asyncio
    async def test_restores_heat_loss_clamped(self, bt):
        """An out-of-range restored heat-loss rate is clamped to the max."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 21.0, ATTR_STATE_HEAT_LOSS: "5.0"}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [_make_trv_state()]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_loss_rate == MAX_HEAT_LOSS

    @pytest.mark.asyncio
    async def test_old_state_without_target_falls_back_to_trv_mean(self, bt):
        """An old state lacking a target temperature falls back to the TRV mean."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = dict[str, object]()  # no ATTR_TEMPERATURE
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [
            _make_trv_state(attrs={ATTR_TEMPERATURE: 20.0}),
            _make_trv_state(attrs={ATTR_TEMPERATURE: 24.0}),
        ]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_trv_mean_fallback_removes_the_offset_the_setpoints_carry(self, bt):
        """The TRV mean is not taken as the target when the offset shifted it."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {"target_offset": 1.0}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [
            _make_trv_state(attrs={ATTR_TEMPERATURE: 20.0}),
            _make_trv_state(attrs={ATTR_TEMPERATURE: 24.0}),
        ]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    async def test_trv_mean_without_a_saved_state_removes_the_restored_offset(self, bt):
        """With no saved state the offset restored so far is taken off the TRV mean."""
        bt._saved_state = None
        bt.target_offset = 1.0
        bt.preset_mgr.temperatures = dict[str, float]()

        await BetterThermostat._restore_state(
            bt, [_make_trv_state(attrs={ATTR_TEMPERATURE: 22.0})]
        )

        assert bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("devices_released", "released_trvs"),
        [(True, set()), (False, {TRV_ID})],
        ids=["devices_released", "trv_released"],
    )
    async def test_trv_mean_fallback_keeps_the_setpoint_of_a_released_device(
        self, bt, devices_released, released_trvs
    ):
        """A device BT sent no setpoint holds no offset, so none is taken off it."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {"target_offset": 1.0}
        bt._saved_state = old
        bt.devices_released = devices_released
        bt.released_trvs = released_trvs
        bt.preset_mgr.temperatures = dict[str, float]()

        await BetterThermostat._restore_state(
            bt, [_make_trv_state(attrs={ATTR_TEMPERATURE: 22.0})]
        )

        assert bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_restored_mode_is_parsed_to_enum(self, bt):
        """A valid restored state string becomes an HVACMode enum."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 21.0}
        bt._saved_state = old
        bt.bt_hvac_mode = None
        bt.preset_mgr.temperatures = dict[str, float]()

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        restored: HVACMode | None = bt.bt_hvac_mode
        assert restored is HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_unrecognised_mode_left_unset(self, bt):
        """An unrecognised restored state is not stored (stays None for validation)."""
        old = MagicMock()
        old.state = "not_a_mode"
        old.attributes = {ATTR_TEMPERATURE: 21.0}
        bt._saved_state = old
        bt.bt_hvac_mode = None
        bt.preset_mgr.temperatures = dict[str, float]()

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.bt_hvac_mode is None

    @pytest.mark.asyncio
    async def test_restored_main_mode_is_parsed_to_enum(self, bt):
        """A restored main mode becomes an HVACMode enum."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 21.0, ATTR_STATE_MAIN_MODE: "heat_cool"}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.last_main_hvac_mode is HVACMode.HEAT_COOL

    @pytest.mark.asyncio
    async def test_unrecognised_main_mode_is_not_restored(self, bt, caplog):
        """A restored main mode that is no HVAC mode is dropped and logged."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: 21.0, ATTR_STATE_MAIN_MODE: "warm"}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        with caplog.at_level(logging.WARNING):
            await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.last_main_hvac_mode is None
        assert "unrecognised main mode warm" in caplog.text


# ---------------------------------------------------------------------------
# 8. Initial TRV sync (_finalize_startup / _startup_control_trvs)
# ---------------------------------------------------------------------------


_CLIMATE = "custom_components.better_thermostat.climate"

_real_asyncio_sleep = asyncio.sleep


class _AdvancingClock:
    """An event-loop clock that a sleep moves forward instead of waiting.

    A retry ladder spends tens of seconds of backoff, and a deadline
    around it reads the loop's clock. Handing the loop this clock and this
    sleep lets both happen in test time: the sleep hands control back at
    once and charges its delay to the clock the deadline is measured on.
    """

    def __init__(self, loop):
        """Start at the loop's own reading with nothing charged to it yet."""
        self._loop_time = loop.time
        self._elapsed = 0.0

    def time(self) -> float:
        """The loop's reading plus everything the slept delays have charged."""
        return self._loop_time() + self._elapsed

    async def sleep(self, delay, result=None):
        """Charge the delay to the clock and hand control back at once."""
        if delay and delay > 0:
            self._elapsed += delay
        await _real_asyncio_sleep(0)
        return result


def _trv_refusing_every_write(attempts: list[str]):
    """A thermostat whose only TRV raises on every setpoint write."""
    trv = trv_record(
        entity_id=TRV_ID, target_temp_step=0.5, min_temp=5.0, max_temp=30.0
    )

    async def refuse(_self, entity_id, _temperature):
        """Record the attempt and fail it the way an unreachable TRV does."""
        attempts.append(entity_id)
        raise HomeAssistantError("TRV is not reachable")

    trv.adapter = MagicMock()
    trv.adapter.set_temperature = refuse

    thermostat = ThermostatStandIn()
    thermostat.device_name = "Test BT"
    thermostat.bt_target_temperature_step = None
    thermostat.real_trvs = {TRV_ID: trv}
    return thermostat


class TestStartupControlSync:
    """The initial device sync must run after the lifecycle gate opens."""

    @pytest.mark.asyncio
    async def test_finalize_startup_flips_lifecycle_before_initial_sync(self, bt):
        """The initial sync runs only after the lifecycle flip.

        While startup_running is True, decide() addresses no TRVs — a
        sync before the flip would silently write nothing.
        """
        bt.is_removed = False
        bt.all_entities = dict[str, None]()
        bt.all_trvs = None
        gate_states = []

        async def record_sync():
            gate_states.append(bt.kernel_state.lifecycle.startup_running)
            bt.is_removed = True

        bt._startup_control_trvs = record_sync
        with (
            patch(f"{_CLIMATE}.await_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.wait_for_ha_timer", AsyncMock()),
            patch(f"{_CLIMATE}.wait_for_change", AsyncMock(return_value=False)),
        ):
            await BetterThermostat._finalize_startup(bt)

        assert gate_states == [False]

    @pytest.mark.asyncio
    async def test_startup_control_trvs_controls_each_trv(self, bt):
        """Every configured TRV receives one initial control call."""
        bt.real_trvs = {TRV_ID: make_trv(TRV_ID), TRV_ID_2: make_trv(TRV_ID_2)}
        with patch(f"{_CLIMATE}.control_trv", AsyncMock(return_value=True)) as ctl:
            await BetterThermostat._startup_control_trvs(bt)

        assert [call.args[1] for call in ctl.call_args_list] == [TRV_ID, TRV_ID_2]

    @pytest.mark.asyncio
    async def test_startup_control_trvs_computes_one_cycle_for_all(self, bt):
        """All TRVs are synced from one observation and decision."""
        bt.real_trvs = {TRV_ID: make_trv(TRV_ID), TRV_ID_2: make_trv(TRV_ID_2)}
        cycle = object()
        with (
            patch(f"{_CLIMATE}.compute_control_cycle", return_value=cycle) as compute,
            patch(f"{_CLIMATE}.control_trv", AsyncMock(return_value=True)) as ctl,
        ):
            await BetterThermostat._startup_control_trvs(bt)

        compute.assert_called_once()
        assert [call.kwargs.get("cycle") for call in ctl.call_args_list] == [
            cycle,
            cycle,
        ]

    @pytest.mark.asyncio
    async def test_startup_control_trvs_survives_a_failing_trv(self, bt):
        """An error on one TRV must not stop the sync of the others."""
        bt.real_trvs = {TRV_ID: make_trv(TRV_ID), TRV_ID_2: make_trv(TRV_ID_2)}
        ctl = AsyncMock(side_effect=[RuntimeError("boom"), True])
        with patch(f"{_CLIMATE}.control_trv", ctl):
            await BetterThermostat._startup_control_trvs(bt)

        assert ctl.call_count == 2

    @pytest.mark.asyncio
    async def test_startup_control_trvs_lets_a_write_spend_its_retries(
        self, bt, caplog
    ):
        """A TRV that is out of reach gets every attempt the write ladder has.

        An unreachable device in the first seconds after a restart is what
        those retries exist for, so the startup budget has to outlast their
        backoff. The write runs against a clock this test advances, so the
        ladder's delays elapse for the budget without costing wall time.
        """
        bt.real_trvs = {TRV_ID: make_trv(TRV_ID)}
        loop = asyncio.get_running_loop()
        clock = _AdvancingClock(loop)
        attempts: list[str] = []
        writer = _trv_refusing_every_write(attempts)

        async def control_by_writing(_self, entity_id, cycle=None):
            """Stand in for the control call with the setpoint write alone.

            The retry ladder under test sits in the write, so the rest of a
            control cycle would only add work the budget is not about.
            """
            return await delegate_set_temperature(writer, entity_id, 21.0)

        with (
            patch.object(loop, "time", clock.time),
            patch("asyncio.sleep", clock.sleep),
            patch(f"{_CLIMATE}.compute_control_cycle", return_value=None),
            patch(f"{_CLIMATE}.control_trv", control_by_writing),
            caplog.at_level(logging.ERROR),
        ):
            await BetterThermostat._startup_control_trvs(bt)

        assert len(attempts) == 6
        assert "Timeout controlling TRV" not in caplog.text


async def _run_finalize_startup(bt):
    """Run _finalize_startup with its external hooks patched out."""
    bt.is_removed = False
    bt.all_trvs = None
    bt.entity_ids = [TRV_ID]
    bt._async_unsub_state_changed = None
    # Background jobs are handed to a mocked task factory that never awaits
    # them, so they hand out plain values instead of orphaned coroutines.
    bt._post_grace_recheck = MagicMock()
    bt._external_temperature_keepalive = MagicMock()
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    with (
        patch(f"{_CLIMATE}.await_critical_entities", AsyncMock()),
        patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
        patch(f"{_CLIMATE}.await_optional_sensors", AsyncMock()),
        patch(f"{_CLIMATE}.check_and_update_degraded_mode", AsyncMock()),
        patch(f"{_CLIMATE}.async_track_state_change_event", MagicMock()),
        patch(f"{_CLIMATE}.async_track_time_interval", MagicMock()),
        patch(f"{_CLIMATE}.async_track_time_change", MagicMock()),
        patch(f"{_CLIMATE}.wait_for_ha_timer", AsyncMock()),
        patch(f"{_CLIMATE}.wait_for_change", AsyncMock(return_value=False)),
    ):
        await BetterThermostat._finalize_startup(bt)


class TestStartupStopsOnceTheEntityIsGone:
    """A startup interrupted by removal must not go on setting the room up.

    Waiting for the optional sensors can run for the better part of a
    minute, and the entity can be removed inside that window. Everything
    after it belongs to a thermostat the user still has.
    """

    @pytest.mark.asyncio
    async def test_a_removal_during_the_sensor_wait_ends_the_startup(self, bt):
        """The degraded evaluation writes state, so it may not run after it.

        `await_optional_sensors` gives up on its own once the removal
        starts, and returns normally. Reading the removal only after the
        steps below it lets a torn-down entity publish a degraded mode and
        start a recheck that outlives the call.
        """

        async def removed_during_the_wait(_self) -> list[str]:
            _self.is_removed = True
            return []

        degraded = AsyncMock()
        bt.is_removed = False
        bt.all_trvs = None
        bt.entity_ids = [TRV_ID]
        bt._async_unsub_state_changed = None
        bt._post_grace_recheck = MagicMock()
        bt._external_temperature_keepalive = MagicMock()
        bt._spawn_owned = MagicMock()
        bt.control_queue_task = asyncio.Queue(maxsize=1)
        with (
            patch(f"{_CLIMATE}.await_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.await_optional_sensors", removed_during_the_wait),
            patch(f"{_CLIMATE}.check_and_update_degraded_mode", degraded),
            patch(f"{_CLIMATE}.async_track_state_change_event", MagicMock()),
            patch(f"{_CLIMATE}.async_track_time_interval", MagicMock()),
            patch(f"{_CLIMATE}.async_track_time_change", MagicMock()),
            patch(f"{_CLIMATE}.wait_for_ha_timer", AsyncMock()),
            patch(f"{_CLIMATE}.wait_for_change", AsyncMock(return_value=False)),
        ):
            await BetterThermostat._finalize_startup(bt)

        degraded.assert_not_awaited()
        # The critical-entity recheck is started before the wait; only the
        # degraded one belongs to the steps this guard now covers.
        started = [
            call.kwargs.get("name", "") for call in bt._spawn_owned.call_args_list
        ]
        assert not any("post_grace_degraded" in name for name in started)


class TestCoolerTargetReadAtListenerRegistration:
    """The cool target is re-read once the cooler subscription is live.

    A cooler that joins Home Assistant after the startup seed and then never
    changes state again produces no event, so the registration of its listener
    is the last point at which its setpoint can still be read.
    An unknown cool target holds the cooler off on every control cycle.
    """

    @pytest.mark.asyncio
    async def test_cooler_online_by_now_seeds_the_cool_target(self, bt):
        """The state the startup seed could not see is read here."""
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 24.0
        bt._seed_cool_target.assert_called_once()
        assert bt.control_queue_task.qsize() == 1

    @pytest.mark.asyncio
    async def test_seed_while_off_requests_no_control_cycle(self, bt):
        """An off thermostat still needs the field, but no cycle to use it.

        A cycle would command the cooler off whatever the target says, and
        switching the thermostat back on requests a cycle of its own.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.OFF
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 24.0
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("minimum", "maximum", "raw", "bounded"),
        [(5.0, 30.0, 31.0, 30.0), (22.0, 30.0, 20.0, 22.0)],
    )
    async def test_setpoint_outside_the_range_is_clamped_and_reported(
        self, bt, caplog, minimum, maximum, raw, bounded
    ):
        """A cooler absent from the range derivation can report outside it.

        The temperature range comes from the devices that were reachable, and an
        offline cooler contributed no bounds of its own, so the setpoint it
        reports once it joins can sit on either side of the advertised range.
        Storing it unclamped would put the published target outside the range
        and write a value the cooler may reject.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_min_temp = minimum
        bt.bt_max_temp = maximum
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: raw})})

        caplog.set_level(logging.WARNING)
        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == bounded
        assert (
            f"reported setpoint {raw} outside of range while the cool target is "
            f"unknown, taking {bounded} as the cool target" in caplog.text
        )

    @pytest.mark.asyncio
    async def test_setpoint_colliding_with_the_heat_target_is_lifted(self, bt):
        """The observed value yields, the restored heating target stays.

        A setpoint read off the device carries no user intent, so a collision
        between the two targets of the published range is resolved on the
        cooling side.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.heat_target_temperature = 21.0
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 19.0})})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 21.5
        assert bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    async def test_setpoint_is_ordered_while_the_thermostat_is_off(self, bt):
        """An off thermostat orders the pair the moment the value is stored.

        Switching it on does not revisit the two targets, so a seed left
        unordered here would be the pair the first cooling cycle works with.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.OFF
        bt.heat_target_temperature = 21.0
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 16.0})})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 21.5
        assert bt.heat_target_temperature == 21.0

    @pytest.mark.asyncio
    async def test_cooler_reporting_off_seeds_the_preset_cool_temperature(self, bt):
        """An air conditioner at rest seeds the preset's cooling temperature.

        Off is where an idle cooler sits and the only state a cooler that never
        switches on will ever publish, so the cool target has to be filled while
        the cooler is off. The setpoint an off cooler reports is whatever its
        integration shows for that state, Tado's 5 °C placeholder for one, so
        the preset's cooling temperature is taken instead of it.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        bt._preset_cool_temperatures = {"none": 24.0}
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 5.0}, state=HVACMode.OFF
                )
            },
        )

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 24.0
        bt._seed_cool_target.assert_not_called()
        assert bt.control_queue_task.qsize() == 1

    @pytest.mark.parametrize("mode", [HVACMode.HEAT, HVACMode.DRY, HVACMode.FAN_ONLY])
    @pytest.mark.asyncio
    async def test_cooler_outside_the_cooling_modes_seeds_the_preset(self, bt, mode):
        """A cooler in another mode reports that mode's setpoint, not a cooling one."""
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        bt._preset_cool_temperatures = {"none": 24.0}
        _install_states(
            bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 26.0}, state=mode)}
        )

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 24.0
        bt._seed_cool_target.assert_not_called()

    @pytest.mark.parametrize("mode", [HVACMode.COOL, HVACMode.HEAT_COOL])
    @pytest.mark.asyncio
    async def test_cooler_in_a_cooling_mode_seeds_its_setpoint(self, bt, mode):
        """A cooler in a cooling mode reports the cooling setpoint it holds."""
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        bt._preset_cool_temperatures = {"none": 24.0}
        _install_states(
            bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 26.0}, state=mode)}
        )

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 26.0
        bt._seed_cool_target.assert_called_once()

    @pytest.mark.asyncio
    async def test_unavailable_cooler_leaves_the_cool_target_unknown(self, bt):
        """Attributes an unavailable cooler carries are not a reading.

        The state tells whether the device can be reached, and attributes can
        survive alongside an unavailable one. Seeding from them would store a
        value no reachable device stands behind, while the listener registered
        just above delivers the real one as soon as the cooler returns.
        """
        bt.cooler_entity_id = COOLER_ID
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 24.0}, state=STATE_UNAVAILABLE
                )
            },
        )

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature is None
        bt._seed_cool_target.assert_not_called()
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    async def test_unknown_cooler_leaves_the_cool_target_unknown(self, bt):
        """A cooler that has joined without reporting yet has nothing to offer.

        An entity registered but not yet updated holds the unknown state, and
        an attribute standing next to it is no value the device has confirmed.
        """
        bt.cooler_entity_id = COOLER_ID
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 24.0}, state=STATE_UNKNOWN
                )
            },
        )

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature is None
        bt._seed_cool_target.assert_not_called()
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    async def test_cooler_without_a_state_leaves_the_cool_target_unknown(self, bt):
        """An entity that does not exist yet returns no state at all."""
        bt.cooler_entity_id = COOLER_ID
        _install_states(bt, {})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature is None
        bt._seed_cool_target.assert_not_called()
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    async def test_cooler_publishing_no_setpoint_requests_no_cycle(self, bt):
        """An available cooler may still carry no setpoint in its attributes."""
        bt.cooler_entity_id = COOLER_ID
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: None})})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature is None
        bt._seed_cool_target.assert_not_called()
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    async def test_known_cool_target_is_not_re_read(self, bt):
        """A target the startup seed or a restore already filled is not re-read.

        The device is asked again only for a target that is still unknown, so a
        cooler that has moved on since the startup seed cannot overwrite a value
        Better Thermostat already holds.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.cool_target_temperature = 26.0
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        await _run_finalize_startup(bt)

        assert bt.cool_target_temperature == 26.0
        bt._seed_cool_target.assert_not_called()
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    async def test_fahrenheit_cooler_is_read_with_its_own_converted_step(self, bt):
        """The device's step reaches the adoption gate as a Celsius delta.

        A Fahrenheit cooler publishes its step as a °F delta, so the 2 °F grid
        it advertises is 1.11 °C wide, and the setpoint it reports is converted
        along with it.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        bt.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 75.0, "target_temp_step": 2.0}
                )
            },
        )
        spy = MagicMock(side_effect=resolve_inbound_setpoint)

        with patch(f"{_CLIMATE}.resolve_inbound_setpoint", spy):
            await _run_finalize_startup(bt)

        assert spy.call_args.kwargs["step"] == 1.1111
        assert bt.cool_target_temperature == 23.89

    @pytest.mark.asyncio
    async def test_unreadable_step_is_logged_against_this_read(self, bt, caplog):
        """The read names itself when the cooler's step cannot be converted.

        Three reads resolve a cooler's step through the same helper: the seed
        under startup(), this one, and the event handler. The caller each names
        is what tells a reader which of them produced the entry, so this one
        names the method it runs in rather than the startup around it.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        _install_states(
            bt,
            {
                COOLER_ID: _make_cooler_state(
                    {ATTR_TEMPERATURE: 24.0, "target_temp_step": "unavailable"}
                )
            },
        )

        caplog.set_level(logging.DEBUG)
        await _run_finalize_startup(bt)

        assert (
            "Could not convert 'unavailable' to float in _finalize_startup()"
            in caplog.text
        )
        assert bt.cool_target_temperature == 24.0

    @pytest.mark.asyncio
    async def test_unreadable_setpoint_is_logged_against_this_read(self, bt, caplog):
        """The read names itself when the cooler's setpoint cannot be converted.

        The step and the setpoint are resolved through two separate helpers,
        and this read hands its own name to both of them, so a setpoint this
        read cannot convert is not reported against the read under startup()
        that stumbles over the same attribute.
        """
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: "n/a"})})

        caplog.set_level(logging.DEBUG)
        await _run_finalize_startup(bt)

        assert "Could not convert 'n/a' to float in _finalize_startup()" in caplog.text
        assert bt.cool_target_temperature is None


class TestFinalizeStartupBatteryScan:
    """The battery scan covers every configured device.

    It reads ``all_entities``, so a device registered after the scan is
    never asked for a battery entity at all.
    """

    @staticmethod
    async def _scan(bt):
        """Run _finalize_startup and return the entity IDs the scan visited."""
        scanned: list[str] = []

        async def spy(_self, entity_id, _visited=None):
            scanned.append(entity_id)
            return f"sensor.{entity_id.split('.')[-1]}_battery"

        with patch(f"{_CLIMATE}.find_battery_entity", new=spy):
            await _run_finalize_startup(bt)
        return scanned

    @pytest.mark.asyncio
    async def test_scan_reaches_the_cooler(self, bt):
        """A configured cooler is asked for its battery entity."""
        bt.cooler_entity_id = COOLER_ID
        bt.devices_states = dict[str, dict[str, str | None]]()
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        scanned = await self._scan(bt)

        assert COOLER_ID in scanned
        assert bt.devices_states[COOLER_ID]["battery_id"] == "sensor.cooler_battery"

    @pytest.mark.asyncio
    async def test_scan_reaches_the_outdoor_sensor(self, bt):
        """A configured outdoor sensor is asked for its battery entity."""
        bt.cooler_entity_id = None
        bt.outdoor_sensor_entity_id = OUTDOOR_ID
        bt.flow_sensor_entity_id = None
        bt.devices_states = dict[str, dict[str, str | None]]()

        scanned = await self._scan(bt)

        assert OUTDOOR_ID in scanned
        assert (
            bt.devices_states[OUTDOOR_ID]["battery_id"] == "sensor.outdoor_temp_battery"
        )

    @pytest.mark.asyncio
    async def test_unconfigured_devices_are_not_scanned(self, bt):
        """Nothing is registered for a cooler or outdoor sensor that is absent."""
        bt.cooler_entity_id = None
        bt.outdoor_sensor_entity_id = None
        bt.flow_sensor_entity_id = None
        bt.devices_states = dict[str, dict[str, str | None]]()

        scanned = await self._scan(bt)

        assert scanned == []
        assert bt.all_entities == {}

    @pytest.mark.asyncio
    async def test_a_device_registered_twice_is_scanned_once(self, bt):
        """One sensor configured for two roles is asked for its battery once."""
        bt.cooler_entity_id = None
        bt.outdoor_sensor_entity_id = OUTDOOR_ID
        bt.flow_sensor_entity_id = None
        bt.all_entities = dict.fromkeys([OUTDOOR_ID])
        bt.devices_states = dict[str, BatteryReading]()

        scanned = await self._scan(bt)

        assert scanned == [OUTDOOR_ID]


# ---------------------------------------------------------------------------
# 9. _validate_hvac_mode
# ---------------------------------------------------------------------------


def _two_heads():
    """Both TRVs the mode tests name, registered as heads of the room.

    Only a state whose entity is among the room's heads speaks for it, so a
    second head has to exist for a two-state case to say anything.
    """
    return {
        entity_id: trv_record(entity_id=entity_id, calibration=None)
        for entity_id in (TRV_ID, TRV_ID_2)
    }


class TestValidateHvacMode:
    """Tests for _validate_hvac_mode."""

    def test_already_set_stays(self, bt):
        """Test Already set stays."""
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.humidity_sensor_entity_id = None
        states = [_make_trv_state(state="heat")]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.HEAT

    def test_none_mode_all_off_sets_off(self, bt):
        """Test None mode all off sets off."""
        bt.bt_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        states = [_make_trv_state(state="off")]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.OFF

    def test_none_mode_every_head_heating_sets_heat(self, bt):
        """A room whose heads all heat comes up heating."""
        bt.bt_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        bt.real_trvs = _two_heads()
        states = [
            _make_trv_state(TRV_ID, state="heat"),
            _make_trv_state(TRV_ID_2, state="heat"),
        ]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.HEAT

    def test_none_mode_one_head_heating_sets_heat(self, bt):
        """One head still heating is enough to bring the room up heating.

        The counterpart of the runtime rule: the room follows its heads off
        only once all of them are off, so a single one that is not carries it.
        """
        bt.bt_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        bt.real_trvs = _two_heads()
        states = [
            _make_trv_state(TRV_ID, state="off"),
            _make_trv_state(TRV_ID_2, state="heat"),
        ]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.HEAT

    def test_none_mode_heads_parked_at_their_minimum_set_off(self, bt):
        """Heads that never report "off" are off at their own minimum.

        A ``no_off_system_mode`` valve expresses "off" as its minimum setpoint,
        so a room of them parked there is off — the reading the runtime path
        has always used, and which the startup path used to miss because it
        judged the reported state alone.
        """
        bt.bt_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        parked = {"temperature": 5.0, "min_temp": 5.0}
        bt.real_trvs = {
            entity_id: _make_no_off_trv(entity_id) for entity_id in (TRV_ID, TRV_ID_2)
        }
        states = [
            _make_trv_state(TRV_ID, state="heat", attrs=parked),
            _make_trv_state(TRV_ID_2, state="heat", attrs=parked),
        ]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.OFF

    def test_none_mode_a_cooler_is_not_a_head_of_the_room(self, bt):
        """The cooler travels with the heads but does not vote on heating.

        `_collect_trv_states` hands the same list to the temperature-range
        calculation and to this check, and the cooler belongs in the first.
        Counting it here brings a room whose every head is off back up in
        HEAT after any restart that lost the mode — for as long as a cooler
        stays configured.
        """
        bt.bt_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        bt.real_trvs = _two_heads()
        bt.cooler_entity_id = COOLER_ID
        states = [
            _make_trv_state(TRV_ID, state="off"),
            _make_trv_state(TRV_ID_2, state="off"),
            _make_cooler_state({ATTR_TEMPERATURE: 24.0}),
        ]

        BetterThermostat._validate_hvac_mode(bt, states)

        assert bt.bt_hvac_mode == HVACMode.OFF

    def test_none_mode_one_head_above_its_minimum_sets_heat(self, bt):
        """One head lifted off its minimum brings the whole room up heating."""
        bt.bt_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        bt.real_trvs = {
            entity_id: _make_no_off_trv(entity_id) for entity_id in (TRV_ID, TRV_ID_2)
        }
        states = [
            _make_trv_state(
                TRV_ID, state="heat", attrs={"temperature": 5.0, "min_temp": 5.0}
            ),
            _make_trv_state(
                TRV_ID_2, state="heat", attrs={"temperature": 21.0, "min_temp": 5.0}
            ),
        ]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.HEAT

    def test_invalid_mode_forced_to_heat(self, bt):
        """Test Invalid mode forced to heat."""
        bt.bt_hvac_mode = "auto"  # not in allowed set
        bt.humidity_sensor_entity_id = None
        states = [_make_trv_state(state="heat")]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.bt_hvac_mode == HVACMode.HEAT

    def test_last_main_hvac_mode_default(self, bt):
        """Test Last main hvac mode default."""
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.last_main_hvac_mode = None
        bt.humidity_sensor_entity_id = None
        states = [_make_trv_state()]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt.last_main_hvac_mode == HVACMode.HEAT

    def test_humidity_is_not_read_again(self, bt):
        """The mode check keeps the humidity the sensor pass established.

        A second read here decides the published value on its own, so the
        guard the sensor pass applies would never reach the entity.
        """
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.humidity_sensor_entity_id = HUMIDITY_ID
        bt._current_humidity = 55.0
        bt.hass.states.get.return_value = State(HUMIDITY_ID, "60.0")
        states = [_make_trv_state()]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt._current_humidity == 55.0

    def test_unreadable_humidity_sensor_keeps_the_humidity(self, bt):
        """A humidity sensor without a state does not reset the reading."""
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.humidity_sensor_entity_id = HUMIDITY_ID
        bt._current_humidity = 55.0
        bt.hass.states.get.return_value = None
        states = [_make_trv_state()]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt._current_humidity == 55.0

    def test_without_a_humidity_sensor_no_reading_is_invented(self, bt):
        """An unconfigured humidity sensor stays without a reading.

        0 % is a humidity a room can publish, so answering "no sensor" with a
        number presents an absent measurement as a measured one.
        """
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.humidity_sensor_entity_id = None
        bt._current_humidity = None
        states = [_make_trv_state()]
        BetterThermostat._validate_hvac_mode(bt, states)
        assert bt._current_humidity is None


class TestFinalizeStartupOnADualRoleEntity:
    """A cooler that is also one of the controlled thermostats.

    Such a device is already tracked as a thermostat, and one device reporting
    into two handlers means each handler reads the other channel's write as a
    user press.
    """

    @staticmethod
    def _make_shared_bt(bt):
        """Name the tracked thermostat as the cooler as well."""
        bt.cooler_entity_id = TRV_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        bt._preset_cool_temperatures = {PRESET_NONE: 24.0}
        return bt

    async def _run_capturing_subscriptions(self, bt):
        """Run _finalize_startup and return the (entity ids, handler) pairs."""
        bt.is_removed = False
        bt.all_trvs = None
        bt.entity_ids = [TRV_ID]
        bt.outdoor_sensor_entity_id = None
        bt.flow_sensor_entity_id = None
        bt._async_unsub_state_changed = None
        bt._post_grace_recheck = MagicMock()
        bt._external_temperature_keepalive = MagicMock()
        bt.control_queue_task = asyncio.Queue(maxsize=1)
        with (
            patch(f"{_CLIMATE}.await_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.await_optional_sensors", AsyncMock()),
            patch(f"{_CLIMATE}.check_and_update_degraded_mode", AsyncMock()),
            patch(f"{_CLIMATE}.async_track_time_interval", MagicMock()),
            patch(f"{_CLIMATE}.wait_for_ha_timer", AsyncMock()),
            patch(f"{_CLIMATE}.wait_for_change", AsyncMock(return_value=False)),
            patch(f"{_CLIMATE}.async_track_state_change_event") as track,
        ):
            await BetterThermostat._finalize_startup(bt)
        return [(call.args[1], call.args[2]) for call in track.call_args_list]

    @pytest.mark.asyncio
    async def test_a_shared_entity_registers_only_the_trv_subscription(self, bt):
        """The device is tracked once, and by the handler that survives."""
        self._make_shared_bt(bt)
        _install_states(bt, {TRV_ID: _make_trv_state()})

        tracked = await self._run_capturing_subscriptions(bt)

        assert (bt.entity_ids, bt._trigger_trv_change) in tracked
        assert bt._trigger_cooler_change not in [handler for _, handler in tracked]

    @pytest.mark.asyncio
    async def test_a_distinct_cooler_still_registers_its_own_subscription(self, bt):
        """A cooler of its own keeps the handler written for it."""
        bt.cooler_entity_id = COOLER_ID
        bt.bt_hvac_mode = HVACMode.HEAT
        _install_states(bt, {COOLER_ID: _make_cooler_state({ATTR_TEMPERATURE: 24.0})})

        tracked = await self._run_capturing_subscriptions(bt)

        assert ([COOLER_ID], bt._trigger_cooler_change) in tracked

    @pytest.mark.asyncio
    async def test_a_shared_entity_seeds_the_cool_target_from_the_preset(self, bt):
        """The cooling target comes from the preset, not off the device.

        The setpoint a shared device reports belongs to whichever channel last
        wrote it, and at startup that is the heating one. The seeded value only
        reaches the device through a control cycle, so the seed requests one.
        """
        self._make_shared_bt(bt)
        _install_states(bt, {TRV_ID: _make_trv_state()})

        await self._run_capturing_subscriptions(bt)

        assert bt.cool_target_temperature == 24.0
        assert bt.control_queue_task.qsize() == 1

    @pytest.mark.asyncio
    async def test_a_shared_entity_leaves_a_restored_cool_target_alone(self, bt):
        """A cooling target the user already chose is never overwritten.

        Nothing was seeded, so there is no new value for a cycle to carry.
        """
        self._make_shared_bt(bt)
        bt.cool_target_temperature = 26.0
        _install_states(bt, {TRV_ID: _make_trv_state()})

        await self._run_capturing_subscriptions(bt)

        assert bt.cool_target_temperature == 26.0
        assert bt.control_queue_task.empty()

    @pytest.mark.asyncio
    async def test_a_shared_entity_bounds_a_preset_outside_the_configured_range(
        self, bt
    ):
        """A preset stored under a wider range is seeded inside this one.

        The seeded value is published as ``target_temperature_high`` and
        written to the device, so a preset the configured range does not
        contain is not a setpoint the group can hold.
        """
        self._make_shared_bt(bt)
        bt._preset_cool_temperatures = {PRESET_NONE: 35.0}
        _install_states(bt, {TRV_ID: _make_trv_state()})

        await self._run_capturing_subscriptions(bt)

        assert bt.cool_target_temperature == bt.bt_max_temp
        assert bt.control_queue_task.qsize() == 1


# ---------------------------------------------------------------------------
# 10. A TRV startup went ahead without
# ---------------------------------------------------------------------------


class TestStartupWithoutAnUnavailableTrv:
    """Startup leaves a TRV that outlasted the grace window for later."""

    @pytest.mark.asyncio
    async def test_the_unavailable_trv_is_left_awaiting_its_initialization(self, bt):
        """Only the available TRVs are initialised; the other one is marked.

        The marked TRV is still registered with the entities the battery scan
        reads, which runs once, at the end of startup.
        """
        bt.is_removed = False
        bt._check_entities_ready.return_value = True
        _two_trvs_second_gone(bt)

        with patch(f"{_CLIMATE}.check_and_update_degraded_mode", AsyncMock()):
            await asyncio.wait_for(BetterThermostat.startup(bt), timeout=1)

        assert bt.real_trvs[TRV_ID].awaiting_initialization is False
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
        assert TRV_ID_2 in bt.all_entities
        bt._initialize_trvs.assert_awaited_once_with()
        bt._finalize_startup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_startup_initialises_only_the_trvs_it_did_not_leave_behind(self, bt):
        """The TRV left behind is not read or set up by startup."""
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID, calibration=None),
            TRV_ID_2: trv_record(
                entity_id=TRV_ID_2, calibration=None, awaiting_initialization=True
            ),
        }
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        with (
            patch(f"{_CLIMATE}.init", autospec=True) as init,
            patch(f"{_CLIMATE}.initial_tweak", autospec=True),
        ):
            await BetterThermostat._initialize_trvs(bt)

        assert [call.args[1] for call in init.await_args_list] == [TRV_ID]
        assert bt.real_trvs[TRV_ID].hvac_mode == "heat"
        assert bt.real_trvs[TRV_ID_2].hvac_mode is None

    @pytest.mark.asyncio
    async def test_a_named_trv_is_initialised_on_its_own(self, bt):
        """A TRV named explicitly is initialised whatever it is marked as."""
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID, calibration=None),
            TRV_ID_2: trv_record(
                entity_id=TRV_ID_2, calibration=None, awaiting_initialization=True
            ),
        }
        bt.all_entities = dict.fromkeys([TRV_ID, TRV_ID_2])
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        with (
            patch(f"{_CLIMATE}.init", autospec=True) as init,
            patch(f"{_CLIMATE}.initial_tweak", autospec=True),
        ):
            await BetterThermostat._initialize_trvs(bt, [TRV_ID_2])

        assert [call.args[1] for call in init.await_args_list] == [TRV_ID_2]
        assert bt.real_trvs[TRV_ID_2].hvac_mode == "heat"
        assert list(bt.all_entities) == [TRV_ID, TRV_ID_2]


class TestAnOffsetResetThatCannotBeSent:
    """A TRV whose stale offset cannot be reset waits for its next report."""

    @pytest.mark.asyncio
    async def test_startup_leaves_the_trv_awaiting_its_initialisation(self, bt):
        """The offset entity went unavailable after startup waited for it.

        Home Assistant would drop the reset, so the TRV is initialised again
        once it reports, as a TRV that was unavailable at startup is.
        """
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID, calibration=None),
            TRV_ID_2: trv_record(entity_id=TRV_ID_2, calibration=None),
        }
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        async def tweak(_bt, entity_id):
            if entity_id == TRV_ID_2:
                raise OffsetResetNotSentError("number.trv_2_temperature_offset")

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(f"{_CLIMATE}.initial_tweak", autospec=True, side_effect=tweak),
        ):
            failed = await BetterThermostat._initialize_trvs(bt)

        assert failed == {TRV_ID_2}
        assert bt.real_trvs[TRV_ID].awaiting_initialization is False
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True

    @pytest.mark.asyncio
    async def test_a_tweak_whose_connection_drops_leaves_the_trv_awaiting(self, bt):
        """A dropped connection may have cut off an unsent offset reset.

        The device's client library cancels the command in flight, which
        reaches startup as a lost connection; the TRV is initialised again
        once it reports.
        """
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(
                f"{_CLIMATE}.initial_tweak",
                autospec=True,
                side_effect=asyncio.CancelledError,
            ),
        ):
            failed = await BetterThermostat._initialize_trvs(bt)

        assert failed == {TRV_ID}
        assert bt.real_trvs[TRV_ID].awaiting_initialization is True

    @pytest.mark.asyncio
    async def test_a_cancelled_startup_is_not_taken_for_a_dropped_connection(self, bt):
        """Cancelling the startup task itself still ends it."""
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )
        tweak_started = asyncio.Event()

        async def tweak(_bt, _entity_id):
            tweak_started.set()
            await asyncio.Event().wait()

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(f"{_CLIMATE}.initial_tweak", autospec=True, side_effect=tweak),
        ):
            task = asyncio.ensure_future(BetterThermostat._initialize_trvs(bt))
            await tweak_started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert bt.real_trvs[TRV_ID].awaiting_initialization is False

    @pytest.mark.parametrize(
        ("offset_ignored", "held_back"),
        [(False, False), (True, True)],
        ids=["offset_unused", "offset_ignored"],
    )
    @pytest.mark.asyncio
    async def test_the_default_tweak_holds_back_only_a_trv_its_offset_counts_for(
        self, bt, offset_ignored, held_back
    ):
        """An unavailable offset holds back a TRV only where the offset counts.

        A TRV on target temperature calibration is driven without its
        offset, so an orphaned offset entity restored as unavailable leaves
        it in the room. One whose quirk says it ignores the offset still
        takes a stale one on its valve, and waits for the reset.
        """
        calibration_offset = "number.test_trv_temperature_offset"
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                calibration=CalibrationOutput.TARGET_TEMP_BASED,
                local_temperature_calibration_entity=calibration_offset,
            )
        }
        registry = make_entity_registry(
            make_registry_entry(TRV_ID, device_id="trv-device"),
            make_registry_entry(calibration_offset, device_id="trv-device"),
        )

        def state(entity_id):
            if entity_id == calibration_offset:
                return State(calibration_offset, STATE_UNAVAILABLE)
            return _make_trv_state(entity_id=entity_id)

        bt.hass.states.get.side_effect = state
        bt.hass.services.async_call = AsyncMock()

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(
                f"{_CLIMATE}.quirk_ignores_calibration_offset",
                return_value=offset_ignored,
            ),
            patch.object(default_quirk.er, "async_get", return_value=registry),
        ):
            failed = await BetterThermostat._initialize_trvs(bt)

        assert failed == ({TRV_ID} if held_back else set())
        assert bt.real_trvs[TRV_ID].awaiting_initialization is held_back
        bt.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_trv_and_offset_states_it_was_held_back_on_are_kept(self, bt):
        """What a later look compares against, and a watch on the offset.

        The offset's entry is the unavailable state the tweak saw. An
        offset that has come back by the time the tweak's failure is
        handled then no longer matches it, so the next look tries the TRV.
        """
        calibration_offset = "number.test_trv_temperature_offset"
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        trv_state = _make_trv_state(entity_id=TRV_ID)
        seen_unavailable_at = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
        returned_state = State(calibration_offset, "0.0")
        states = {TRV_ID: trv_state, calibration_offset: returned_state}
        bt.hass.states.get.side_effect = states.get

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(
                f"{_CLIMATE}.initial_tweak",
                autospec=True,
                side_effect=OffsetResetNotSentError(
                    calibration_offset, seen_unavailable_at
                ),
            ),
            patch(f"{_CLIMATE}.async_track_state_change_event") as track,
        ):
            await BetterThermostat._initialize_trvs(bt)

        trv = bt.real_trvs[TRV_ID]
        assert trv.initialization_held_back_on == (
            (TRV_ID, trv_state.last_updated),
            (calibration_offset, seen_unavailable_at),
        )
        assert not climate_module._held_back_unchanged(bt, TRV_ID)
        assert track.call_args.args[1] == [calibration_offset]
        assert trv.stop_offset_return_watch is not None

    @pytest.mark.asyncio
    async def test_an_attempt_that_is_not_held_back_forgets_the_last_one(self, bt):
        """Only the latest attempt decides what the TRV waits for."""
        bt.real_trvs = {
            TRV_ID: trv_record(
                entity_id=TRV_ID,
                calibration=None,
                initialization_held_back_on=((TRV_ID, None),),
            )
        }
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(f"{_CLIMATE}.initial_tweak", autospec=True),
        ):
            await BetterThermostat._initialize_trvs(bt)

        assert bt.real_trvs[TRV_ID].initialization_held_back_on == ()


class TestTheOffsetThatHeldATrvBackReturns:
    """An offset entity that becomes available looks for the TRV again."""

    _OFFSET = "number.test_trv_temperature_offset"

    def _watch(self, bt):
        """Start the watch for TRV_ID; return the listener and its unsubscribe."""
        bt.is_removed = False
        bt.real_trvs = {
            TRV_ID: trv_record(entity_id=TRV_ID, awaiting_initialization=True)
        }
        unsubscribe = MagicMock()
        with patch(
            f"{_CLIMATE}.async_track_state_change_event", return_value=unsubscribe
        ) as track:
            climate_module._look_again_once_offset_returns(bt, TRV_ID, self._OFFSET)
        listener = track.call_args.args[2]
        return listener, unsubscribe

    def _event(self, state):
        """A state change of the offset entity to ``state``."""
        return MagicMock(
            data={
                "entity_id": self._OFFSET,
                "new_state": None if state is None else State(self._OFFSET, state),
            }
        )

    def test_an_offset_still_unavailable_changes_nothing(self, bt):
        listener, unsubscribe = self._watch(bt)

        listener(self._event(STATE_UNAVAILABLE))
        listener(self._event(None))

        bt._spawn_owned.assert_not_called()
        unsubscribe.assert_not_called()

    def test_an_available_offset_looks_for_the_trv_once(self, bt):
        """The look counts toward the TRV's bound as a report's does."""
        listener, unsubscribe = self._watch(bt)

        listener(self._event("0.0"))
        listener(self._event("0.5"))

        bt._spawn_owned.assert_called_once()
        assert bt._spawn_owned.call_args.kwargs["name"] == (
            f"bt_initialize_arrived_trvs_{bt.device_name}"
        )
        unsubscribe.assert_called_once()
        assert bt.real_trvs[TRV_ID].stop_offset_return_watch is None

    def test_a_trv_initialised_meanwhile_is_left_alone(self, bt):
        listener, unsubscribe = self._watch(bt)
        bt.real_trvs[TRV_ID].awaiting_initialization = False

        listener(self._event("0.0"))

        bt._spawn_owned.assert_not_called()
        unsubscribe.assert_called_once()

    def test_a_new_watch_and_the_removal_end_the_old_one(self, bt):
        _, first_unsubscribe = self._watch(bt)
        trv = bt.real_trvs[TRV_ID]
        stop_first = trv.stop_offset_return_watch
        second_unsubscribe = MagicMock()
        with patch(
            f"{_CLIMATE}.async_track_state_change_event",
            return_value=second_unsubscribe,
        ):
            climate_module._look_again_once_offset_returns(bt, TRV_ID, self._OFFSET)

        first_unsubscribe.assert_called_once()
        assert stop_first is not None
        stop_first()
        first_unsubscribe.assert_called_once()
        removal = trv.stop_offset_return_watch
        assert removal is not None
        removal()
        removal()
        second_unsubscribe.assert_called_once()
        bt.async_on_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_another_failing_tweak_still_lets_startup_drive_the_trv(self, bt):
        """Only an unsent offset reset holds the TRV back."""
        bt.real_trvs = {TRV_ID: trv_record(entity_id=TRV_ID, calibration=None)}
        bt.hass.states.get.side_effect = lambda entity_id: _make_trv_state(
            entity_id=entity_id
        )

        with (
            patch(f"{_CLIMATE}.init", autospec=True),
            patch(
                f"{_CLIMATE}.initial_tweak",
                autospec=True,
                side_effect=RuntimeError("quirk"),
            ),
        ):
            failed = await BetterThermostat._initialize_trvs(bt)

        assert failed == {TRV_ID}
        assert bt.real_trvs[TRV_ID].awaiting_initialization is False


def _room_with_a_trv_left_behind(bt, *, available: bool):
    """Give ``bt`` a TRV startup went ahead without, and its state."""
    bt.is_removed = False
    bt._trvs_initializing = set()
    bt.real_trvs = {
        TRV_ID: trv_record(entity_id=TRV_ID),
        TRV_ID_2: trv_record(entity_id=TRV_ID_2, awaiting_initialization=True),
    }

    def state(entity_id):
        if entity_id == TRV_ID_2 and not available:
            return State(TRV_ID_2, STATE_UNAVAILABLE)
        return _make_trv_state(entity_id=entity_id)

    bt.hass.states.get.side_effect = state


# How many attempts a TRV that arrives after startup gets before a failing
# setup step is accepted the way startup accepts it.
LATE_SETUP_ATTEMPTS = 3

_FAILING_STEPS = [
    "init_raises",
    "init_times_out",
    "tweak_raises",
    "offset_reset_unsent",
    "tweak_connection_dropped",
    "offset_read_raises",
]
_STEP_FAILURES = {
    "init_raises": ("init", RuntimeError("adapter")),
    "init_times_out": ("init", TimeoutError()),
    "tweak_raises": ("initial_tweak", RuntimeError("quirk")),
    "offset_reset_unsent": (
        "initial_tweak",
        OffsetResetNotSentError("number.trv_2_temperature_offset"),
    ),
    "tweak_connection_dropped": ("initial_tweak", CommandCancelledError("dropped")),
    "offset_read_raises": ("get_calibration_offset", RuntimeError("offset")),
}


def _late_trv_with_real_setup(bt) -> None:
    """Leave ``TRV_ID_2`` behind, available, with the real setup steps run."""
    _room_with_a_trv_left_behind(bt, available=True)
    # A calibration type that reads the device's offset, so the offset read
    # is one of the steps.
    bt.real_trvs[TRV_ID_2].calibration = LOCAL_CALIBRATION
    bt._initialize_trvs = lambda entity_ids=None: BetterThermostat._initialize_trvs(
        bt, entity_ids
    )


async def _attempt_setup(bt, failing_step: str, *, fail: bool) -> MagicMock:
    """Run one look for returned TRVs; return the control-cycle request mock."""
    steps = {
        name: AsyncMock(return_value=0.0)
        for name in (
            "init",
            "initial_tweak",
            "get_calibration_offset",
            "get_min_calibration_offset",
            "get_max_calibration_offset",
            "get_calibration_offset_step",
        )
    }
    if fail:
        step, failure = _STEP_FAILURES[failing_step]
        steps[step].side_effect = failure
    with contextlib.ExitStack() as stack:
        for name, mock in steps.items():
            stack.enter_context(patch(f"{_CLIMATE}.{name}", mock))
        request = stack.enter_context(patch(f"{_CLIMATE}.request_control_cycle"))
        await BetterThermostat._initialize_arrived_trvs(bt)
    return request


def _late_setup_warnings(caplog) -> list[str]:
    """The warnings the look for returned TRVs logged about ``TRV_ID_2``."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and TRV_ID_2 in record.getMessage()
    ]


class TestATrvThatArrivesAfterStartup:
    """A TRV startup went ahead without is set up once it is back."""

    @pytest.mark.asyncio
    async def test_it_is_left_alone_while_valve_maintenance_runs(self, bt):
        """No TRV is set up, and so none written to, during valve maintenance.

        Its initialisation writes to the TRV's device, and maintenance holds
        the devices for the exercise. The TRV stays marked and is set up
        afterwards.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        bt.in_maintenance = True

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_not_awaited()
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
        request.assert_not_called()

    @pytest.mark.asyncio
    async def test_maintenance_that_starts_mid_pass_stops_the_next_setup(self, bt):
        """A TRV next in line is not set up once maintenance has started.

        Setting up one TRV takes a while, and valve maintenance can start
        meanwhile. The TRVs after it in the same pass stay marked and are set
        up when maintenance ends.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        bt.real_trvs[TRV_ID].awaiting_initialization = True

        async def maintenance_starts_during_setup(entity_ids):
            bt.in_maintenance = True
            return set()

        bt._initialize_trvs = AsyncMock(side_effect=maintenance_starts_during_setup)

        with patch(f"{_CLIMATE}.request_control_cycle"):
            await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_awaited_once_with([TRV_ID])
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True

    @pytest.mark.asyncio
    async def test_a_report_during_valve_maintenance_sets_nothing_up(self, bt):
        """A TRV that reports back during valve maintenance is not written to."""
        _room_with_a_trv_left_behind(bt, available=True)
        bt._initialize_arrived_trvs = lambda: BetterThermostat._initialize_arrived_trvs(
            bt
        )

        with patch(f"{_CLIMATE}.request_control_cycle"):
            await _report_from(bt, TRV_ID_2, [], in_maintenance=True)

        bt._initialize_trvs.assert_not_awaited()
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True

    _HELD_BACK_AT = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
    _OFFSET_2 = "number.test_trv_2_temperature_offset"

    def _held_back(self, bt, *, updated: set[str]) -> None:
        """Hold TRV_ID_2 back on its offset; ``updated`` have reported since."""
        _room_with_a_trv_left_behind(bt, available=True)
        bt.real_trvs[TRV_ID_2].initialization_held_back_on = (
            (TRV_ID_2, self._HELD_BACK_AT),
            (self._OFFSET_2, self._HELD_BACK_AT),
        )
        later = self._HELD_BACK_AT + timedelta(seconds=5)
        states = {
            TRV_ID: _make_trv_state(entity_id=TRV_ID),
            TRV_ID_2: State(
                TRV_ID_2,
                "heat",
                _make_trv_state(entity_id=TRV_ID_2).attributes,
                last_updated=later if TRV_ID_2 in updated else self._HELD_BACK_AT,
            ),
            self._OFFSET_2: State(
                self._OFFSET_2,
                "0.0" if self._OFFSET_2 in updated else STATE_UNAVAILABLE,
                last_updated=later if self._OFFSET_2 in updated else self._HELD_BACK_AT,
            ),
        }
        bt.hass.states.get.side_effect = states.get

    @pytest.mark.asyncio
    async def test_a_held_back_trv_is_not_tried_while_nothing_of_it_changed(self, bt):
        """Looks started by other TRVs do not use up its attempts.

        Another TRV's report, or another TRV's offset coming back, starts a
        look across the room. A TRV whose own state and blocking offset are
        as its failed attempt saw them would meet the same cause again, so
        it keeps all its attempts for when one of them changes.
        """
        self._held_back(bt, updated=set())

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            for _ in range(LATE_SETUP_ATTEMPTS + 1):
                await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_not_awaited()
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
        assert bt.real_trvs[TRV_ID_2].failed_initialization_attempts == 0
        request.assert_not_called()

    @pytest.mark.parametrize(
        "updated", [{TRV_ID_2}, {_OFFSET_2}], ids=["trv_reported", "offset_returned"]
    )
    @pytest.mark.asyncio
    async def test_a_held_back_trv_is_tried_once_it_or_its_offset_changed(
        self, bt, updated
    ):
        """A report of its own, or its offset coming back, tries it again."""
        self._held_back(bt, updated=updated)

        with patch(f"{_CLIMATE}.request_control_cycle"):
            await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_awaited_once_with([TRV_ID_2])
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is False

    @pytest.mark.asyncio
    async def test_it_is_initialised_and_joins_the_room(self, bt):
        """Once initialised it is part of the control cycles, and one is asked for."""
        _room_with_a_trv_left_behind(bt, available=True)

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_awaited_once_with([TRV_ID_2])
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is False
        assert bt._trvs_initializing == set()
        request.assert_called_once_with(bt)

    @pytest.mark.asyncio
    async def test_the_range_is_derived_again_and_the_targets_bounded_into_it(self, bt):
        """A TRV with a narrower range narrows the room's, and the targets follow.

        The range is the intersection of what every TRV accepts, so it is
        derived again with the new TRV in, and a target the narrower range
        no longer contains is bounded into it.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        bt.cooler_entity_id = COOLER_ID
        bt.heat_target_temperature = 27.0
        bt.cool_target_temperature = 29.0
        read_with = []

        def narrow(states):
            read_with.append([state.entity_id for state in states])
            bt.bt_max_temp = 26.0

        bt._resolve_temperature_range.side_effect = narrow
        bt._collect_trv_states = lambda: BetterThermostat._collect_trv_states(bt)

        with patch(f"{_CLIMATE}.request_control_cycle"):
            await BetterThermostat._initialize_arrived_trvs(bt)

        assert read_with == [[TRV_ID, TRV_ID_2, COOLER_ID]]
        assert bt.heat_target_temperature == 26.0
        assert bt.cool_target_temperature == 26.0

    @pytest.mark.asyncio
    async def test_a_target_the_narrower_range_bounds_names_the_range(self, bt):
        """The move of a target into the range the new TRV narrowed is the range's."""
        _room_with_a_trv_left_behind(bt, available=True)
        bt.heat_target_temperature = 27.0
        bt.hvac_mode = HVACMode.HEAT
        bt.preset_mgr = PresetManager()
        bt.target_changes.start_tracking()
        attribute_changes(bt)

        def narrow(states):
            bt.bt_max_temp = 26.0

        bt._resolve_temperature_range.side_effect = narrow
        bt._collect_trv_states = lambda: BetterThermostat._collect_trv_states(bt)

        with patch(f"{_CLIMATE}.request_control_cycle"):
            await BetterThermostat._initialize_arrived_trvs(bt)

        change = bt.target_changes.latest
        assert change is not None
        assert change.cause is ChangeCause.RANGE
        assert (change.heat_before, change.heat_after) == (27.0, 26.0)

    @pytest.mark.asyncio
    async def test_it_is_left_alone_while_it_is_still_unavailable(self, bt):
        """A TRV that has not come back is not set up against nothing."""
        _room_with_a_trv_left_behind(bt, available=False)

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_not_awaited()
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
        request.assert_not_called()

    @pytest.mark.asyncio
    async def test_it_is_initialised_once_while_its_reports_pile_up(self, bt):
        """A second report during the initialisation does not start another.

        The initialisation waits on the device for tens of seconds, and every
        report the TRV sends meanwhile looks for returned TRVs again.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_initialization(_entity_ids):
            started.set()
            await release.wait()
            return set()

        bt._initialize_trvs.side_effect = slow_initialization

        with patch(f"{_CLIMATE}.request_control_cycle"):
            first = asyncio.ensure_future(BetterThermostat._initialize_arrived_trvs(bt))
            await started.wait()
            await BetterThermostat._initialize_arrived_trvs(bt)
            assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
            release.set()
            await first

        bt._initialize_trvs.assert_awaited_once_with([TRV_ID_2])
        trv = bt.real_trvs[TRV_ID_2]
        assert trv.awaiting_initialization is False

    @pytest.mark.asyncio
    async def test_a_failed_initialization_is_tried_again_on_the_next_report(self, bt):
        """An initialisation that raised leaves the TRV awaiting its next try.

        The raise ends that attempt, not the look for returned TRVs, which
        runs inside the TRV listener.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        bt._initialize_trvs.side_effect = [RuntimeError("boom"), set()]

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
        assert bt._trvs_initializing == set()
        request.assert_not_called()

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)
        trv = bt.real_trvs[TRV_ID_2]
        assert trv.awaiting_initialization is False
        assert trv.failed_initialization_attempts == 0
        request.assert_called_once_with(bt)

    @pytest.mark.asyncio
    async def test_an_initialization_that_keeps_raising_counts_toward_the_bound(
        self, bt
    ):
        """A raising attempt is a failed attempt like a quietly failing step.

        Otherwise a TRV whose initialisation raises every time would be kept
        out for good and set up again on every report, which the bound on
        failed attempts exists to prevent.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        bt._initialize_trvs.side_effect = RuntimeError("boom")

        for attempt in range(1, LATE_SETUP_ATTEMPTS):
            with patch(f"{_CLIMATE}.request_control_cycle") as request:
                await BetterThermostat._initialize_arrived_trvs(bt)
            assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
            assert bt.real_trvs[TRV_ID_2].failed_initialization_attempts == attempt
            request.assert_not_called()

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)

        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is False
        assert bt.real_trvs[TRV_ID_2].failed_initialization_attempts == 0
        request.assert_called_once_with(bt)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing_step", _FAILING_STEPS)
    async def test_a_setup_step_that_fails_quietly_keeps_the_trv_out(
        self, bt, failing_step
    ):
        """A failed attempt keeps a late TRV out; a later success lets it in.

        The initialisation logs a failing step and carries on. A TRV that
        arrives after startup has not been driven yet, so a failed attempt
        leaves it out of the control cycles and its next report tries again,
        which is what a TRV that is still waking up needs.
        """
        _late_trv_with_real_setup(bt)

        request = await _attempt_setup(bt, failing_step, fail=True)
        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
        request.assert_not_called()
        assert bt._trvs_initializing == set()

        request = await _attempt_setup(bt, failing_step, fail=False)
        trv = bt.real_trvs[TRV_ID_2]
        assert trv.awaiting_initialization is False
        assert trv.failed_initialization_attempts == 0
        request.assert_called_once_with(bt)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing_step", _FAILING_STEPS)
    async def test_a_trv_whose_setup_keeps_failing_is_driven_on_defaults(
        self, bt, failing_step, caplog
    ):
        """After three failed attempts a late TRV is driven like a boot TRV.

        Startup drives a TRV whose setup step failed on the defaults the
        failed step left, a device that cannot report an offset among them.
        A late TRV gets the same after a bounded number of attempts rather
        than being kept out for good and set up again on every report. The
        switch is announced once; the attempts before it are not warnings.
        """
        _late_trv_with_real_setup(bt)

        for _ in range(LATE_SETUP_ATTEMPTS - 1):
            with caplog.at_level(logging.WARNING):
                request = await _attempt_setup(bt, failing_step, fail=True)
            assert bt.real_trvs[TRV_ID_2].awaiting_initialization is True
            request.assert_not_called()
        assert _late_setup_warnings(caplog) == []

        with caplog.at_level(logging.WARNING):
            request = await _attempt_setup(bt, failing_step, fail=True)

        assert bt.real_trvs[TRV_ID_2].awaiting_initialization is False
        assert bt.real_trvs[TRV_ID_2].failed_initialization_attempts == 0
        request.assert_called_once_with(bt)
        assert len(_late_setup_warnings(caplog)) == 1

    @pytest.mark.asyncio
    async def test_nothing_joins_a_thermostat_removed_meanwhile(self, bt):
        """An entity removed during the initialisation asks for no cycle."""
        _room_with_a_trv_left_behind(bt, available=True)

        async def remove(_entity_ids):
            bt.is_removed = True

        bt._initialize_trvs.side_effect = remove

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)

        request.assert_not_called()
        bt._resolve_temperature_range.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_room_without_one_left_behind_does_nothing(self, bt):
        """With every TRV set up at startup there is nothing to look for."""
        bt.is_removed = False
        bt._trvs_initializing = set()
        bt.hass.states.get.return_value = _make_trv_state()

        with patch(f"{_CLIMATE}.request_control_cycle") as request:
            await BetterThermostat._initialize_arrived_trvs(bt)

        bt._initialize_trvs.assert_not_awaited()
        request.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_trv_report_sets_the_reporting_trv_up_before_it_is_read(self, bt):
        """The report that says a TRV is back is read against a TRV set up.

        Read first, it would be handled for a device whose modes, bounds and
        setpoint nobody has read yet.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        order = []

        async def initialise():
            order.append("initialise")
            bt.real_trvs[TRV_ID_2].awaiting_initialization = False

        bt._initialize_arrived_trvs = AsyncMock(side_effect=initialise)
        bt._spawn_owned = MagicMock(
            side_effect=lambda coro, name: (order.append("read"), coro.close())
        )

        await _report_from(bt, TRV_ID_2, order)

        assert order[0] == "initialise"
        assert order[-1] == "read"

    @pytest.mark.asyncio
    async def test_a_report_from_a_trv_still_awaiting_setup_is_not_read(self, bt):
        """A report is not read while the TRV it comes from is not set up.

        Its initialisation may still be running on an earlier report. Read
        against a TRV with no mode on record, a reported mode would be taken
        as a change at the device and adopted as the room's mode.
        """
        _room_with_a_trv_left_behind(bt, available=True)
        order = []
        bt._initialize_arrived_trvs = AsyncMock()
        bt._hand_over_room_sensor_state = AsyncMock()
        bt._hand_over_humidity_state = AsyncMock()
        bt._hand_over_contact_states = AsyncMock()
        bt._spawn_owned = MagicMock(
            side_effect=lambda coro, name: (order.append("read"), coro.close())
        )

        await _report_from(bt, TRV_ID_2, order)

        assert "read" not in order
        assert order == ["ladder", "critical"]


async def _report_from(bt, entity_id, order, *, in_maintenance=False):
    """Deliver one state report of ``entity_id`` to the TRV trigger."""
    bt.in_maintenance = in_maintenance
    bt._async_unsub_state_changed = MagicMock()
    event = MagicMock()
    event.data = {
        "entity_id": entity_id,
        "new_state": _make_trv_state(entity_id=entity_id),
    }
    with (
        patch(
            f"{_CLIMATE}.check_and_update_degraded_mode",
            AsyncMock(side_effect=lambda _bt: order.append("ladder")),
        ),
        patch(
            f"{_CLIMATE}.check_critical_entities",
            AsyncMock(side_effect=lambda _bt: order.append("critical")),
        ),
    ):
        await BetterThermostat._trigger_trv_change(bt, event)


_NON_SCALAR_ATTRIBUTES = [
    pytest.param([20.5], id="list"),
    pytest.param({"value": 20.5}, id="dict"),
]


class TestRestoreStateFromNonScalarAttributes:
    """A restored attribute holding a list or an object restores nothing."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", _NON_SCALAR_ATTRIBUTES)
    async def test_filter_state_is_left_unset(self, bt, raw):
        """A non-scalar filtered reading or slope is skipped."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            "room_temperature_filtered": raw,
            "temperature_slope_kelvin_per_min": raw,
            ATTR_TEMPERATURE: 21.0,
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()
        bt.room_temperature_ema = None
        bt.temperature_slope = None

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.room_temperature_ema is None
        assert bt.room_temperature_filtered is None
        assert bt.temperature_slope is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", _NON_SCALAR_ATTRIBUTES)
    async def test_heating_target_falls_back_to_the_trv_mean(self, bt, raw):
        """A non-scalar saved heating target takes the TRV mean instead."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TEMPERATURE: raw}
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()

        states = [
            _make_trv_state(attrs={ATTR_TEMPERATURE: 20.0}),
            _make_trv_state(attrs={ATTR_TEMPERATURE: 24.0}),
        ]
        await BetterThermostat._restore_state(bt, states)

        assert bt.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", _NON_SCALAR_ATTRIBUTES)
    async def test_cooling_target_stays_unknown(self, bt, raw):
        """A non-scalar saved cooling target leaves the cooling target unknown."""
        bt.cooler_entity_id = COOLER_ID
        bt.bt_target_temperature_step = 0.5
        bt._preset_cool_temperature = None
        bt.preset_mgr.temperatures = dict[str, float]()
        old = MagicMock()
        old.state = "heat"
        old.attributes = {ATTR_TARGET_TEMP_LOW: 20.0, ATTR_TARGET_TEMP_HIGH: raw}
        bt._saved_state = old

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heat_target_temperature == 20.0
        assert bt.cool_target_temperature is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", _NON_SCALAR_ATTRIBUTES)
    async def test_learned_rates_degrade(self, bt, raw):
        """A non-scalar heating power takes the default; a heat loss is kept."""
        old = MagicMock()
        old.state = "heat"
        old.attributes = {
            ATTR_TEMPERATURE: 21.0,
            ATTR_STATE_HEATING_POWER: raw,
            ATTR_STATE_HEAT_LOSS: raw,
        }
        bt._saved_state = old
        bt.preset_mgr.temperatures = dict[str, float]()
        bt.heat_loss_rate = 0.01

        await BetterThermostat._restore_state(bt, [_make_trv_state()])

        assert bt.heating_power == 0.01
        assert bt.heat_loss_rate == 0.01
