"""A room that sleeps: its TRVs, a room sensor and a clock that moves on.

The night is told as a list of room readings an hour apart. What the TRV got
meanwhile is read off the simulated device: the openings of a valve, the
setpoints and the offsets.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from pytest import approx
from pytest_homeassistant.common import MockConfigEntry

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import Clock
from custom_components.better_thermostat.utils.helpers import normalize_step
from custom_components.better_thermostat.utils.quiet_valve import resting_setpoint

from .boost_room import TimeMachine, select_preset, setpoint_of
from .conftest import (
    DOMAIN,
    WINDOW_ID,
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
from .device_profiles import DeviceProfile, GroupScenario, RoleScenario

SLEEP_TARGET = 18.0
_CALIBRATION = "custom_components.better_thermostat.utils.calibration"


@contextmanager
def _controllers_on(clock: Clock) -> Generator[None]:
    """Let the MPC controllers read the room's clock instead of the system's."""

    def now() -> float:
        return clock.utcnow().timestamp()

    with (
        patch(f"{_CALIBRATION}.mpc.time", now),
        patch(f"{_CALIBRATION}.mpc_v2.compute.time", now),
    ):
        yield


@dataclass
class SleepRoom:
    """The thermostat, its TRVs and the time of the room."""

    hass: HomeAssistant
    bt: BetterThermostat
    devices: list[SimulatedClimate]
    entry: MockConfigEntry
    time_machine: TimeMachine

    @property
    def device(self) -> SimulatedClimate:
        """The first TRV of the room."""
        return self.devices[0]

    async def select(self, preset: str) -> None:
        """Select ``preset`` and let the next tick write what the budget held back."""
        with _controllers_on(self.bt.clock):
            await select_preset(self.hass, preset)
        await self.pass_time(minutes=6)
        assert await wait_for(self.hass, self._commands_are_out)

    def _commands_are_out(self) -> bool:
        """Return whether every TRV was sent what the calibration has for it.

        The write budget can hold the first command of a setting back for a
        cycle, and a test counts the writes from here on.
        """
        for device in self.devices:
            trv = self.bt.real_trvs[device.entity_id]
            balance, resting = trv.calibration_balance, trv.resting_command
            if (
                device.valve_number is not None
                and balance is not None
                and balance["apply_valve"]
                and trv.last_valve_percent != round(balance["valve_percent"])
            ):
                return False
            if resting is not None and trv.commanded_setpoint is not None:
                setpoint = resting_setpoint(self.bt, device.entity_id, resting)
                # Rounding onto the step moves a setpoint by half of it at most;
                # a whole step away is the command before this one.
                rounding = normalize_step(trv.target_temp_step) / 2 + 1e-6
                if (
                    setpoint is not None
                    and abs(trv.commanded_setpoint - setpoint) > rounding
                ):
                    return False
            if (
                resting is not None
                and resting.calibration_offset is not None
                and trv.last_calibration_requested
                != min(
                    max(resting.calibration_offset, trv.min_local_calibration),
                    trv.max_local_calibration,
                )
            ):
                return False
        return True

    async def pass_time(self, *, minutes: float) -> None:
        """Let time pass with the ticks that fall due, ten minutes at a time."""
        with _controllers_on(self.bt.clock):
            while minutes > 0:
                await self.time_machine.let_pass(minutes=min(minutes, 10))
                minutes -= 10
            assert await wait_for(
                self.hass,
                lambda: (
                    not any(
                        trv.budget_retry_pending for trv in self.bt.real_trvs.values()
                    )
                ),
            )
            assert await writes_confirmed(self.hass, self.bt)

    async def reads(self, celsius: float, *, trv: float | None = None) -> None:
        """Let the room sensor, and the TRVs' own, report a new temperature.

        The filter of the room temperature runs on the system's clock, so it
        is brought up to the room here: by the next reading it has caught up.
        """
        self.bt.last_external_sensor_change -= timedelta(hours=1)
        with patch(WRITE_BUDGET, 0.0), _controllers_on(self.bt.clock):
            if trv is not None:
                for entity_id, state in self.bt.real_trvs.items():
                    state.last_internal_sensor_change = None
                    device = next(d for d in self.devices if d.entity_id == entity_id)
                    device._attr_native_current_temperature = trv
                    device.async_write_ha_state()
            set_room_sensor(self.hass, celsius)
            assert await wait_for(
                self.hass, lambda: self.bt.room_temperature == approx(celsius)
            )
            assert await writes_confirmed(self.hass, self.bt)
        self.bt.room_temperature_filtered = celsius

    async def window(self, *, is_open: bool) -> None:
        """Open or close the window and wait until the room is controlled so."""
        with _controllers_on(self.bt.clock):
            self.hass.states.async_set(WINDOW_ID, "on" if is_open else "off")
            blocked_by = "window" if is_open else None
            assert await wait_for(
                self.hass, lambda: self.bt.heating_blocked_by == blocked_by
            )
            assert await writes_confirmed(self.hass, self.bt)

    async def night(self, *rooms: float, trv: float | None = None) -> None:
        """Let an hour pass before each of the room readings."""
        for index, celsius in enumerate(rooms):
            await self.pass_time(minutes=61)
            await self.reads(celsius, trv=None if trv is None else trv + index * 0.7)
        await self.pass_time(minutes=6)

    def openings(self) -> list[float]:
        """Return every opening written to the first TRV's valve."""
        valve = self.device.valve_number
        assert valve is not None
        return valve.set_value_calls

    def opening(self) -> float:
        """Return the opening the first TRV's valve holds."""
        valve = self.device.valve_number
        assert valve is not None and valve.native_value is not None
        return valve.native_value

    def offsets(self) -> list[float]:
        """Return every calibration offset written to the first TRV."""
        number = self.device.offset_number
        assert number is not None
        return number.set_value_calls

    def setpoint(self) -> float:
        """Return the setpoint the first TRV holds."""
        return setpoint_of(self.device)


async def sleep_room(
    hass,
    devices: DeviceProfile | GroupScenario | RoleScenario,
    *,
    room_celsius: float = 17.5,
    tolerance: float | None = None,
    calibration_mode: str | None = None,
    presets: tuple[str, ...] = ("eco", "sleep"),
    **options,
) -> SleepRoom:
    """Set up a room; ``tolerance`` None leaves the setting to its default."""
    if calibration_mode is not None:
        assert isinstance(devices, DeviceProfile)
        devices = replace(devices, calibration_mode=calibration_mode)
    if isinstance(devices, GroupScenario):
        profiles = tuple(devices.profiles)
    elif isinstance(devices, RoleScenario):
        profiles = (devices.trv,)
    else:
        profiles = (devices,)
    built = await build_devices(hass, *profiles)
    set_room_sensor(hass, room_celsius)
    data = dict(make_entry(devices, **options).data) | {"presets": list(presets)}
    if tolerance is not None:
        data["sleep_valve_tolerance"] = tolerance
    entry = MockConfigEntry(domain=DOMAIN, version=18, data=data, title=data["name"])
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return SleepRoom(hass, bt, list(built), entry, TimeMachine(hass, bt))
