"""What the per-TRV mode cache holds once a control cycle has ended.

A control cycle is a window in which Better Thermostat drops inbound TRV
events, and it stays open for seconds while the adapters wait for their writes
to be confirmed. Each test here drives one cycle with a device that changes
mode inside that window and states what the cache owes the user afterwards.
"""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import Context, State
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import running_kernel_state
from custom_components.better_thermostat.core.recorder import FlightRecorder
from custom_components.better_thermostat.core.target_change import (
    ChangeActor,
    ChangeCause,
)
from custom_components.better_thermostat.events.trv import trigger_trv_change
from custom_components.better_thermostat.trv import Trv, UnreadReport
from custom_components.better_thermostat.utils.const import (
    CONF_HOMEMATICIP,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    _locked_device_moved,
    control_queue,
    read_reports_held_during_cycle,
    refresh_cached_trv_modes,
)
from custom_components.better_thermostat.utils.helpers import SentCommand
from custom_components.better_thermostat.utils.preset_manager import PresetManager
from custom_components.better_thermostat.utils.target_changes import attribute_changes
from tests.factories import ThermostatStandIn, trv_record

ENTITY_ID = "climate.test_trv"
_CTRL = "custom_components.better_thermostat.utils.controlling"
_COOLER = "custom_components.better_thermostat.events.cooler"

# The mode list of an ordinary radiator valve.
OFFERED_MODES: list[str] = [HVACMode.OFF, HVACMode.HEAT]


def _reported_state(mode: str, setpoint: float | None = 19.0) -> State:
    """Build the state one TRV publishes."""
    return State(
        ENTITY_ID,
        mode,
        attributes={
            "current_temperature": 18.0,
            "temperature": setpoint,
            "hvac_modes": OFFERED_MODES,
        },
    )


def _close_coro(coro, **kwargs):
    """Close a coroutine handed to the task manager instead of running it."""
    coro.close()
    return MagicMock()


@pytest.fixture
def reported_states() -> dict[str, State]:
    """Hold what each device publishes, so a test can change it mid-cycle."""
    return {ENTITY_ID: _reported_state("heat")}


