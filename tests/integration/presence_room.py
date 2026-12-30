"""A room with presence sources, and a clock that moves its time on.

The thermostat reads the time off its own clock, which is swapped for a fake
one. Its periodic ticks run on Home Assistant's timers, which fire when the
matching moment is announced. Both move together here, minute by minute, so
every tick finds the clock where it belongs.
"""

from datetime import datetime, timedelta
import time
from unittest.mock import patch

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)

from custom_components.better_thermostat.core.clock import FakeClock

from .conftest import (
    BT_ENTITY,
    COOLER_RESEND,
    DOMAIN,
    WRITE_BUDGET,
    SimulatedClimate,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV

ANNA = "person.anna"
BEN = "device_tracker.ben_phone"
MOTION = "binary_sensor.office_motion"
AWAY_TARGET = 16.0
COMFORT_TARGET = 21.0
ECO_TARGET = 19.0
PRESETS = ("eco", "comfort", "sleep", "boost", "away")
SYSTEM_CLOCK = "custom_components.better_thermostat.climate.SystemClock"
USER = "0123456789abcdef0123456789abcdef"


def user_call() -> Context:
    """Return the context of a call a user makes."""
    return Context(user_id=USER)


def automation_call() -> Context:
    """Return the context of a call an automation makes."""
    return Context(parent_id=Context().id)


def presence_entry(
    devices=GENERIC_HEAT_TRV,
    *,
    persons=(ANNA,),
    sensors=(),
    presets=PRESETS,
    make=None,
    advanced=None,
    **settings,
):
    """Build an entry whose room is lowered while nobody is there."""
    data = dict(make_entry(devices, **(make or {})).data)
    data["presets"] = list(presets)
    if persons:
        data["persons"] = list(persons)
    if sensors:
        data["presence_sensors"] = list(sensors)
    for trv_config in data["thermostat"]:
        # The TRV gets the room's target as it is, so a test can compare both.
        trv_config["advanced"]["calibration_mode"] = "no_calibration"
        trv_config["advanced"] |= advanced or {}
    data |= settings
    return MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])


