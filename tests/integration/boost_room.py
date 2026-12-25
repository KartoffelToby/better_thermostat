"""A room whose boost ends by itself, and a clock that moves its time on.

The thermostat reads the time off its own clock, which is swapped for a fake
one that starts at the present. Its periodic ticks run on Home Assistant's
timers, which fire when the matching moment is announced.
"""

from datetime import timedelta
import time
from unittest.mock import patch

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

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
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV

BOOST_TARGET = 24.0
ECO_TARGET = 19.0
PRESETS = ("eco", "away", "boost")
SYSTEM_CLOCK = "custom_components.better_thermostat.climate.SystemClock"


def boost_entry(devices=GENERIC_HEAT_TRV, *, minutes=60, presets=PRESETS, **options):
    """Build an entry with ``minutes`` of boost; ``None`` stores no duration."""
    data = dict(make_entry(devices, **options).data)
    data["presets"] = list(presets)
    if minutes is not None:
        data["boost_duration_minutes"] = minutes
    return MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])


async def boost_room(hass, *, room_celsius=18.0, **options):
    """Set up a room with one TRV; return the thermostat, the TRV and the entry."""
    (device,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, room_celsius)
    entry = boost_entry(**options)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return bt, device, entry


class TimeMachine:
    """Moves the thermostat's clock and Home Assistant's timers on together."""

    def __init__(self, hass, bt) -> None:
        self.hass = hass
        self.bt = bt
        self.start = dt_util.utcnow()
        self.elapsed = 0.0
        self.clock = FakeClock(monotonic_value=time.monotonic(), now_value=self.start)
        bt.clock = self.clock

    async def let_pass(self, *, minutes: float) -> None:
        """Move both on by ``minutes`` and let the room come to rest again."""
        assert await writes_confirmed(self.hass, self.bt)
        await self.fire(minutes=minutes)
        assert await writes_confirmed(self.hass, self.bt)

    async def fire(self, *, minutes: float) -> None:
        """Move both on by ``minutes`` and run the timers that fall due."""
        seconds = minutes * 60
        self.clock.advance(seconds)
        self.elapsed += seconds
        with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
            async_fire_time_changed(
                self.hass, self.start + timedelta(seconds=self.elapsed + 1)
            )
            await self.hass.async_block_till_done()

    async def restart(self, entry, *, minutes_down: float = 0):
        """Take the entry down and up again, and return the new thermostat.

        ``minutes_down`` pass on the clock before the thermostat is back.
        """
        assert await self.hass.config_entries.async_unload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.clock.advance(minutes_down * 60)
        self.elapsed += minutes_down * 60
        with patch(SYSTEM_CLOCK, lambda: self.clock):
            assert await self.hass.config_entries.async_setup(entry.entry_id)
            await self.hass.async_block_till_done()
        self.bt = await wait_for_startup(self.hass, entry)
        assert self.bt.clock is self.clock
        return self.bt


async def call(hass, service: str, context=None, **data) -> None:
    """Drive one climate service call on the thermostat to completion."""
    with patch(WRITE_BUDGET, 0.0), patch(COOLER_RESEND, 0.0):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {ATTR_ENTITY_ID: BT_ENTITY} | data,
            blocking=True,
            context=context,
        )
        await hass.async_block_till_done()


async def select_preset(hass, preset: str, context=None) -> None:
    """Switch the thermostat to ``preset`` the way the climate card does."""
    await call(hass, "set_preset_mode", context, preset_mode=preset)


def shown(hass) -> tuple[object, object]:
    """Return the preset and the target the thermostat shows."""
    attributes = hass.states.get(BT_ENTITY).attributes
    return attributes["preset_mode"], attributes.get("temperature")


def setpoint_of(device: SimulatedClimate) -> float:
    """Return the setpoint the TRV holds."""
    setpoint = device.native_target_temperature
    assert setpoint is not None
    return setpoint