@pytest.fixture
def thermostat(reported_states):
    """Build a Better Thermostat driving one TRV that heats."""
    bt = ThermostatStandIn()
    bt.hass = MagicMock()
    # Climate entities publish no unit attribute, so every temperature read off
    # a TRV state resolves through the system unit.
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.side_effect = reported_states.get
    bt.device_name = "Test Thermostat"
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.hvac_mode = HVACMode.HEAT
    bt.heat_target_temperature = 19.0
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.cool_target_temperature = 25.0
    bt.bt_target_temperature_step = 0.5
    bt.room_temperature = 18.0
    bt.room_temperature_filtered = None
    bt.temperature_slope = None
    bt.call_for_heat = True
    bt.preset_mode = None
    bt.tolerance = 0.3
    bt.window_open = False
    bt.door_open = False
    bt.contact_open = False
    bt.startup_running = False
    bt.bt_update_lock = False
    bt.in_maintenance = False
    bt.ignore_states = False
    bt.cooler_entity_id = None
    bt.clock = FakeClock()
    bt.kernel_state = running_kernel_state()
    bt.flight_recorder = FlightRecorder()
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    bt.context = MagicMock()  # unique context so != event.context
    bt.async_write_ha_state = MagicMock()
    # Background work the handler schedules is not run here.
    bt.task_manager = MagicMock(create_task=MagicMock(side_effect=_close_coro))
    bt.calculate_heating_power = AsyncMock()
    bt.calculate_heat_loss = AsyncMock()
    bt.all_trvs = [{"advanced": {CONF_HOMEMATICIP: False}}]
    bt._enforce_cool_above_heat = lambda **kwargs: (
        BetterThermostat._enforce_cool_above_heat(bt, **kwargs)
    )
    bt._clamp_inbound_heat_target = lambda value: (
        BetterThermostat._clamp_inbound_heat_target(bt, value)
    )
    bt.real_trvs = {
        ENTITY_ID: trv_record(
            entity_id=ENTITY_ID,
            hvac_mode="heat",
            hvac_modes=OFFERED_MODES,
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


async def _run_one_cycle(thermostat, reported_states, published_inside) -> None:
    """Drive one control cycle, with the device publishing inside it.

    ``published_inside`` is the state the TRV publishes while the cycle holds
    it, which is the window in which an event from that TRV is dropped.
    ``None`` stands for a device that publishes no state at all.
    """
    queue = asyncio.Queue()
    thermostat.control_queue_task = queue
    await queue.put(thermostat)

    async def _control_trv(*args, **kwargs) -> bool:
        assert thermostat.ignore_states is True
        if published_inside is None:
            reported_states.pop(ENTITY_ID)
        else:
            reported_states[ENTITY_ID] = published_inside
        return True

    with patch(
        "custom_components.better_thermostat.utils.controlling.control_trv",
        new=_control_trv,
    ):
        cycle = asyncio.create_task(control_queue(thermostat))
        try:
            await asyncio.wait_for(queue.join(), timeout=5)
        finally:
            cycle.cancel()
            try:
                await cycle
            except asyncio.CancelledError:
                pass


def _press_setpoint(thermostat, reported_states, setpoint: float):
    """Build the event a TRV sends when its knob was turned to ``setpoint``."""
    old_state = reported_states[ENTITY_ID]
    new_state = _reported_state(old_state.state, setpoint=setpoint)
    reported_states[ENTITY_ID] = new_state

    event = MagicMock()
    event.data = {
        "old_state": old_state,
        "new_state": new_state,
        "entity_id": ENTITY_ID,
    }
    event.context = MagicMock()  # differs from thermostat.context
    return event


class TestModeCacheAfterACycle:
    """The cached mode a TRV reports, once the cycle that hid it has ended."""

    @pytest.mark.asyncio
    async def test_a_mode_reported_inside_the_cycle_reaches_the_cache(
        self, thermostat, reported_states
    ):
        """A TRV that comes on during a cycle is cached as heating."""
        thermostat.real_trvs[ENTITY_ID].hvac_mode = "off"
        reported_states[ENTITY_ID] = _reported_state("off")

        await _run_one_cycle(thermostat, reported_states, _reported_state("heat"))

        assert thermostat.real_trvs[ENTITY_ID].hvac_mode == "heat"

    @pytest.mark.asyncio
    async def test_a_setpoint_pressed_after_the_cycle_is_adopted(
        self, thermostat, reported_states
    ):
        """A knob turned after such a cycle moves the heating target.

        This is the half the user feels: the setpoint guard turns away a press
        from a device it holds as switched off, so a cache left behind by the
        cycle silently drops the press.
        """
        thermostat.real_trvs[ENTITY_ID].hvac_mode = "off"
        reported_states[ENTITY_ID] = _reported_state("off")

        await _run_one_cycle(thermostat, reported_states, _reported_state("heat"))
        await trigger_trv_change(
            thermostat, _press_setpoint(thermostat, reported_states, 22.0)
        )

        assert thermostat.heat_target_temperature == 22.0

    @pytest.mark.asyncio
    async def test_a_mode_switched_during_the_cycle_is_read_on_the_next_report(
        self, thermostat, reported_states
    ):
        """A TRV switched off during a cycle switches the room off on its next report.

        The end of the cycle does not read the mode into the entity: nobody
        read that report. The cache keeps the mode Better Thermostat
        commanded, so the device's next report reaches the handler as the
        change it is, and the handler takes it as the user's.
        """
        await _run_one_cycle(thermostat, reported_states, _reported_state("off"))

        assert thermostat.real_trvs[ENTITY_ID].hvac_mode == "heat"
        assert thermostat.bt_hvac_mode == HVACMode.HEAT

        old_state = reported_states[ENTITY_ID]
        event = MagicMock()
        event.data = {
            "old_state": old_state,
            "new_state": _reported_state("off"),
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()  # differs from thermostat.context
        await trigger_trv_change(thermostat, event)

        assert thermostat.real_trvs[ENTITY_ID].hvac_mode == "off"
        assert thermostat.bt_hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_an_unavailable_device_keeps_its_cached_mode(
        self, thermostat, reported_states
    ):
        """A TRV that drops off the network keeps the mode it last reported."""
        await _run_one_cycle(
            thermostat, reported_states, State(ENTITY_ID, STATE_UNAVAILABLE)
        )

        assert thermostat.real_trvs[ENTITY_ID].hvac_mode == "heat"

    @pytest.mark.asyncio
    async def test_a_device_that_publishes_nothing_keeps_its_cached_mode(
        self, thermostat, reported_states
    ):
        """A TRV with no state at all keeps the mode it last reported."""
        await _run_one_cycle(thermostat, reported_states, None)

        assert thermostat.real_trvs[ENTITY_ID].hvac_mode == "heat"

    @pytest.mark.asyncio
    async def test_a_child_locked_device_keeps_its_cached_mode(
        self, thermostat, reported_states
    ):
        """A child lock holds the cache as firmly as it holds the handler.

        The lock exists so that what happens at the device does not reach
        Better Thermostat, and the end of a cycle is not a way around it.
        """
        thermostat.real_trvs[ENTITY_ID].advanced["child_lock"] = True

        await _run_one_cycle(thermostat, reported_states, _reported_state("off"))

        assert thermostat.real_trvs[ENTITY_ID].hvac_mode == "heat"


class TestReportsHeldDuringACycle:
    """What the end of a cycle reads of the reports the handler held off."""

    @pytest.mark.asyncio
    async def test_a_device_that_reported_is_read_once(
        self, thermostat, reported_states
    ):
        """A TRV that reported during the cycle is read once, and only it."""
        thermostat.real_trvs[ENTITY_ID].unread_report = UnreadReport(
            state_before=None, hvac_mode_before=None
        )
        handler = AsyncMock()

        with patch(f"{_CTRL}.trigger_trv_change", new=handler):
            await read_reports_held_during_cycle(thermostat)
            await read_reports_held_during_cycle(thermostat)

        handler.assert_awaited_once()
        assert handler.await_args is not None
        event = handler.await_args.args[1]
        assert event.data["new_state"] is reported_states[ENTITY_ID]
        assert event.context != thermostat.context
        assert handler.await_args.kwargs["mode_settled"] is False

    @pytest.mark.asyncio
    async def test_a_pending_mode_command_leaves_the_mode_to_the_next_report(
        self, thermostat
    ):
        """While a mode command is unconfirmed, the mode is not read at cycle end."""
        thermostat.real_trvs[ENTITY_ID].unread_report = UnreadReport(
            state_before=None, hvac_mode_before=None
        )
        thermostat.real_trvs[ENTITY_ID].system_mode_received = False
        handler = AsyncMock()

        with patch(f"{_CTRL}.trigger_trv_change", new=handler):
            await read_reports_held_during_cycle(thermostat)

        assert handler.await_args is not None
        assert handler.await_args.kwargs["mode_settled"] is True

    @pytest.mark.asyncio
    async def test_an_unavailable_device_has_nothing_to_read(
        self, thermostat, reported_states
    ):
        """A TRV that dropped off the network is not read."""
        thermostat.real_trvs[ENTITY_ID].unread_report = UnreadReport(
            state_before=None, hvac_mode_before=None
        )
        reported_states[ENTITY_ID] = State(ENTITY_ID, STATE_UNAVAILABLE)
        handler = AsyncMock()

        with patch(f"{_CTRL}.trigger_trv_change", new=handler):
            await read_reports_held_during_cycle(thermostat)

        handler.assert_not_awaited()
        trv = thermostat.real_trvs[ENTITY_ID]
        assert trv.report_unread is False

    @pytest.mark.asyncio
    async def test_a_failing_read_leaves_the_control_loop_running(self, thermostat):
        """A report that cannot be read is logged, not raised into the queue worker."""
        thermostat.real_trvs[ENTITY_ID].unread_report = UnreadReport(
            state_before=None, hvac_mode_before=None
        )
        handler = AsyncMock(side_effect=RuntimeError("boom"))

        with (
            patch(f"{_CTRL}.trigger_trv_change", new=handler),
            patch(f"{_CTRL}._LOGGER") as logger,
        ):
            await read_reports_held_during_cycle(thermostat)

        logger.exception.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operating", [True, False])
    async def test_an_unknown_device_is_read_when_its_model_operates_so(
        self, thermostat, reported_states, operating
    ):
        """A TRV reporting ``unknown`` is read exactly when the handler reads it."""
        thermostat.real_trvs[ENTITY_ID].unread_report = UnreadReport(
            state_before=None, hvac_mode_before=None
        )
        reported_states[ENTITY_ID] = State(ENTITY_ID, STATE_UNKNOWN)
        handler = AsyncMock()

        with (
            patch(f"{_CTRL}.trigger_trv_change", new=handler),
            patch(
                "custom_components.better_thermostat.model_fixes.model_quirks."
                "trv_state_unknown_as_available",
                return_value=operating,
            ),
        ):
            await read_reports_held_during_cycle(thermostat)

        assert handler.await_count == (1 if operating else 0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("adopt", "requested"),
        [
            pytest.param(None, False, id="nothing_moved"),
            pytest.param(("heat_target_temperature", 23.0), True, id="target_adopted"),
            pytest.param(("bt_hvac_mode", HVACMode.OFF), True, id="mode_adopted"),
        ],
    )
    async def test_a_cycle_is_requested_only_for_what_a_cycle_acts_on(
        self, thermostat, adopt, requested
    ):
        """Reading a held report requests a cycle only when it moved a control input.

        A report that moved nothing a cycle acts on, such as a new heating
        action, requests none: a device answering inside every cycle would
        otherwise keep one cycle following the next.
        """
        thermostat.real_trvs[ENTITY_ID].unread_report = UnreadReport(
            state_before=None, hvac_mode_before=None
        )

        async def read(bt, event, **kwargs):
            bt.real_trvs[ENTITY_ID].hvac_action = HVACAction.IDLE
            if adopt is not None:
                setattr(bt, *adopt)

        with (
            patch(f"{_CTRL}.trigger_trv_change", new=AsyncMock(side_effect=read)),
            patch(f"{_CTRL}.request_control_cycle") as request,
        ):
            await read_reports_held_during_cycle(thermostat)

        assert request.called is requested

    @pytest.mark.asyncio
    async def test_an_internal_temperature_reported_during_a_cycle_requests_one(
        self, thermostat, reported_states
    ):
        """A TRV's new internal temperature reported inside a cycle is acted on.

        Outside a cycle the new reading requests one. Inside a cycle it is
        taken as it arrives, so the report read again at the end of the cycle
        carries nothing new, and the reading would wait for some other event.
        """
        old_state = reported_states[ENTITY_ID]
        warmer = State(
            ENTITY_ID,
            old_state.state,
            attributes={**old_state.attributes, "current_temperature": 19.5},
        )
        reported_states[ENTITY_ID] = warmer
        event = MagicMock()
        event.data = {
            "old_state": old_state,
            "new_state": warmer,
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()  # differs from thermostat.context
        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)
        thermostat.ignore_states = False

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert thermostat.real_trvs[ENTITY_ID].current_temperature == 19.5
        assert request.called

    @pytest.mark.asyncio
    async def test_an_internal_temperature_held_back_inside_the_cycle_requests_one(
        self, thermostat, reported_states
    ):
        """A reading the debounce held back inside a cycle is acted on at its end.

        The reading arrives too soon after the previous one, so the handler
        neither takes it nor marks it as moved. By the end of the cycle that
        interval has passed, and the report read again then takes the reading,
        which outside a cycle requests one.
        """
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.last_internal_sensor_change = dt_util.now()
        old_state = reported_states[ENTITY_ID]
        warmer = State(
            ENTITY_ID,
            old_state.state,
            attributes={**old_state.attributes, "current_temperature": 19.5},
        )
        reported_states[ENTITY_ID] = warmer
        event = MagicMock()
        event.data = {
            "old_state": old_state,
            "new_state": warmer,
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()  # differs from thermostat.context
        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)

        assert trv.current_temperature == 18.0
        assert trv.report_unread is True
        assert trv.temperature_moved_while_held is False

        trv.last_internal_sensor_change = dt_util.now() - timedelta(seconds=10)
        thermostat.ignore_states = False

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert trv.current_temperature == 19.5
        request.assert_called_once_with(
            thermostat, origin=reported_states[ENTITY_ID].context
        )

    def test_the_end_of_a_cycle_leaves_a_released_trvs_cache_alone(
        self, thermostat, reported_states
    ):
        """A released TRV was commanded nothing the cache could wait for.

        A controlled head reporting off after the cycle commanded heat is
        cached as heating, so its next report reads as the change; a
        released one keeps the mode it reported last.
        """
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.hvac_mode = "off"
        thermostat.released_trvs = {ENTITY_ID}
        reported_states[ENTITY_ID] = _reported_state("off")

        refresh_cached_trv_modes(thermostat)

        assert trv.hvac_mode == "off"

    @pytest.mark.asyncio
    async def test_a_released_head_switched_on_during_a_cycle_asks_for_nothing(
        self, thermostat, reported_states
    ):
        """What a released head reports inside a cycle moves nothing a cycle acts on.

        Its mode is cached as reported and the room keeps its target; no
        cycle is requested for it.
        """
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.hvac_mode = "off"
        trv.last_hvac_mode = "heat"
        thermostat.released_trvs = {ENTITY_ID}
        previous = _reported_state("off")
        reported_states[ENTITY_ID] = _reported_state("heat", setpoint=23.0)
        event = MagicMock()
        event.data = {
            "old_state": previous,
            "new_state": reported_states[ENTITY_ID],
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()
        thermostat.control_queue_task = MagicMock()

        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)
        refresh_cached_trv_modes(thermostat)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert trv.hvac_mode == "heat"
        assert thermostat.heat_target_temperature == 19.0
        request.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("commanded", ["heat", None])
    async def test_a_head_switched_on_during_a_cycle_keeps_the_room_target(
        self, thermostat, reported_states, commanded
    ):
        """A head switched on inside a cycle does not bring a setpoint turned while off.

        The head is off while the room heats, and the report that switches it
        on carries a setpoint turned while it was off. Read outside a cycle,
        that setpoint is not a press. The end of the cycle settles the mode
        cache on the mode Better Thermostat commanded before it reads the held
        report, and the report is still judged against the mode the head was
        in before it. As outside a cycle, switching the head on asks for a
        cycle, which drives the head back to the room target the setpoint
        was not adopted for.
        """
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.hvac_mode = "off"
        trv.last_hvac_mode = commanded
        previous = _reported_state("off")
        reported_states[ENTITY_ID] = _reported_state("heat", setpoint=23.0)
        event = MagicMock()
        event.data = {
            "old_state": previous,
            "new_state": reported_states[ENTITY_ID],
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()
        thermostat.control_queue_task = MagicMock()

        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)
        assert trv.report_unread is True
        refresh_cached_trv_modes(thermostat)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert thermostat.heat_target_temperature == 19.0
        request.assert_called_once_with(
            thermostat, origin=reported_states[ENTITY_ID].context
        )

    @pytest.mark.asyncio
    async def test_a_head_switched_off_and_on_during_a_cycle_keeps_the_room_target(
        self, thermostat, reported_states
    ):
        """A later report that switches the head on is judged as a switch-on.

        The head heats, is switched off inside the cycle, and is switched on
        again with a setpoint turned while it was off, all before the cycle
        ends. Outside a cycle the first report caches the head as off, so the
        second is read as a switch-on and its setpoint is not adopted. Read
        at the end of the cycle, the reports are judged the same way, and the
        switch-on asks for the cycle that drives the head back to the room
        target.
        """
        heating = reported_states[ENTITY_ID]
        switched_off = _reported_state("off")
        switched_on = _reported_state("heat", setpoint=23.0)
        thermostat.control_queue_task = MagicMock()

        thermostat.ignore_states = True
        for old_state, new_state in (
            (heating, switched_off),
            (switched_off, switched_on),
        ):
            reported_states[ENTITY_ID] = new_state
            event = MagicMock()
            event.data = {
                "old_state": old_state,
                "new_state": new_state,
                "entity_id": ENTITY_ID,
            }
            event.context = MagicMock()
            await trigger_trv_change(thermostat, event)
        refresh_cached_trv_modes(thermostat)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert thermostat.heat_target_temperature == 19.0
        request.assert_called_once_with(
            thermostat, origin=reported_states[ENTITY_ID].context
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("off_setpoint", [19.0, None])
    @pytest.mark.parametrize("switched_off_in_cycle", [True, False])
    async def test_a_press_after_a_switch_on_during_a_cycle_is_adopted(
        self, thermostat, reported_states, off_setpoint, switched_off_in_cycle
    ):
        """A setpoint pressed after a switch-on inside a cycle is adopted.

        The head is off, or is switched off inside the cycle, and is switched
        on with a setpoint turned while it was off; then the setpoint is
        pressed again while it is on. Outside a cycle the switch-on is not
        adopted, and the press that follows is read against the head being on
        and is adopted. Read at the end of the cycle, the reports are judged
        the same way, whether or not the off state carries a setpoint.
        """
        trv = thermostat.real_trvs[ENTITY_ID]
        switched_off = _reported_state("off", setpoint=off_setpoint)
        switched_on = _reported_state("heat", setpoint=23.0)
        pressed = _reported_state("heat", setpoint=24.0)
        reports = [(switched_off, switched_on), (switched_on, pressed)]
        if switched_off_in_cycle:
            reports.insert(0, (reported_states[ENTITY_ID], switched_off))
        else:
            trv.hvac_mode = "off"
        thermostat.control_queue_task = MagicMock()

        thermostat.ignore_states = True
        for old_state, new_state in reports:
            reported_states[ENTITY_ID] = new_state
            event = MagicMock()
            event.data = {
                "old_state": old_state,
                "new_state": new_state,
                "entity_id": ENTITY_ID,
            }
            event.context = MagicMock()
            await trigger_trv_change(thermostat, event)
        refresh_cached_trv_modes(thermostat)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert thermostat.heat_target_temperature == 24.0
        request.assert_called_once_with(
            thermostat, origin=reported_states[ENTITY_ID].context
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("initial_skipped_by_context", [False, True])
    async def test_wake_up_setpoint_after_cycle_switch_on_is_not_adopted(
        self, thermostat, reported_states, initial_skipped_by_context
    ):
        """Wake-up setpoint transitions after BT switches a head on keep the room target.

        A TRV switched on from off during a cycle can publish an intermediate
        setpoint before waking to another default setpoint, or have its initial
        mode transition dropped under Better Thermostat's context before a
        setpoint report arrives.
        """
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.hvac_mode = HVACMode.OFF
        trv.last_hvac_mode = HVACMode.HEAT
        trv.switched_on_during_cycle = True
        off_state = _reported_state(HVACMode.OFF, setpoint=7.0)
        wake_initial = _reported_state(HVACMode.HEAT, setpoint=7.0)
        wake_jump = _reported_state(HVACMode.HEAT, setpoint=25.5)
        reported_states[ENTITY_ID] = off_state
        thermostat.control_queue_task = MagicMock()

        thermostat.ignore_states = True
        if initial_skipped_by_context:
            context = thermostat.context
            first_old, first_new = off_state, wake_initial
            reported_states[ENTITY_ID] = first_new
            first_event = MagicMock()
            first_event.data = {
                "old_state": first_old,
                "new_state": first_new,
                "entity_id": ENTITY_ID,
            }
            first_event.context = context
            await trigger_trv_change(thermostat, first_event)
            reports = [(wake_initial, wake_jump, context)]
        else:
            reports = [
                (off_state, wake_initial, MagicMock()),
                (wake_initial, wake_jump, MagicMock()),
            ]

        for old_state, new_state, context in reports:
            reported_states[ENTITY_ID] = new_state
            event = MagicMock()
            event.data = {
                "old_state": old_state,
                "new_state": new_state,
                "entity_id": ENTITY_ID,
            }
            event.context = context
            await trigger_trv_change(thermostat, event)

        refresh_cached_trv_modes(thermostat)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        assert thermostat.heat_target_temperature == 19.0
        assert trv.switched_on_during_cycle is False
        request.assert_called_once_with(
            thermostat, origin=reported_states[ENTITY_ID].context
        )

    @pytest.mark.asyncio
    async def test_cycle_switch_on_flag_clears_even_without_held_reports(
        self, thermostat
    ):
        """The cycle switch-on marker resets at cycle end without a held report."""
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.switched_on_during_cycle = True
        trv.unread_report = None

        await read_reports_held_during_cycle(thermostat)

        assert trv.switched_on_during_cycle is False


class TestHeldReportAgainstThePreviousState:
    """A report read at cycle end is judged against the state it replaced."""

    @staticmethod
    async def _report_inside_a_cycle(thermostat, reported_states, previous, setpoint):
        """Let the TRV report ``setpoint`` while a cycle holds the handler off.

        ``previous`` is the state the report replaces. The cycle end then
        reads what the handler held off.
        """
        reported_states[ENTITY_ID] = _reported_state("heat", setpoint=setpoint)
        event = MagicMock()
        event.data = {
            "old_state": previous,
            "new_state": reported_states[ENTITY_ID],
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()
        thermostat.control_queue_task = MagicMock()

        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)
        assert thermostat.real_trvs[ENTITY_ID].report_unread is True
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle"):
            await read_reports_held_during_cycle(thermostat)

    @pytest.mark.asyncio
    async def test_a_device_coming_back_does_not_set_the_room_target(
        self, thermostat, reported_states
    ):
        """A TRV back from an outage inside a cycle leaves the room target alone.

        Its first report after ``unavailable`` carries whatever the device
        holds, such as a default it fell back to. Read outside a cycle, that
        report has no previous setpoint and is not taken as a press; read at
        cycle end it is judged the same way.
        """
        await self._report_inside_a_cycle(
            thermostat,
            reported_states,
            previous=State(ENTITY_ID, STATE_UNAVAILABLE),
            setpoint=16.0,
        )

        assert thermostat.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_the_cycle_a_held_turn_asks_for_answers_the_turn(
        self, thermostat, reported_states
    ):
        """The follow-up cycle names the report the turn came in as its cause."""
        turn = Context(parent_id="the-trigger")
        previous = _reported_state("heat", setpoint=19.0)
        reported_states[ENTITY_ID] = State(
            ENTITY_ID,
            "heat",
            attributes={
                "current_temperature": 18.0,
                "temperature": 23.0,
                "hvac_modes": OFFERED_MODES,
            },
            context=turn,
        )
        event = MagicMock()
        event.data = {
            "old_state": previous,
            "new_state": reported_states[ENTITY_ID],
            "entity_id": ENTITY_ID,
        }
        event.context = turn
        thermostat.control_queue_task = MagicMock()
        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)
        thermostat.ignore_states = False

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        request.assert_called_once_with(thermostat, origin=turn)

    @pytest.mark.asyncio
    async def test_a_knob_turned_inside_the_cycle_sets_the_room_target(
        self, thermostat, reported_states
    ):
        """A TRV that was there before the cycle and was turned in it is a press."""
        await self._report_inside_a_cycle(
            thermostat,
            reported_states,
            previous=_reported_state("heat", setpoint=19.0),
            setpoint=23.0,
        )

        assert thermostat.heat_target_temperature == 23.0

    @pytest.mark.asyncio
    async def test_a_turn_read_at_the_cycle_end_keeps_the_cause_it_was_sent_under(
        self, thermostat, reported_states
    ):
        """The automation behind a turn a cycle held off is still named."""
        thermostat.preset_mgr = PresetManager()
        thermostat.target_changes.start_tracking()
        attribute_changes(thermostat)
        automation = Context(parent_id="the-trigger")
        previous = _reported_state("heat", setpoint=19.0)
        reported_states[ENTITY_ID] = State(
            ENTITY_ID,
            "heat",
            attributes={
                "current_temperature": 18.0,
                "temperature": 23.0,
                "hvac_modes": OFFERED_MODES,
            },
            context=automation,
        )
        event = MagicMock()
        event.data = {
            "old_state": previous,
            "new_state": reported_states[ENTITY_ID],
            "entity_id": ENTITY_ID,
        }
        event.context = automation
        thermostat.control_queue_task = MagicMock()
        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, event)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle"):
            await read_reports_held_during_cycle(thermostat)

        change = thermostat.target_changes.latest
        assert change is not None
        assert change.cause is ChangeCause.TRV
        assert change.actor is ChangeActor.AUTOMATION
        assert change.context_id == automation.id

    @pytest.mark.asyncio
    async def test_a_turn_a_later_report_repeats_keeps_the_turns_cause(
        self, thermostat, reported_states
    ):
        """A report that only repeats the held turn does not take it over."""
        thermostat.preset_mgr = PresetManager()
        thermostat.target_changes.start_tracking()
        attribute_changes(thermostat)
        automation = Context(parent_id="the-trigger")
        previous = _reported_state("heat", setpoint=19.0)
        turned = State(
            ENTITY_ID,
            "heat",
            attributes={
                "current_temperature": 18.0,
                "temperature": 23.0,
                "hvac_modes": OFFERED_MODES,
            },
            context=automation,
        )
        repeated = State(
            ENTITY_ID,
            "heat",
            attributes={
                "current_temperature": 18.5,
                "temperature": 23.0,
                "hvac_modes": OFFERED_MODES,
            },
            context=Context(),
        )
        thermostat.control_queue_task = MagicMock()
        thermostat.ignore_states = True
        for old, new in ((previous, turned), (turned, repeated)):
            reported_states[ENTITY_ID] = new
            event = MagicMock()
            event.data = {"old_state": old, "new_state": new, "entity_id": ENTITY_ID}
            event.context = new.context
            await trigger_trv_change(thermostat, event)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle"):
            await read_reports_held_during_cycle(thermostat)

        change = thermostat.target_changes.latest
        assert change is not None
        assert change.heat_after == 23.0
        assert change.actor is ChangeActor.AUTOMATION
        assert change.context_id == automation.id

    @pytest.mark.asyncio
    async def test_a_turn_hidden_by_a_later_switch_off_keeps_its_cause(
        self, thermostat, reported_states
    ):
        """The automation behind a turn a later off report hides is still named."""
        thermostat.preset_mgr = PresetManager()
        thermostat.target_changes.start_tracking()
        attribute_changes(thermostat)
        automation = Context(parent_id="the-trigger")
        turned = State(
            ENTITY_ID,
            "heat",
            attributes={
                "current_temperature": 18.0,
                "temperature": 23.0,
                "hvac_modes": OFFERED_MODES,
            },
            context=automation,
        )
        thermostat.control_queue_task = MagicMock()
        thermostat.ignore_states = True
        for state in (turned, _reported_state("off", setpoint=23.0)):
            event = MagicMock()
            event.data = {
                "old_state": reported_states[ENTITY_ID],
                "new_state": state,
                "entity_id": ENTITY_ID,
            }
            event.context = state.context
            reported_states[ENTITY_ID] = state
            await trigger_trv_change(thermostat, event)
        assert thermostat.real_trvs[ENTITY_ID].held_turn is not None
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle"):
            await read_reports_held_during_cycle(thermostat)

        assert thermostat.heat_target_temperature == 23.0
        change = thermostat.target_changes.latest
        assert change is not None
        assert change.cause is ChangeCause.TRV
        assert change.actor is ChangeActor.AUTOMATION
        assert change.context_id == automation.id


class TestHeldReportsAcrossAnOutage:
    """Held reports that span a device dropping out and coming back."""

    UNAVAILABLE = State(ENTITY_ID, STATE_UNAVAILABLE)

    @staticmethod
    async def _reports_inside_a_cycle(thermostat, reported_states, states):
        """Let the TRV publish ``states`` in order while a cycle holds it off.

        Each state is reported against the one before it, the first against
        the state the TRV held when the cycle started. The cycle end then
        reads what the handler held off.
        """
        thermostat.control_queue_task = MagicMock()
        thermostat.ignore_states = True
        for state in states:
            previous = reported_states[ENTITY_ID]
            reported_states[ENTITY_ID] = state
            event = MagicMock()
            event.data = {
                "old_state": previous,
                "new_state": state,
                "entity_id": ENTITY_ID,
            }
            event.context = MagicMock()
            with patch(
                "custom_components.better_thermostat.events.trv.request_control_cycle"
            ):
                await trigger_trv_change(thermostat, event)
        thermostat.ignore_states = False
        with patch(f"{_CTRL}.request_control_cycle"):
            await read_reports_held_during_cycle(thermostat)

    @pytest.mark.asyncio
    async def test_a_return_after_an_earlier_report_does_not_set_the_room_target(
        self, thermostat, reported_states
    ):
        """A device that reported, dropped out and came back is read as a return.

        The report before the outage does not make the device's state after it
        a press: the value it came back with is whatever the device holds.
        """
        await self._reports_inside_a_cycle(
            thermostat,
            reported_states,
            [
                _reported_state("heat", setpoint=19.0),
                self.UNAVAILABLE,
                _reported_state("heat", setpoint=16.0),
            ],
        )

        assert thermostat.heat_target_temperature == 19.0

    @pytest.mark.asyncio
    async def test_a_knob_turned_after_the_return_sets_the_room_target(
        self, thermostat, reported_states
    ):
        """A setpoint changed at the device after it came back is a press."""
        reported_states[ENTITY_ID] = self.UNAVAILABLE

        await self._reports_inside_a_cycle(
            thermostat,
            reported_states,
            [
                _reported_state("heat", setpoint=16.0),
                _reported_state("heat", setpoint=23.0),
            ],
        )

        assert thermostat.heat_target_temperature == 23.0

    @pytest.mark.asyncio
    async def test_a_report_after_the_return_that_keeps_the_setpoint_is_no_press(
        self, thermostat, reported_states
    ):
        """A second report carrying the value the device came back with is no press."""
        reported_states[ENTITY_ID] = self.UNAVAILABLE
        returned = _reported_state("heat", setpoint=16.0)
        settled = State(
            ENTITY_ID,
            "heat",
            attributes={**returned.attributes, "current_temperature": 18.5},
        )

        await self._reports_inside_a_cycle(
            thermostat, reported_states, [returned, settled]
        )

        assert thermostat.heat_target_temperature == 19.0


class TestALockedPressHeldDuringACycle:
    """A press at a child-locked TRV that the cycle held off is turned back."""

    @staticmethod
    def _lock(thermostat):
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.advanced["child_lock"] = True
        trv.unread_report = UnreadReport(state_before=None, hvac_mode_before=None)
        return trv

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "published",
        [
            pytest.param(_reported_state("heat", setpoint=25.0), id="setpoint_up"),
            pytest.param(_reported_state("heat", setpoint=16.0), id="setpoint_down"),
            pytest.param(_reported_state("off"), id="mode"),
        ],
    )
    async def test_a_locked_press_requests_a_cycle(
        self, thermostat, reported_states, published
    ):
        """The next cycle drives the device back without waiting for a tick."""
        self._lock(thermostat)
        reported_states[ENTITY_ID] = published

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        request.assert_called_once_with(
            thermostat, origin=reported_states[ENTITY_ID].context
        )
        assert thermostat.heat_target_temperature == 19.0
        assert thermostat.bt_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "published",
        [
            pytest.param(_reported_state("heat", setpoint=19.0), id="its_own_write"),
            pytest.param(_reported_state("heat", setpoint=19.2), id="within_a_step"),
        ],
    )
    async def test_a_locked_device_holding_the_write_requests_none(
        self, thermostat, reported_states, published
    ):
        """A locked device that reports what it was sent needs no cycle."""
        self._lock(thermostat)
        reported_states[ENTITY_ID] = published

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        request.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_lagging_report_of_a_pending_write_requests_none(
        self, thermostat, reported_states
    ):
        """A report of the value before an unconfirmed write is not a press."""
        trv = self._lock(thermostat)
        trv.remember_setpoint_confirmed(19.0)
        trv.commanded_setpoint = 22.0
        trv.target_temperature_received = False
        reported_states[ENTITY_ID] = _reported_state("heat", setpoint=19.0)

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        request.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_lagging_report_of_a_pending_mode_requests_none(
        self, thermostat, reported_states
    ):
        """A report of the mode before an unconfirmed mode command is not a press."""
        trv = self._lock(thermostat)
        trv.last_hvac_mode = "off"
        trv.system_mode_received = False
        reported_states[ENTITY_ID] = _reported_state("heat")

        with patch(f"{_CTRL}.request_control_cycle") as request:
            await read_reports_held_during_cycle(thermostat)

        request.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pressed_to", "requested"),
        [
            pytest.param(24.0, True, id="one_step_below_the_held_target"),
            pytest.param(24.5, False, id="the_held_target"),
        ],
    )
    async def test_a_dual_role_device_compares_cooling_writes_as_it_holds_them(
        self, thermostat, reported_states, pressed_to, requested
    ):
        """A locked reversible unit reads a press against its grid.

        The cooling target 24.3 is held as 24.5 on a 0.5 grid, so a press to
        24.0 is one step away from what the device was sent, and 24.5 is the
        write itself.
        """
        trv = self._lock(thermostat)
        trv.commanded_setpoint = 21.0
        trv.last_hvac_mode = "cool"
        thermostat.cool_target_temperature = 24.3
        state = _reported_state("cool", setpoint=pressed_to)
        reported_states[ENTITY_ID] = state

        with (
            patch(f"{_CTRL}.dual_role_entity_id", return_value=ENTITY_ID),
            patch(f"{_COOLER}.last_sent_cooler_temperature", return_value=24.3),
        ):
            moved = _locked_device_moved(thermostat, ENTITY_ID, trv, state)

        assert moved is requested

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pressed_to", "requested"),
        [
            pytest.param(76.0, True, id="one_degree_above_the_write"),
            pytest.param(75.0, False, id="the_write"),
        ],
    )
    async def test_a_fahrenheit_dual_role_device_compares_on_the_cooling_grid(
        self, thermostat, reported_states, pressed_to, requested
    ):
        """A locked reversible unit without a published step reads whole °F.

        The cooling channel sends a cool target of 24 °C as 75 °F and caches
        the 23.89 °C it sent. A press to 76 °F, 24.44 °C, is a whole degree
        away from that write, and it lies within half a Celsius degree of the
        24 °C the cache would round to on the room's own 0.5 °C grid.
        """
        thermostat.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        trv = self._lock(thermostat)
        trv.commanded_setpoint = 21.0
        trv.last_hvac_mode = "cool"
        thermostat.cool_target_temperature = 24.0
        state = _reported_state("cool", setpoint=pressed_to)
        reported_states[ENTITY_ID] = state

        with (
            patch(f"{_CTRL}.dual_role_entity_id", return_value=ENTITY_ID),
            patch(
                f"{_COOLER}.last_sent_cooler_temperature",
                return_value=(75.0 - 32.0) * 5.0 / 9.0,
            ),
        ):
            moved = _locked_device_moved(thermostat, ENTITY_ID, trv, state)

        assert moved is requested

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("held_mode", "requested"),
        [
            pytest.param("cool", False, id="the_cooling_command"),
            pytest.param("heat", True, id="the_idle_heating_command"),
        ],
    )
    async def test_a_cooled_dual_role_device_is_held_to_the_cooling_command(
        self, thermostat, reported_states, held_mode, requested
    ):
        """A locked reversible unit the cooling channel drives holds its mode.

        The cooling channel owns the device and last sent it cool, while the
        heating channel's own mode command is still heat. A device holding
        cool holds what it was sent and needs no cycle; one holding heat was
        turned away from the cooling command and is turned back.
        """
        trv = self._lock(thermostat)
        trv.last_hvac_mode = "heat"
        trv.commanded_setpoint = 19.0
        thermostat.cooler_entity_id = ENTITY_ID
        thermostat._cooler_last_sent = {
            "hvac_mode_decided": HVACMode.COOL,
            "hvac_mode": SentCommand(HVACMode.COOL, 1.0),
            "temperature": SentCommand(25.0, 1.0),
        }
        state = _reported_state(held_mode, setpoint=25.0)

        moved = _locked_device_moved(thermostat, ENTITY_ID, trv, state)

        assert moved is requested

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("setpoint", "requested"),
        [
            pytest.param(19.0, False, id="holding_the_write"),
            pytest.param(25.0, True, id="setpoint_pressed"),
        ],
    )
    async def test_an_operating_unknown_report_is_read_for_its_setpoint_only(
        self, thermostat, reported_states, setpoint, requested
    ):
        """A model that reports an operating device as unknown names no mode.

        The report is read, since the model says the device operates, but
        unknown is not a mode the device was turned to; only a setpoint it
        was not sent asks for the cycle that turns it back.
        """
        self._lock(thermostat)
        reported_states[ENTITY_ID] = _reported_state(STATE_UNKNOWN, setpoint=setpoint)

        with (
            patch(
                "custom_components.better_thermostat.model_fixes.model_quirks."
                "trv_state_unknown_as_available",
                return_value=True,
            ),
            patch(f"{_CTRL}.request_control_cycle") as request,
        ):
            await read_reports_held_during_cycle(thermostat)

        assert request.called is requested