class Room:
    """A running thermostat, its first TRV, its entry and its time."""

    def __init__(self, hass, bt, device, entry) -> None:
        self.hass = hass
        self.bt = bt
        self.device: SimulatedClimate = device
        self.entry = entry
        self.start = dt_util.utcnow()
        self.elapsed = 0.0
        self.clock = FakeClock(monotonic_value=time.monotonic(), now_value=self.start)
        bt.clock = self.clock

    async def settle(self) -> None:
        """Wait until no control cycle is due and every TRV confirmed its writes.

        The spacing between two writes is lifted meanwhile, because the clock
        that would end it stands still.
        """
        with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
            assert await wait_for(
                self.hass,
                lambda: (
                    self.bt.control_queue_task.empty()
                    and self.bt.control_cycle_started_monotonic is None
                ),
            )
            assert await writes_confirmed(self.hass, self.bt)

    async def let_pass(self, *, minutes: float) -> None:
        """Move the time on in steps of a minute and let the room come to rest."""
        await self.settle()
        await self.fire(minutes=minutes)
        await self.settle()

    async def fire(self, *, minutes: float) -> None:
        """Move the time on and run the timers that fall due."""
        remaining = minutes * 60
        while remaining > 0:
            seconds = min(60, remaining)
            remaining -= seconds
            self.clock.advance(seconds)
            self.elapsed += seconds
            with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
                async_fire_time_changed(
                    self.hass, self.start + timedelta(seconds=self.elapsed + 1)
                )
                await self.hass.async_block_till_done()

    async def report(self, entity_id: str, state: str) -> None:
        """Let a source report ``state``."""
        with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
            self.hass.states.async_set(entity_id, state)
            await self.hass.async_block_till_done()

    async def leave(self, entity_id: str = ANNA, *, minutes: float = 10) -> None:
        """Let a person leave and ``minutes`` pass."""
        await self.report(entity_id, "not_home")
        await self.let_pass(minutes=minutes)

    async def come_home(self, entity_id: str = ANNA) -> None:
        """Let a person return and the room come to rest."""
        await self.report(entity_id, "home")
        await self.settle()

    async def call(self, service: str, context: Context | None = None, **data) -> None:
        """Drive one climate service call on the thermostat to completion."""
        with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
            await self.hass.services.async_call(
                CLIMATE_DOMAIN,
                service,
                {ATTR_ENTITY_ID: BT_ENTITY} | data,
                blocking=True,
                context=context or user_call(),
            )
            await self.hass.async_block_till_done()
        await self.settle()

    async def select(self, preset: str, context: Context | None = None) -> None:
        """Select a preset, as a user unless ``context`` says otherwise."""
        await self.call("set_preset_mode", context, preset_mode=preset)

    async def turn(self, setpoint: float, context: Context | None = None) -> None:
        """Let the TRV report ``setpoint``, turned at the device itself."""
        with patch(WRITE_BUDGET, 0.0):
            self.device._attr_native_target_temperature = setpoint
            self.device.async_set_context(context or Context())
            self.device.async_write_ha_state()
            await self.hass.async_block_till_done()
        await self.settle()

    async def restart(self, *, minutes_down: float = 0, before_start=None) -> None:
        """Take the entry down and up again; ``before_start`` runs in between."""
        assert await self.hass.config_entries.async_unload(self.entry.entry_id)
        await self.hass.async_block_till_done()
        self.clock.advance(minutes_down * 60)
        self.elapsed += minutes_down * 60
        if before_start is not None:
            before_start()
        with patch(SYSTEM_CLOCK, lambda: self.clock):
            assert await self.hass.config_entries.async_setup(self.entry.entry_id)
            await self.hass.async_block_till_done()
        self.bt = await wait_for_startup(self.hass, self.entry)
        assert self.bt.clock is self.clock
        await self.settle()

    async def adopt_reloaded_thermostat(self) -> None:
        """Follow the thermostat a change of the options has set up anew."""
        self.bt = await wait_for_startup(self.hass, self.entry)
        self.bt.clock = self.clock
        await self.settle()

    @property
    def shown(self) -> tuple[object, object]:
        """The preset and the target the thermostat shows."""
        attributes = self.hass.states.get(BT_ENTITY).attributes
        return attributes["preset_mode"], attributes.get("temperature")

    @property
    def shown_range(self) -> tuple[object, object, object]:
        """The preset and both targets of a thermostat with a cooler."""
        attributes = self.hass.states.get(BT_ENTITY).attributes
        return (
            attributes["preset_mode"],
            attributes["target_temp_low"],
            attributes["target_temp_high"],
        )

    @property
    def setpoint(self) -> float:
        """The setpoint the TRV holds."""
        setpoint = self.device.native_target_temperature
        assert setpoint is not None
        return setpoint

    def entity(self, platform: str, key: str) -> str | None:
        """Return the entity id of one of the thermostat's own entities."""
        return er.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{self.entry.entry_id}_{key}"
        )

    def state_of(self, platform: str, key: str) -> str:
        """Return the state of one of the thermostat's own entities."""
        entity_id = self.entity(platform, key)
        assert entity_id is not None
        return self.hass.states.get(entity_id).state

    @property
    def phase(self) -> str:
        """What the sensor Presence shows."""
        return self.state_of("sensor", "presence")

    def set_time(self, moment: datetime) -> None:
        """Put the thermostat's clock on ``moment``."""
        self.clock.now_value = moment


async def presence_room(
    hass, devices=GENERIC_HEAT_TRV, *, room_celsius=18.0, profiles=None, **options
) -> Room:
    """Set up a room somebody is in, and return it once it is at rest."""
    built = await build_devices(hass, *(profiles or (devices,)))
    set_room_sensor(hass, room_celsius)
    entry = presence_entry(devices, **options)
    for person in entry.data.get("persons", ()):
        hass.states.async_set(person, "home")
    for sensor in entry.data.get("presence_sensors", ()):
        hass.states.async_set(sensor, "on")
    MockUser(id=USER, is_owner=True, name="Household").add_to_hass(hass)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return Room(hass, bt, built[0], entry)
