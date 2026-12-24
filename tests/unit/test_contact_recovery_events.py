"""The contact events of a room feed one recovery, whatever delays they carry."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import Event, EventStateChangedData, State
import pytest

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.events.contact import (
    DOOR,
    WINDOW,
    ContactRole,
    _settle_contact_region,
    set_window_detection,
    trigger_contact_change,
)
from custom_components.better_thermostat.utils.thermal_learning import (
    HeatingPowerTracker,
)
from tests.factories import ThermostatStandIn, make_state

MINUTE = 60.0
SENSORS = {WINDOW: "binary_sensor.window", DOOR: "binary_sensor.door"}


class Contacts:
    """A room with a window and a door contact on a clock the test moves."""

    def __init__(self, *, open_delay: float = 0.0, close_delay: float = 0.0) -> None:
        self.states = {
            entity_id: State(entity_id, "off") for entity_id in SENSORS.values()
        }
        bt = ThermostatStandIn()
        bt.device_name = "Test BT"
        bt.clock = FakeClock(monotonic_value=0.0)
        bt.kernel_state = make_state()
        bt.hass.states.get.side_effect = self.states.get
        bt.window_sensor_entity_id = SENSORS[WINDOW]
        bt.door_sensor_entity_id = SENSORS[DOOR]
        bt.window_open_delay_seconds = bt.door_open_delay_seconds = open_delay
        bt.window_close_delay_seconds = bt.door_close_delay_seconds = close_delay
        bt.window_queue_task = asyncio.Queue()
        bt.door_queue_task = asyncio.Queue()
        bt.control_queue_task = asyncio.Queue(maxsize=1)
        bt.in_maintenance = False
        bt._heating_tracker = HeatingPowerTracker()
        bt.async_write_ha_state = MagicMock()
        self.bt = bt

    async def report(self, role: ContactRole, word: str, *, at_minute: float) -> None:
        """Let the contact report ``word`` and move the clock there first."""
        self.move_to(at_minute)
        entity_id = SENSORS[role]
        old, self.states[entity_id] = self.states[entity_id], State(entity_id, word)
        event = Event(
            EVENT_STATE_CHANGED,
            EventStateChangedData(
                entity_id=entity_id, old_state=old, new_state=self.states[entity_id]
            ),
        )
        await trigger_contact_change(self.bt, role, event)

    def lose(self, role: ContactRole) -> None:
        """Lose the contact without an event: the event is still on its way."""
        entity_id = SENSORS[role]
        self.states[entity_id] = State(entity_id, STATE_UNAVAILABLE)

    async def settle(self, role: ContactRole, *, at_minute: float) -> None:
        """Let the settle worker read the region once its delay has run out."""
        self.move_to(at_minute)
        await _settle_contact_region(self.bt, role)

    def move_to(self, minute: float) -> None:
        """Move the clock forward to ``minute``."""
        self.bt.clock.advance(minute * MINUTE - self.bt.clock.monotonic())

    def held_at(self, minute: float) -> bool:
        """Return whether the airing holds learning at ``minute``."""
        self.move_to(minute)
        return self.bt.airing_holds_learning


@pytest.mark.asyncio
async def test_the_delays_change_what_counts_and_not_how_long():
    """An opening is timed by the contact, not by when the heating reacts.

    Open from minute 0 to 40 with an open delay of 10 and a close delay of
    5 minutes: the recovery ends at minute 80.
    """
    room = Contacts(open_delay=10 * MINUTE, close_delay=5 * MINUTE)
    await room.report(WINDOW, "on", at_minute=0)
    assert room.held_at(1)
    await room.settle(WINDOW, at_minute=10)
    await room.report(WINDOW, "off", at_minute=40)
    await room.settle(WINDOW, at_minute=45)

    assert room.held_at(79)
    assert not room.held_at(81)


@pytest.mark.asyncio
async def test_an_opening_within_the_open_delay_leaves_no_recovery():
    """The delay names what is too short to count."""
    room = Contacts(open_delay=10 * MINUTE)
    await room.report(WINDOW, "on", at_minute=0)
    await room.report(WINDOW, "off", at_minute=2)

    assert not room.held_at(2)


@pytest.mark.asyncio
async def test_a_window_and_a_door_make_one_opening():
    """The room is open from the first contact that opens to the last that closes.

    Window from 0 to 30, door from 20 to 50: 50 minutes of recovery.
    """
    room = Contacts()
    await room.report(WINDOW, "on", at_minute=0)
    await room.report(DOOR, "on", at_minute=20)
    await room.report(WINDOW, "off", at_minute=30)
    assert room.held_at(49)
    await room.report(DOOR, "off", at_minute=50)

    assert room.held_at(99)
    assert not room.held_at(101)


@pytest.mark.asyncio
async def test_a_lost_contact_does_not_make_the_other_ones_opening_unknown():
    """A door sensor with an empty battery leaves the window's length known."""
    room = Contacts()
    await room.report(DOOR, "unavailable", at_minute=0)
    await room.report(WINDOW, "on", at_minute=5)
    await room.report(WINDOW, "off", at_minute=25)

    assert room.held_at(44)
    assert not room.held_at(46)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_window_detection_switch_does_not_restart_an_opening(enabled):
    """The window stands open, whatever the heating makes of it.

    The switch is used at minute 20 of an opening of 40 minutes. The close
    counts from the contact with the switch on or off.
    """
    room = Contacts(open_delay=MINUTE)
    if enabled:
        await set_window_detection(room.bt, False)
    await room.report(WINDOW, "on", at_minute=0)
    await room.settle(WINDOW, at_minute=1)
    room.move_to(20)
    await set_window_detection(room.bt, enabled)
    await room.report(WINDOW, "off", at_minute=40)

    assert room.held_at(79)
    assert not room.held_at(81)


@pytest.mark.asyncio
async def test_a_contact_that_comes_back_open_has_an_unknown_length():
    """It was open for a while before it could say so."""
    room = Contacts()
    await room.report(WINDOW, "unavailable", at_minute=0)
    await room.report(WINDOW, "on", at_minute=5)
    await room.report(WINDOW, "off", at_minute=10)

    assert room.held_at(129)
    assert not room.held_at(131)