class TestHeldCoolingTurn:
    """A turn at a reversible unit the cooling channel drives, read at cycle end."""

    def _cool(self, thermostat, cooling_target: float) -> Trv:
        """Let the cooling channel drive the TRV, holding ``cooling_target``."""
        thermostat.cooler_entity_id = ENTITY_ID
        thermostat._cooler_last_sent = {
            "hvac_mode_decided": HVACMode.COOL,
            "hvac_mode": SentCommand(HVACMode.COOL, 1.0),
            "temperature": SentCommand(cooling_target, 1.0),
        }
        thermostat.cool_target_temperature = cooling_target
        thermostat.cool_min_temperature = None
        thermostat.cool_max_temperature = None
        thermostat._clamp_inbound_cool_target = lambda value: (
            BetterThermostat._clamp_inbound_cool_target(thermostat, value)
        )
        thermostat._enforce_heat_below_cool = lambda **kwargs: (
            BetterThermostat._enforce_heat_below_cool(thermostat, **kwargs)
        )
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.hvac_mode = "cool"
        trv.last_hvac_mode = "cool"
        trv.hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL]
        return trv

    @staticmethod
    def _turn(old_state: State, new_state: State):
        """Build the event a turn at the device reaches the handler as."""
        event = MagicMock()
        event.data = {
            "old_state": old_state,
            "new_state": new_state,
            "entity_id": ENTITY_ID,
        }
        event.context = MagicMock()  # differs from thermostat.context
        return event

    @pytest.mark.asyncio
    async def test_a_turn_the_cooling_target_already_holds_is_corrected(
        self, thermostat, reported_states
    ):
        """A turn adopted at the cooling target it already had requests a cycle.

        The unit carries both roles and cools, with the cooling target one
        step above the heating target. Its setpoint is turned inside a cycle
        below the heating target, so the room adopts the turn at the cooling
        target it already holds. The unit holds the turn, and the cycle
        requested at the end is what writes the target back.
        """
        cooling_target, turned_to = 19.5, 18.0
        trv = self._cool(thermostat, cooling_target)
        previous = _reported_state("cool", setpoint=cooling_target)
        turned = _reported_state("cool", setpoint=turned_to)
        reported_states[ENTITY_ID] = turned
        thermostat.control_queue_task = asyncio.Queue(maxsize=1)

        thermostat.ignore_states = True
        await trigger_trv_change(thermostat, self._turn(previous, turned))
        assert trv.report_unread is True
        thermostat.ignore_states = False
        await read_reports_held_during_cycle(thermostat)

        assert thermostat.cool_target_temperature == cooling_target
        assert thermostat.heat_target_temperature == 19.0
        assert thermostat.control_queue_task.qsize() == 1

    @pytest.mark.asyncio
    async def test_the_same_turn_after_the_write_back_is_a_turn_again(
        self, thermostat, reported_states
    ):
        """A turn repeated once the cooling target is written back is not an echo.

        The first turn is adopted at the cooling target it already had, and
        the cooling channel writes that target back over it. Turning the unit
        to the same value again is a new turn, and it asks for the cycle that
        writes the target back once more.
        """
        cooling_target, turned_to = 19.5, 18.0
        self._cool(thermostat, cooling_target)
        thermostat.control_queue_task = asyncio.Queue(maxsize=1)
        held = _reported_state("cool", setpoint=cooling_target)
        turned = _reported_state("cool", setpoint=turned_to)

        reported_states[ENTITY_ID] = turned
        await trigger_trv_change(thermostat, self._turn(held, turned))
        assert thermostat.control_queue_task.qsize() == 1
        thermostat.control_queue_task.get_nowait()
        thermostat._cooler_last_sent["temperature"] = SentCommand(cooling_target, 2.0)
        reported_states[ENTITY_ID] = held
        await trigger_trv_change(thermostat, self._turn(turned, held))
        assert thermostat.control_queue_task.empty()

        reported_states[ENTITY_ID] = turned
        await trigger_trv_change(thermostat, self._turn(held, turned))

        assert thermostat.control_queue_task.qsize() == 1
