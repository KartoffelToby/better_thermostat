"""Nothing is learned while a contact is open or the room recovers from it.

After a window closes, the warm walls heat the air back up. The rooms here
follow the airing measured on a live system: open for 81 minutes, 18.2 °C
when the window closed and 21.6 °C 22 minutes later, with the heating
running from the moment it closed.
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import State
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.utils.scheduler import request_control_cycle

from .conftest import (
    BT_ENTITY,
    WINDOW_ID,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV

HEATING_POWER = 0.0062
HEAT_LOSS = 0.0031
AIRING_HOLD = "learning_held_by_airing"


class Room:
    """A thermostat on a clock the test moves, read once per control cycle."""

    def __init__(self, hass, bt, entry) -> None:
        self.hass = hass
        self.bt = bt
        self.entry = entry
        self.clock = FakeClock(
            now_value=bt.clock.now(), monotonic_value=bt.clock.monotonic()
        )
        bt.clock = self.clock

    def _idle(self) -> bool:
        return (
            self.bt.control_cycle_started_monotonic is None
            and self.bt.control_queue_task.empty()
            and not self.bt.ignore_states
        )

    async def cycle(self, minutes: float, temperature: float) -> None:
        """Move on by ``minutes``, let the room read ``temperature``, run a cycle."""
        assert await wait_for(self.hass, self._idle)
        self.clock.advance(minutes * 60.0)
        # The sensor's debounce runs on Home Assistant's clock, which stands
        # still here: the last reading is as old as the thermostat's clock says.
        self.bt.last_external_sensor_change = dt_util.now() - timedelta(hours=1)
        set_room_sensor(self.hass, temperature)
        assert await wait_for(
            self.hass, lambda: round(self.bt.room_temperature, 2) == temperature
        )
        request_control_cycle(self.bt)
        assert await wait_for(
            self.hass,
            lambda: (
                self.bt.kernel_state.last_control_monotonic == self.clock.monotonic()
                and self._idle()
            ),
        )

    async def report_window(self, state: str) -> None:
        """Let the window contact report ``state`` and wait for the region."""
        assert await wait_for(self.hass, self._idle)
        self.hass.states.async_set(WINDOW_ID, state)
        assert await wait_for(
            self.hass, lambda: self.bt.window_open is (state == "on") and self._idle()
        )

    async def air(self) -> None:
        """Open the window for 81 minutes: 20.9 °C falls to 18.2 °C."""
        await self.report_window("on")
        for minutes, temperature in ((20, 20.2), (30, 19.3), (31, 18.2)):
            await self.cycle(minutes, temperature)
        await self.report_window("off")

    async def warm_up_from_the_walls(self) -> None:
        """Heat from the moment of closing: 21.6 °C after 22 minutes, then a fall."""
        for minutes, temperature in (
            (0, 18.2),
            (5, 19.4),
            (6, 20.6),
            (11, 21.6),
            (5, 21.4),
        ):
            await self.cycle(minutes, temperature)

    async def heat(self, *, start: float, peak: float, minutes: float) -> None:
        """Run one heating cycle: from ``start`` to ``peak`` in ``minutes``, a fall."""
        await self.cycle(5, start)
        await self.cycle(minutes, peak)
        await self.cycle(5, round(peak - 0.2, 1))

    @property
    def shown(self) -> list[str]:
        """Return the overrides the thermostat shows."""
        state = self.hass.states.get(BT_ENTITY)
        assert state is not None
        return state.attributes["active_overrides"]


async def _room(hass, *, window: str | None = "off", temperature: float = 20.9) -> Room:
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, temperature)
    if window is not None:
        hass.states.async_set(WINDOW_ID, window)
    entry: MockConfigEntry = make_entry(
        GENERIC_HEAT_TRV, with_window=window is not None
    )
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    bt.heating_power = HEATING_POWER
    bt.heat_loss_rate = HEAT_LOSS
    await bt.async_set_temperature(temperature=21.0)
    room = Room(hass, bt, entry)
    await room.cycle(5, temperature)
    return room


async def test_the_measured_airing_leaves_the_heating_power_unchanged(hass):
    """The walls' heat after the airing is not taken for the radiator's."""
    room = await _room(hass)

    await room.air()
    await room.warm_up_from_the_walls()

    assert room.bt.heating_power == HEATING_POWER
    assert room.bt.heat_loss_rate == HEAT_LOSS


async def test_a_cycle_that_starts_in_the_recovery_teaches_nothing(hass):
    """Its start was measured in air the walls were heating.

    The cycle starts 80 minutes after an airing of 81 minutes and ends ten
    minutes after the recovery. The next one is learned.
    """
    room = await _room(hass)
    await room.air()
    await room.cycle(75, 21.6)

    await room.heat(start=20.0, peak=21.6, minutes=11)
    assert room.bt.heating_power == HEATING_POWER

    await room.heat(start=20.0, peak=21.6, minutes=100)
    assert room.bt.heating_power > HEATING_POWER


async def test_an_idle_stretch_in_the_recovery_teaches_no_heat_loss(hass):
    """A room that cools between warm walls does not cool as it does at rest.

    The first stretch starts in the recovery and ends with it, the second
    one starts after it.
    """
    room = await _room(hass)
    await room.air()
    await room.cycle(10, 22.0)
    await room.cycle(60, 21.4)
    await room.cycle(10, 19.0)
    assert room.bt.heat_loss_rate == HEAT_LOSS

    await room.cycle(5, 22.0)
    await room.cycle(60, 21.4)
    await room.cycle(5, 19.0)
    assert room.bt.heat_loss_rate > HEAT_LOSS


async def test_the_rule_holds_with_window_detection_off(hass):
    """The heating ignores the window then; the walls and the contact do not."""
    room = await _room(hass)
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.bt_test_window_detection"},
        blocking=True,
    )

    await room.air()
    await room.warm_up_from_the_walls()

    assert room.bt.heating_power == HEATING_POWER
    assert room.bt.heat_loss_rate == HEAT_LOSS


async def test_a_room_without_a_contact_learns_the_same_rise(hass):
    """Nothing tells such a room that it was aired."""
    room = await _room(hass, window=None)
    await room.cycle(60, 18.2)

    await room.warm_up_from_the_walls()

    assert room.bt.heating_power > HEATING_POWER
    assert room.shown == []


async def test_the_thermostat_shows_the_hold_until_the_room_has_recovered(hass):
    """The user sees that the learners are silent, and when they are back."""
    room = await _room(hass)
    assert room.shown == []

    await room.report_window("on")
    await room.cycle(30, 19.0)
    assert room.shown == [AIRING_HOLD]

    await room.report_window("off")
    await room.cycle(29, 20.5)
    assert room.shown == [AIRING_HOLD]

    await room.cycle(2, 20.8)
    assert room.shown == []


@pytest.mark.parametrize("lost_state", ["unavailable", "unknown"])
async def test_a_contact_lost_while_open_gets_the_longest_recovery(hass, lost_state):
    """The window counts as closed for the heating, but when it closes is not seen."""
    room = await _room(hass)
    await room.report_window("on")
    await room.cycle(5, 20.0)

    await room.report_window(lost_state)

    await room.cycle(119, 20.5)
    assert room.shown == [AIRING_HOLD]
    await room.cycle(2, 20.8)
    assert room.shown == []


async def test_a_contact_lost_while_closed_holds_nothing(hass):
    """An empty battery must not silence the learners of a closed room."""
    room = await _room(hass)

    hass.states.async_set(WINDOW_ID, "unavailable")
    await room.cycle(5, 20.5)
    assert room.shown == []

    hass.states.async_set(WINDOW_ID, "off")
    await room.cycle(5, 20.8)
    assert room.shown == []


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param({"window_open": True}, id="in_an_opening"),
        pytest.param({"active_overrides": [AIRING_HOLD]}, id="in_a_recovery"),
    ],
)
async def test_a_restart_in_an_airing_gets_the_longest_recovery(hass, stored):
    """How long the window was open before the restart is not known."""
    mock_restore_cache(hass, [State(BT_ENTITY, "heat", stored)])
    room = await _room(hass)

    await room.cycle(110, 20.5)
    assert room.shown == [AIRING_HOLD]
    await room.cycle(10, 20.8)
    assert room.shown == []


async def test_a_window_open_at_the_start_gets_the_longest_recovery(hass):
    """It may have been open for hours before the thermostat started."""
    room = await _room(hass, window="on")
    assert room.shown == [AIRING_HOLD]

    await room.report_window("off")
    await room.cycle(119, 20.5)
    assert room.shown == [AIRING_HOLD]
    await room.cycle(2, 20.8)
    assert room.shown == []


async def test_a_restart_in_a_closed_room_holds_nothing(hass):
    """Without a sign of an airing the learners go on after the restart."""
    mock_restore_cache(
        hass, [State(BT_ENTITY, "heat", {"window_open": False, "active_overrides": []})]
    )
    room = await _room(hass)

    assert room.shown == []


async def test_a_stored_airing_of_a_removed_contact_holds_nothing(hass):
    """A room whose window sensor was taken out of the settings learns again."""
    mock_restore_cache(hass, [State(BT_ENTITY, "heat", {"window_open": True})])
    room = await _room(hass, window=None)

    assert room.shown == []


async def test_the_hold_disappears_within_a_minute_of_the_recovery(hass):
    """A room that stands still changes nothing else that would publish it."""
    room = await _room(hass)
    await room.report_window("on")
    await room.cycle(5, 20.5)
    await room.report_window("off")
    await room.cycle(14, 20.5)
    await room.bt._availability_tick()
    assert room.shown == [AIRING_HOLD]

    room.clock.advance(61.0)
    await room.bt._availability_tick()
    assert room.shown == []
