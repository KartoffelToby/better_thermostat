"""An airing as a running thermostat shows it.

The **Airing** sensor and the thermostat's ``airing`` attribute follow the
window contact at once, whatever the window delays and the Window Detection
switch say, and call the airing finished once the open window only costs heat.
"""

from datetime import timedelta
import math
import time

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm.control_mode import LADDER_TICK_S
from custom_components.better_thermostat.utils.const import (
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
)

from .conftest import (
    BT_ENTITY,
    OUTDOOR_ID,
    WINDOW_ID,
    build_devices,
    make_entry,
    set_room_humidity,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV

AIRING = "sensor.bt_test_airing"
DOOR_ID = "binary_sensor.door"


async def observations_taken(hass, *thermostats) -> None:
    """Wait until every thermostat has worked off what was reported to it.

    A report and a tick are handled in tasks the thermostat owns, which
    ``async_block_till_done`` does not wait for.
    """
    await hass.async_block_till_done()
    assert await wait_for(hass, lambda: not any(bt._owned_tasks for bt in thermostats))
    await hass.async_block_till_done()


class Room:
    """A running thermostat whose minutes pass when the test says so.

    Its clock starts on a whole second. Minutes added to a fraction are
    rounded, and a limit reached to the second would then be missed on some
    machines.
    """

    def __init__(self, hass, bt) -> None:
        self.hass = hass
        self.bt = bt
        self.start = dt_util.utcnow()
        self.elapsed = 0.0
        self.clock = FakeClock(
            monotonic_value=float(math.ceil(time.monotonic())), now_value=self.start
        )
        bt.clock = self.clock

    async def let_pass(self, minutes: int) -> None:
        """Let the minutes pass one by one, with the tick each of them brings."""
        for _ in range(minutes):
            self.clock.advance(LADDER_TICK_S)
            self.elapsed += LADDER_TICK_S
            async_fire_time_changed(
                self.hass, self.start + timedelta(seconds=self.elapsed + 1)
            )
            await self.settle()

    async def settle(self) -> None:
        """Let the thermostat take what was reported."""
        await observations_taken(self.hass, self.bt)

    async def contact(self, entity_id: str, state: str) -> None:
        """Report a contact and let the thermostat take it."""
        self.hass.states.async_set(entity_id, state)
        await self.settle()

    @property
    def phase(self) -> str:
        """The phase the sensor and the thermostat both show."""
        shown = self.hass.states.get(AIRING).state
        assert self.hass.states.get(BT_ENTITY).attributes["airing"] == shown
        return shown

    @property
    def details(self) -> dict[str, object]:
        """The attributes of the sensor that tell about the airing."""
        attributes = self.hass.states.get(AIRING).attributes
        return {key: attributes[key] for key in ("reason", "started_at", "finished_at")}


async def _room(hass, *, window="off", outdoor=None, humidity=None, **settings) -> Room:
    await build_devices(hass, GENERIC_HEAT_TRV)
    if humidity is not None:
        set_room_humidity(hass, humidity)
    set_room_sensor(hass, 19.0)
    hass.states.async_set(WINDOW_ID, window)
    if outdoor is not None:
        hass.states.async_set(OUTDOOR_ID, str(outdoor), {"unit_of_measurement": "°C"})
    template = make_entry(
        GENERIC_HEAT_TRV,
        with_window=True,
        with_humidity=humidity is not None,
        with_outdoor_sensor=outdoor is not None,
        off_temperature=20,
    )
    entry = MockConfigEntry(
        domain=template.domain,
        version=template.version,
        title=template.title,
        data={**template.data, **settings},
    )
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await hass.async_block_till_done()
    return Room(hass, bt)


@pytest.mark.parametrize("delay", [0, 600])
async def test_the_airing_follows_the_contact_and_not_the_window_delays(hass, delay):
    """Opening and closing show at once, whatever delay the heating waits out."""
    delays = {CONF_WINDOW_OFF_DELAY: delay, CONF_WINDOW_OFF_DELAY_AFTER: delay}
    room = await _room(hass, **delays)
    assert room.phase == "closed"
    assert room.details == {"reason": None, "started_at": None, "finished_at": None}

    await room.contact(WINDOW_ID, "on")
    assert room.phase == "airing"
    assert room.details == {
        "reason": None,
        "started_at": room.start.isoformat(),
        "finished_at": None,
    }

    await room.contact(WINDOW_ID, "off")
    assert room.phase == "closed"
    assert room.details == {"reason": None, "started_at": None, "finished_at": None}


async def test_an_airing_is_finished_by_time(hass):
    """At 0 °C outside ten minutes are enough, and the sensor says why."""
    room = await _room(hass, outdoor=0.0)
    await room.contact(WINDOW_ID, "on")

    await room.let_pass(9)
    assert room.phase == "airing"
    await room.let_pass(1)

    assert room.phase == "finished"
    assert room.details == {
        "reason": "time",
        "started_at": room.start.isoformat(),
        "finished_at": (room.start + timedelta(minutes=10)).isoformat(),
    }


async def test_an_airing_is_finished_once_the_moisture_is_out(hass):
    """The humidity goes on past the time limit and ends the airing itself."""
    room = await _room(hass, outdoor=0.0, humidity=80)
    await room.contact(WINDOW_ID, "on")

    for relative_humidity in range(76, 31, -4):
        set_room_humidity(hass, relative_humidity)
        await room.let_pass(1)
    assert room.phase == "airing"

    await room.let_pass(8)
    assert room.phase == "finished"
    assert room.details["reason"] == "humidity"


async def test_a_temperature_report_leaves_the_humidity_to_the_tick(hass):
    """A report of either sensor may be ahead of the other one's."""
    room = await _room(hass, outdoor=15.0, humidity=80)
    await room.contact(WINDOW_ID, "on")
    set_room_humidity(hass, 40)
    await room.let_pass(1)
    set_room_humidity(hass, 25)
    await room.let_pass(7)

    room.clock.advance(90)
    set_room_humidity(hass, 26)
    set_room_sensor(hass, 18.5)
    await room.settle()
    assert room.phase == "airing"

    await room.let_pass(1)
    assert room.phase == "finished"
    assert room.details["reason"] == "humidity"


@pytest.mark.parametrize(
    ("before", "broken"), [(50, 130), (50, 100.5), (80, -5), (80, "wet")]
)
async def test_a_humidity_no_room_can_have_is_no_reading(hass, before, broken):
    """A fall to or from such a value is none, so the time limit decides."""
    room = await _room(hass, outdoor=0.0, humidity=before)
    await room.contact(WINDOW_ID, "on")
    if before == 50:
        set_room_humidity(hass, broken)
        await room.let_pass(1)
        set_room_humidity(hass, before)
        await room.let_pass(9)
    else:
        await room.let_pass(9)
        set_room_humidity(hass, broken)
        await room.let_pass(1)

    assert room.phase == "finished"
    assert room.details["reason"] == "time"


async def test_a_thermostat_that_is_off_finishes_no_airing(hass):
    """An open window costs no heat while the thermostat is off."""
    room = await _room(hass, outdoor=0.0)
    await room.bt.async_set_hvac_mode("off")
    await room.contact(WINDOW_ID, "on")

    await room.let_pass(30)
    assert room.phase == "airing"

    await room.bt.async_set_hvac_mode("heat")
    await room.let_pass(1)
    assert room.phase == "finished"


async def test_an_airing_in_summer_is_finished_once_the_room_calls_for_heat(hass):
    """The minutes count from the opening, also those without a call for heat."""
    room = await _room(hass, outdoor=15.0)
    threshold = "number.bt_test_outdoor_temperature_threshold"

    async def set_threshold(value: int) -> None:
        await hass.services.async_call(
            "number", "set_value", {"entity_id": threshold, "value": value}
        )
        assert await wait_for(hass, lambda: room.bt.call_for_heat is (value > 15))

    await set_threshold(10)
    await room.contact(WINDOW_ID, "on")
    await room.let_pass(31)
    assert room.phase == "airing"

    await set_threshold(20)
    await room.let_pass(1)
    assert room.phase == "finished"
    assert room.details["started_at"] == room.start.isoformat()


async def test_the_window_detection_switch_does_not_reach_the_airing(hass):
    """The open window costs heat whether or not it stops the heating."""
    room = await _room(hass, outdoor=0.0)
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.bt_test_window_detection"},
        blocking=True,
    )
    await room.contact(WINDOW_ID, "on")
    assert room.phase == "airing"

    await room.let_pass(10)
    assert room.phase == "finished"

    await room.contact(WINDOW_ID, "off")
    assert room.phase == "closed"


async def test_an_open_door_is_no_airing(hass):
    """A door leads into the house and airs nothing."""
    hass.states.async_set(DOOR_ID, "off")
    room = await _room(hass, outdoor=0.0, door_sensors=DOOR_ID)

    await room.contact(DOOR_ID, "on")
    assert hass.states.get(BT_ENTITY).attributes["door_open"] is True
    await room.let_pass(15)
    assert room.phase == "closed"


async def test_a_lost_contact_ends_the_airing(hass):
    """A contact that is gone counts as closed here as it does for the heating."""
    room = await _room(hass, outdoor=0.0)
    await room.contact(WINDOW_ID, "on")
    assert room.phase == "airing"

    await room.contact(WINDOW_ID, STATE_UNAVAILABLE)
    assert room.phase == "closed"


async def test_a_window_open_at_startup_starts_an_airing_there(hass):
    """How long the window was open before the start is not known."""
    before = dt_util.utcnow()
    room = await _room(hass, window="on", outdoor=0.0)

    assert room.phase == "airing"
    started_at = room.details["started_at"]
    assert isinstance(started_at, str)
    opened = dt_util.parse_datetime(started_at)
    assert opened is not None
    assert before <= opened <= room.start

    await room.let_pass(11)
    assert room.phase == "finished"


async def test_the_airing_sensor_is_made_for_the_user(hass):
    """It is no diagnosis, so it carries no entity category."""
    await _room(hass)

    entry = er.async_get(hass).async_get(AIRING)
    assert entry is not None
    assert entry.entity_category is None
    attributes = hass.states.get(AIRING).attributes
    assert attributes["device_class"] == "enum"
    assert attributes["options"] == ["closed", "airing", "finished"]


async def test_there_is_no_airing_without_a_window_sensor(hass, fake_trv):
    """Without a window contact nothing says when an airing begins."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    assert hass.states.get(AIRING) is None
    assert "airing" not in hass.states.get(BT_ENTITY).attributes
