"""Harness for tests against a real Home Assistant instance.

The unit suite mocks the entity; everything here sets up a real config
entry against a real (simulated) climate entity so the wiring across
the layers — entity lifecycle, queues, kernel, adapters, services — is
exercised end to end.

The simulated devices are built from the profiles in ``device_profiles``:
``fake_trv``, ``device_role`` and ``trv_group`` are parametrized indirectly to
move the whole harness onto another device form, wiring or room, and every
test names the devices its config entry is built for, so an axis cannot be
flattened by accident.
"""

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Protocol, TypedDict, override
from unittest.mock import PropertyMock, patch

import probatio as vol
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    mock_config_flow,
    mock_integration,
    mock_platform,
    setup_test_component_platform,
)

# Pin the repository's custom_components namespace package before the
# hass fixture mounts the plugin's testing config dir: that dir carries
# a regular custom_components package which would otherwise shadow the
# repository and make the loader report "Integration not found".
import custom_components.better_thermostat  # noqa: F401  isort: skip

from homeassistant.components.climate import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntity,
    HVACMode,
)
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
)
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN, SelectEntity
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchEntity
from homeassistant.config_entries import ConfigFlow
from homeassistant.const import ATTR_TEMPERATURE, EVENT_CALL_SERVICE, UnitOfTemperature
from homeassistant.core import Context, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util.event_type import EventType
from homeassistant.util.unit_conversion import TemperatureConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.better_thermostat import BetterThermostatConfigEntry
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils import clock as clock_module
from custom_components.better_thermostat.utils.const import (
    DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS,
)

from .device_profiles import (
    GENERIC_HEAT_TRV,
    GROUP_OF_THREE,
    HEAT_ONLY,
    DeviceProfile,
    GroupScenario,
    OffsetChannel,
    RoleScenario,
    ValveChannel,
    blu_trv_external_temperature_id,
    danfoss_ally_external_sensor_id,
    external_temperature_input_id,
    manual_mode_switch_id,
    offset_number_id,
    published_precision,
    published_temperature,
    published_unit,
    sensor_selector_id,
    valve_degree_id,
    valve_number_id,
)

DOMAIN = "better_thermostat"
SENSOR_ID = "sensor.room_temperature"
OUTDOOR_ID = "sensor.outdoor_temperature"
WINDOW_ID = "binary_sensor.window"
HUMIDITY_ID = "sensor.room_humidity"


class ServiceCallData(TypedDict):
    """The payload Home Assistant fires on the bus for every service call."""

    domain: str
    service: str
    service_data: dict[str, object]


# ``EVENT_CALL_SERVICE`` typed with its payload, so captured calls carry it.
CALL_SERVICE: EventType[ServiceCallData] = EventType(EVENT_CALL_SERVICE)


# Seconds after a head's setpoint changes until a head that copies it takes
# the copy on: the system syncs its heads after Better Thermostat's writes,
# not inside them.
SETPOINT_COPY_DELAY_S = 0.2

# Copies scheduled and not yet taken on; a test that ends first cancels them.
_PENDING_SETPOINT_COPIES: set[asyncio.TimerHandle] = set()

# The entity every test drives, derived from the default entry title.
BT_ENTITY = "climate.bt_test"

# Enough steps for any entry this suite builds; a flow that wants more is stuck.
MAX_FLOW_STEPS = 10

# The integration the simulated devices belong to when they need a device
# registry entry.
DEVICE_INTEGRATION = "test"

# Production pacing constants a test patches to run a control cycle without
# waiting out wall-clock time. They live here because a rename in production
# has to break every patch site at once, not one of them.
WRITE_BUDGET = (
    "custom_components.better_thermostat.utils.controlling.MIN_WRITE_INTERVAL_S"
)
COOLER_RESEND = (
    "custom_components.better_thermostat.utils.controlling.COOLER_RESEND_INTERVAL_S"
)

# How long a device call may take before it counts as failed, and how long a
# TRV's initial tweak may take. Both are tens of seconds of wall-clock time,
# so a test with a device that never answers shortens them here.
DEVICE_CALL_DEADLINE = (
    "custom_components.better_thermostat.utils.retry.DEVICE_CALL_TIMEOUT_S"
)
INITIAL_TWEAK_BUDGET = (
    "custom_components.better_thermostat.climate.INITIAL_TWEAK_BUDGET_S"
)

# The two startup grace windows, during which an unavailable entity is waited
# for instead of reported. Both are minutes long, so a test that wants to see
# what happens after one has closed shortens it here rather than waiting.
CRITICAL_GRACE = (
    "custom_components.better_thermostat.climate.STARTUP_CRITICAL_GRACE_PERIOD"
)
DEGRADED_GRACE = (
    "custom_components.better_thermostat.climate.STARTUP_DEGRADED_GRACE_PERIOD"
)


@pytest.fixture(autouse=True)
async def _recorder(recorder_mock):
    """Provide the recorder the integration reads outdoor history from.

    Must be instantiated before anything pulls up the hass fixture.
    """
    return


@pytest.fixture(autouse=True)
def _enable_custom_integrations(_recorder, enable_custom_integrations):
    """Let Home Assistant load custom_components from the repository."""
    return


@pytest.fixture(autouse=True)
def _cancel_pending_setpoint_copies():
    """Cancel the setpoint copies a test ended before."""
    yield
    for handle in _PENDING_SETPOINT_COPIES:
        handle.cancel()
    _PENDING_SETPOINT_COPIES.clear()


# Wall-clock seconds per second of a wait on Home Assistant's timer.
TIMER_SCALE = 0.001
_REAL_CALL_LATER = clock_module.async_call_later


@pytest.fixture(autouse=True)
def _compressed_sleeps():
    """Compress sleeps and waits so the entity runs in test time.

    The integration waits real intervals (startup settle, write
    propagation, confirmation windows), through ``asyncio.sleep`` in the
    retry ladder and through Home Assistant's timer everywhere else. A
    sleep returns after a few milliseconds and keeps yielding to the loop.
    A timer wait fires after a thousandth of its delay, so waits of
    different lengths keep their order and a deadline a test raises out of
    reach stays out of reach.
    """
    real_sleep = asyncio.sleep

    async def fast(delay, result=None, **kwargs):
        await real_sleep(0.005 if delay and delay > 0 else 0)
        return result

    def fast_call_later(hass, delay, action):
        return _REAL_CALL_LATER(hass, max(delay, 0) * TIMER_SCALE, action)

    with (
        patch("asyncio.sleep", new=fast),
        patch.object(clock_module, "async_call_later", new=fast_call_later),
    ):
        yield


class VirtualClock(Protocol):
    """A test clock whose ``t`` counts the seconds of device time passed."""

    t: float


@contextlib.contextmanager
def advance_on_timers(clock: VirtualClock):
    """Advance ``clock`` to the deadline of every Home Assistant timer wait as it fires.

    A test running the entity on virtual time advances the clock by each
    ``asyncio.sleep``. A wait on Home Assistant's timer fires compressed,
    so the clock moves on to the wait's deadline when the wait fires: the
    time it was started at plus its full delay. Waits that overlap, such as
    a cycle's settle inside a write watchdog's window, are counted once that
    way, and a clock already past the deadline stays where it is.
    """
    compressed_call_later = clock_module.async_call_later

    def virtual_call_later(hass, delay, action):
        due = clock.t + max(delay or 0, 0)

        @callback
        def _fire(now):
            clock.t = max(clock.t, due)
            action(now)

        return compressed_call_later(hass, delay, _fire)

    with patch.object(clock_module, "async_call_later", new=virtual_call_later):
        yield


class SimulatedClimate(ClimateEntity):
    """A simulated climate device, built from a device profile.

    Commands arrive through the real climate services and are confirmed
    into the entity state, like a device that applies every write. The
    recorded calls are the assertion surface. Nothing here rejects a
    command outright: a device only refuses what Home Assistant's own
    validation refuses on the strength of the published capabilities.

    What it can do is lose one: with ``drop_next_setpoint_write`` set, a
    command is recorded and then swallowed, which is how a channel is
    driven into the divergence the write gate and the reconciler exist to
    resolve. The calibration and valve numbers carry the same switch under
    the name ``drop_next_write``.

    ``offset_number`` and ``valve_number`` are the calibration and valve
    entities of a device that exposes those channels, and ``None`` for a
    device that does not; ``external_temperature_input``,
    ``blu_trv_external_temperature`` and ``danfoss_ally_external_sensor``
    likewise.
    """

    _attr_should_poll = False

    def __init__(self, profile: DeviceProfile):
        """Publish the profile's capabilities and open the assertion surface."""
        self.profile = profile
        self.offset_number: SimulatedOffsetNumber | None = None
        self.external_temperature_input: SimulatedExternalTemperatureInput | None = None
        self.blu_trv_external_temperature: SimulatedBluTrvExternalTemperature | None = (
            None
        )
        self.danfoss_ally_external_sensor: SimulatedDanfossAllyExternalSensor | None = (
            None
        )
        self.valve_number: SimulatedValveNumber | None = None
        self.valve_opening_degree: SimulatedValveDegree | None = None
        self.valve_closing_degree: SimulatedValveDegree | None = None
        self.sensor_selector: SimulatedSensorSelector | None = None
        self.manual_mode_switch: SimulatedManualModeSwitch | None = None
        # The heads that take on this head's setpoint whenever it changes.
        self.setpoint_followers: list[SimulatedClimate] = []
        self.copied_setpoints: list[float | None] = []
        self._attr_name = profile.entity_name
        self._attr_native_temperature_unit = profile.temperature_unit
        self._attr_hvac_modes = list(profile.hvac_modes)
        self._attr_supported_features = profile.supported_features
        self._attr_min_temp = profile.min_temp
        self._attr_max_temp = profile.max_temp
        self._attr_target_temperature_step = profile.target_temperature_step
        self._attr_hvac_mode = profile.hvac_mode
        self._attr_native_current_temperature = profile.current_temperature
        self._attr_native_target_temperature = profile.target_temperature
        self._attr_native_target_temperature_low = profile.target_temperature_low
        self._attr_native_target_temperature_high = profile.target_temperature_high
        if profile.precision is not None:
            self._attr_precision = profile.precision
        if profile.has_device_registry_entry:
            self._attr_unique_id = f"{_object_id(profile.entity_id)}_climate"
            self._attr_device_info = DeviceInfo(
                identifiers=_device_identifiers(profile),
                model=profile.model,
                model_id=profile.model_id,
                sw_version=profile.sw_version,
            )
        if profile.offset_channel is OffsetChannel.ECOSYSTEM_SERVICE:
            # The ecosystem adapter reads the current offset off the climate
            # entity itself instead of a separate calibration entity.
            self._attr_extra_state_attributes = {"offset_celsius": 0.0}
        self.set_temperature_calls: list[float | dict[str, float]] = []
        self.set_hvac_mode_calls: list[str] = []
        self.drop_next_setpoint_write = False

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the setpoint the device publishes.

        A device whose profile names an ``off_target_temperature`` publishes
        that placeholder while it is off and keeps the setpoint it holds for
        the next time it runs.
        """
        if (
            self.profile.off_target_temperature is not None
            and self.hvac_mode == HVACMode.OFF
        ):
            return self.profile.off_target_temperature
        return self._attr_native_target_temperature

    def set_available(self, available: bool) -> None:
        """Take the device off the air, or put it back on.

        An entity that publishes ``unavailable`` is what a battery device out
        of radio range, a cloud integration that has not reconnected, and an
        integration that has not finished loading all look like from the
        outside. Nothing else about the device changes, which is the point:
        the same entity is expected back.
        """
        self._attr_available = available
        self.async_write_ha_state()

    @override
    async def async_set_temperature(self, **kwargs: object) -> None:
        """Apply and confirm a setpoint write.

        The write is always recorded; with ``drop_next_setpoint_write``
        set it is then swallowed instead of applied, simulating a device
        that lost the command over the radio. A ranged write is recorded
        as a dict of both bounds. A device whose profile names a
        ``setpoint_ceiling`` holds a setpoint above it as the ceiling.
        """
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            low = kwargs.get(ATTR_TARGET_TEMP_LOW)
            high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
            assert isinstance(low, float) and isinstance(high, float)
            self.set_temperature_calls.append(
                {ATTR_TARGET_TEMP_LOW: low, ATTR_TARGET_TEMP_HIGH: high}
            )
            if self.drop_next_setpoint_write:
                self.drop_next_setpoint_write = False
                return
            self._attr_native_target_temperature_low = low
            self._attr_native_target_temperature_high = high
            self.async_write_ha_state()
            return
        assert isinstance(temperature, float)
        self.set_temperature_calls.append(temperature)
        if self.drop_next_setpoint_write:
            self.drop_next_setpoint_write = False
            return
        ceiling = self.profile.setpoint_ceiling
        previous = self._attr_native_target_temperature
        self._attr_native_target_temperature = (
            temperature if ceiling is None else min(temperature, ceiling)
        )
        self.async_write_ha_state()
        if self._attr_native_target_temperature != previous:
            for follower in self.setpoint_followers:
                _PENDING_SETPOINT_COPIES.add(
                    self.hass.loop.call_later(
                        SETPOINT_COPY_DELAY_S, follower.copy_setpoint_of, self
                    )
                )

    def copy_setpoint_of(self, leader: SimulatedClimate) -> None:
        """Take on the setpoint another head holds, as the system syncs them.

        The copy reaches Home Assistant as a report of the device's own, under
        a context of its own rather than the one of the write it copies.
        """
        temperature = leader.target_temperature
        self.copied_setpoints.append(temperature)
        self._attr_native_target_temperature = temperature
        self.async_set_context(Context())
        self.async_write_ha_state()

    @override
    async def async_set_hvac_mode(self, hvac_mode) -> None:
        """Apply and confirm a mode write.

        A device whose profile names a ``mode_write_setpoint`` falls back to
        it with every mode it is told.
        """
        self.set_hvac_mode_calls.append(str(hvac_mode))
        if self.profile.rejects_hvac_mode_writes:
            raise NotImplementedError
        self._attr_hvac_mode = hvac_mode
        if self.profile.mode_write_setpoint is not None:
            self._attr_native_target_temperature = self.profile.mode_write_setpoint
        if self.manual_mode_switch is not None:
            self.manual_mode_switch.report(is_on=False)
        self.async_write_ha_state()


class _SimulatedNumber(NumberEntity):
    """A number entity on the same device as a simulated climate entity.

    Sitting on that device is what makes it discoverable: Better Thermostat
    finds the calibration and valve channels by walking the entity registry
    from the device the climate entity belongs to. Like the climate entity it
    confirms every write into its state and can be told to lose one.

    It publishes no device class unless the profile names one: a
    temperature device class makes Home Assistant convert the native value,
    so a read back is not what was written unless the reader converts too.
    """

    _attr_should_poll = False
    _attr_mode = NumberMode.BOX

    def __init__(self, profile: DeviceProfile, suffix: str):
        """Attach the entity to the profile's device."""
        self._attr_unique_id = f"{_object_id(profile.entity_id)}_{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers=_device_identifiers(profile),
            model=profile.model,
            model_id=profile.model_id,
            sw_version=profile.sw_version,
        )
        self.set_value_calls: list[float] = []
        self.drop_next_write = False

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Apply and confirm a write, unless this one is to be lost."""
        self.set_value_calls.append(value)
        if self.drop_next_write:
            self.drop_next_write = False
            return
        self._attr_native_value = value
        self.async_write_ha_state()


class SimulatedOffsetNumber(_SimulatedNumber):
    """The calibration number a device exposes next to its climate entity."""

    _attr_name = "local temperature calibration"
    _attr_translation_key = "local_temperature_calibration"
    _attr_native_min_value = -12.0
    _attr_native_max_value = 12.0
    _attr_native_step = 0.5

    def __init__(self, profile: DeviceProfile):
        """Start the device out uncalibrated, declared as the profile says."""
        super().__init__(profile, profile.offset_translation_key)
        self._attr_translation_key = profile.offset_translation_key
        self._attr_native_value = 0.0
        if profile.offset_device_class is not None:
            self._attr_device_class = profile.offset_device_class
        if profile.offset_unit is not None:
            self._attr_native_unit_of_measurement = profile.offset_unit
        if profile.offset_range is not None:
            (
                self._attr_native_min_value,
                self._attr_native_max_value,
                self._attr_native_step,
            ) = profile.offset_range
        if profile.offset_reserved_values:
            self._attr_extra_state_attributes = {
                "reserved_values": dict(profile.offset_reserved_values)
            }


class SimulatedExternalTemperatureInput(_SimulatedNumber):
    """The external temperature input of a Sonoff TRVZB, as Zigbee2MQTT has it.

    Its native unit is Celsius and its device class ``temperature``, so Home
    Assistant publishes it, and checks a written value, in the system unit.
    """

    _attr_name = "external temperature input"
    _attr_translation_key = "external_temperature_input"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = 0.0
    _attr_native_max_value = 99.9
    _attr_native_step = 0.1

    def __init__(self, profile: DeviceProfile):
        """Start the input out at the device's own reading."""
        super().__init__(profile, "external_temperature_input")
        self._attr_native_value = profile.current_temperature


class SimulatedBluTrvExternalTemperature(_SimulatedNumber):
    """The external temperature of a Shelly BLU TRV, as the Shelly integration has it.

    Its native unit is Celsius and its device class ``temperature``, so Home
    Assistant publishes it, and checks a written value, in the system unit.
    The integration shows the value written last and nothing before the
    first write.
    """

    _attr_name = "external temperature"
    _attr_translation_key = "external_temperature"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = -50.0
    _attr_native_max_value = 50.0
    _attr_native_step = 0.1

    def __init__(self, profile: DeviceProfile):
        """Register the number under a unique id shaped like the Shelly one."""
        super().__init__(profile, "external_temperature")
        self._attr_unique_id = (
            f"{_object_id(profile.entity_id)}-blutrv:200-external_temperature"
        )
        self._attr_native_value = None


class SimulatedDanfossAllyExternalSensor(_SimulatedNumber):
    """The external sensor input of a Danfoss Ally, as ZHA has it.

    ZHA names it after its translation key and ends its unique id with the
    attribute name. It counts in Celsius without a device class, so Home
    Assistant publishes it as it is, and -80 stands for no value.
    """

    _attr_name = "external temperature sensor"
    _attr_translation_key = "external_temperature_sensor"
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = -80.0
    _attr_native_max_value = 35.0
    _attr_native_step = 0.01

    def __init__(self, profile: DeviceProfile):
        """Register the number under a unique id shaped like the ZHA one."""
        super().__init__(profile, "external_temperature_sensor")
        self._attr_unique_id = (
            f"{_object_id(profile.entity_id)}-1-513-external_measured_room_sensor"
        )
        self._attr_native_value = -80.0


class SimulatedValveNumber(_SimulatedNumber):
    """The valve position a device exposes next to its climate entity."""

    _attr_name = "valve position"
    _attr_translation_key = "valve_position"
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 1.0

    def __init__(self, profile: DeviceProfile):
        """Start the device out with a closed valve."""
        super().__init__(profile, "valve_position")
        if profile.valve_unique_id is not None:
            self._attr_unique_id = profile.valve_unique_id
        self._attr_native_value = 0.0


class SimulatedValveDegree(_SimulatedNumber):
    """One of the two valve degree numbers of a Sonoff TRVZB under ZHA."""

    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 1.0

    def __init__(self, profile: DeviceProfile, degree: str, value: float):
        """Name the number for its ``degree`` and start it on ``value``."""
        key = f"valve_{degree}_degree"
        super().__init__(profile, key)
        self._attr_name = f"valve {degree} degree"
        self._attr_translation_key = key
        self._attr_native_value = value


class SimulatedManualModeSwitch(SwitchEntity):
    """The switch that makes a Shelly BLU TRV follow its valve position.

    Zigbee2MQTT discovers it without a translation key.
    """

    _attr_should_poll = False
    _attr_name = "manual mode"

    def __init__(self, profile: DeviceProfile):
        """Attach the switch to the profile's device, switched off."""
        self._attr_unique_id = f"{_object_id(profile.entity_id)}_manual_mode"
        self._attr_device_info = DeviceInfo(
            identifiers=_device_identifiers(profile),
            model=profile.model,
            model_id=profile.model_id,
            sw_version=profile.sw_version,
        )
        self._attr_is_on = False
        self.turn_on_calls = 0

    def report(self, *, is_on: bool) -> None:
        """Publish the state the device reports for the switch."""
        self._attr_is_on = is_on
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs) -> None:
        """Apply and confirm switching manual mode on."""
        self.turn_on_calls += 1
        self.report(is_on=True)

    @override
    async def async_turn_off(self, **kwargs) -> None:
        """Apply and confirm switching manual mode off."""
        self.report(is_on=False)


class SimulatedSensorSelector(SelectEntity):
    """The selector that decides which sensor a device regulates on.

    It confirms every selection into its state and records it.
    """

    _attr_should_poll = False
    _attr_name = "temperature sensor select"
    _attr_translation_key = "temperature_sensor_select"
    _attr_options = ["internal", "external"]

    def __init__(self, profile: DeviceProfile):
        """Attach the selector to the profile's device on its starting option."""
        self._attr_unique_id = (
            f"{_object_id(profile.entity_id)}_temperature_sensor_select"
        )
        self._attr_device_info = DeviceInfo(
            identifiers=_device_identifiers(profile),
            model=profile.model,
            model_id=profile.model_id,
            sw_version=profile.sw_version,
        )
        self._attr_current_option = profile.external_sensor_selection
        self.select_option_calls: list[str] = []

    @override
    async def async_select_option(self, option: str) -> None:
        """Apply and confirm a selection."""
        self.select_option_calls.append(option)
        self._attr_current_option = option
        self.async_write_ha_state()


@dataclass(frozen=True)
class WiredRoom:
    """The devices one role scenario wired, and the scenario that named them."""

    scenario: RoleScenario
    entities: list[SimulatedClimate]

    @property
    def thermostat(self) -> SimulatedClimate:
        """The device the entry drives as its thermostat."""
        return self.entities[0]

    @property
    def cooler(self) -> SimulatedClimate:
        """The device that cools: a separate one, or the thermostat itself."""
        return self.entities[-1]


@dataclass(frozen=True)
class WiredGroup:
    """The heads one group scenario wired, and the scenario that named them."""

    scenario: GroupScenario
    entities: list[SimulatedClimate]

    def __getitem__(self, index: int) -> SimulatedClimate:
        """Return the head the scenario lists at ``index``."""
        return self.entities[index]


def _object_id(entity_id: str) -> str:
    """Return the object id half of ``entity_id``."""
    return entity_id.split(".", 1)[1]


def _device_identifiers(profile: DeviceProfile) -> set[tuple[str, str]]:
    """Return the device registry identifiers of this profile's device.

    One device per profile, never one device for the room: the calibration
    and valve channels are discovered by walking the entity registry from the
    device the climate entity belongs to, so heads that shared a device would
    each find the other's channels.
    """
    return {(DEVICE_INTEGRATION, _object_id(profile.entity_id))}


async def build_devices(hass, *profiles: DeviceProfile) -> list[SimulatedClimate]:
    """Register one simulated device per profile and return the entities.

    Profiles must agree on ``has_device_registry_entry``: the two
    registration routes are mutually exclusive. They must agree on the unit
    they are published in too, because the unit system is a property of the
    Home Assistant instance the devices share, not of one device.

    They must not share an ``entity_id``: each profile becomes its own device,
    and the number channels are named after it.
    """
    if not profiles:
        raise ValueError("build_devices needs at least one profile")
    if len({p.entity_id for p in profiles}) != len(profiles):
        raise ValueError("profiles must have distinct entity ids")
    with_device = profiles[0].has_device_registry_entry
    if any(p.has_device_registry_entry is not with_device for p in profiles):
        raise ValueError("profiles must agree on has_device_registry_entry")
    unit = published_unit(profiles[0])
    if any(published_unit(p) is not unit for p in profiles):
        raise ValueError("profiles must agree on the unit system")
    # A number entity is discovered through the device registry entry and is
    # registered along the config-entry route only, so the combination below
    # would build a device whose channel is silently absent.
    if not with_device and any(
        p.offset_channel is OffsetChannel.NUMBER_ENTITY
        or p.valve_channel in (ValveChannel.NUMBER_ENTITY, ValveChannel.DEGREE_PAIR)
        or p.external_temperature_input
        or p.blu_trv_external_temperature
        or p.danfoss_ally_external_sensor
        or p.manual_mode_switch
        for p in profiles
    ):
        raise ValueError("a number channel needs has_device_registry_entry=True")
    # The model rides on the device registry entry too, and a profile that
    # lost it would run as an unquirked device with nothing saying so.
    if not with_device and any(p.model is not None for p in profiles):
        raise ValueError("a device model needs has_device_registry_entry=True")

    # The system unit is captured into the entity at entry setup and is the
    # fallback behind every unit resolution, so it has to be in place before
    # the devices exist — a device unit alone changes nothing Better
    # Thermostat can observe, because a climate entity publishes no unit.
    # The device's own unit is the entity's native unit, which Home Assistant
    # converts from and to on its own.
    if unit is UnitOfTemperature.FAHRENHEIT:
        hass.config.units = US_CUSTOMARY_SYSTEM

    entities: list[SimulatedClimate] = []
    numbers: list[_SimulatedNumber] = []
    selects: list[SimulatedSensorSelector] = []
    switches: list[SimulatedManualModeSwitch] = []
    for profile in profiles:
        entity = SimulatedClimate(profile)
        # Pinned before adding: without it a device-backed entity is
        # registered under an id derived from the device name.
        entity.entity_id = profile.entity_id
        if profile.offset_channel is OffsetChannel.NUMBER_ENTITY:
            offset_number = SimulatedOffsetNumber(profile)
            offset_number.entity_id = offset_number_id(profile)
            entity.offset_number = offset_number
            numbers.append(offset_number)
        if profile.external_temperature_input:
            external_input = SimulatedExternalTemperatureInput(profile)
            external_input.entity_id = external_temperature_input_id(profile)
            entity.external_temperature_input = external_input
            numbers.append(external_input)
        if profile.blu_trv_external_temperature:
            blu_trv_input = SimulatedBluTrvExternalTemperature(profile)
            blu_trv_input.entity_id = blu_trv_external_temperature_id(profile)
            entity.blu_trv_external_temperature = blu_trv_input
            numbers.append(blu_trv_input)
        if profile.danfoss_ally_external_sensor:
            ally_input = SimulatedDanfossAllyExternalSensor(profile)
            ally_input.entity_id = danfoss_ally_external_sensor_id(profile)
            entity.danfoss_ally_external_sensor = ally_input
            numbers.append(ally_input)
        if profile.valve_channel is ValveChannel.NUMBER_ENTITY:
            valve = SimulatedValveNumber(profile)
            valve.entity_id = valve_number_id(profile)
            entity.valve_number = valve
            numbers.append(valve)
        if profile.valve_channel is ValveChannel.DEGREE_PAIR:
            # A closed valve: no opening while heating, fully shut while idle.
            opening = SimulatedValveDegree(profile, "opening", 0.0)
            opening.entity_id = valve_degree_id(profile, "opening")
            closing = SimulatedValveDegree(profile, "closing", 100.0)
            closing.entity_id = valve_degree_id(profile, "closing")
            entity.valve_opening_degree = opening
            entity.valve_closing_degree = closing
            numbers.extend((opening, closing))
        if profile.external_temperature_input:
            selector = SimulatedSensorSelector(profile)
            selector.entity_id = sensor_selector_id(profile)
            entity.sensor_selector = selector
            selects.append(selector)
        if profile.manual_mode_switch:
            manual_mode = SimulatedManualModeSwitch(profile)
            manual_mode.entity_id = manual_mode_switch_id(profile)
            entity.manual_mode_switch = manual_mode
            switches.append(manual_mode)
        entities.append(entity)

    by_entity_id = {entity.entity_id: entity for entity in entities}
    for entity in entities:
        leader_id = entity.profile.copies_setpoint_of
        if leader_id is not None:
            by_entity_id[leader_id].setpoint_followers.append(entity)

    if with_device:
        await _add_devices_from_config_entry(hass, entities, numbers, selects, switches)
    else:
        await _add_devices_from_yaml(hass, entities)

    await hass.async_block_till_done()
    for entity in entities:
        assert hass.states.get(entity.entity_id) is not None
    for number in numbers:
        assert hass.states.get(number.entity_id) is not None
    for select in selects:
        assert hass.states.get(select.entity_id) is not None
    for switch in switches:
        assert hass.states.get(switch.entity_id) is not None
    return entities


async def _add_devices_from_yaml(hass, entities) -> None:
    """Add the entities through a YAML platform: no registry row, no device."""
    setup_test_component_platform(hass, CLIMATE_DOMAIN, entities)
    assert await async_setup_component(
        hass, CLIMATE_DOMAIN, {CLIMATE_DOMAIN: {"platform": "test"}}
    )


async def _add_devices_from_config_entry(
    hass, entities, numbers, selects, switches
) -> None:
    """Add the entities through a config entry, so they get a device.

    Every line is load-bearing: without the mocked config flow platform the
    setup fails with "Platform test.config_flow not found", and without the
    mocked flow handler with "Flow handler not found".
    """
    platforms = (
        [CLIMATE_DOMAIN]
        + ([NUMBER_DOMAIN] if numbers else [])
        + ([SELECT_DOMAIN] if selects else [])
        + ([SWITCH_DOMAIN] if switches else [])
    )

    async def async_setup_entry(hass, entry):
        await hass.config_entries.async_forward_entry_setups(entry, platforms)

    mock_integration(
        hass, MockModule(DEVICE_INTEGRATION, async_setup_entry=async_setup_entry)
    )
    mock_platform(hass, f"{DEVICE_INTEGRATION}.config_flow", None)
    setup_test_component_platform(
        hass, CLIMATE_DOMAIN, entities, from_config_entry=True
    )
    if numbers:
        setup_test_component_platform(
            hass, NUMBER_DOMAIN, numbers, from_config_entry=True
        )
    if selects:
        setup_test_component_platform(
            hass, SELECT_DOMAIN, selects, from_config_entry=True
        )
    if switches:
        setup_test_component_platform(
            hass, SWITCH_DOMAIN, switches, from_config_entry=True
        )
    device_entry = MockConfigEntry(domain=DEVICE_INTEGRATION)
    device_entry.add_to_hass(hass)
    with mock_config_flow(DEVICE_INTEGRATION, ConfigFlow):
        assert await hass.config_entries.async_setup(device_entry.entry_id)
        await hass.async_block_till_done()


@pytest.fixture
def entity_registry_enabled_by_default():
    """Register every entity enabled, also those that start disabled.

    Home Assistant's own test suite carries a fixture of this name; the
    plugin does not. A disabled entity never reaches its platform and has no
    state, so a test that reads the state of every entity asks for this.
    """
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        yield


@pytest.fixture
async def fake_trv(hass, request):
    """Register a fake TRV with the real climate component.

    Parametrize indirectly with a ``DeviceProfile`` to move the test onto
    another device form; the profile is on the returned entity, so the test
    builds its entry for the device it was given.
    """
    profile = getattr(request, "param", GENERIC_HEAT_TRV)
    (entity,) = await build_devices(hass, profile)
    return entity


@pytest.fixture
async def device_role(hass, request) -> WiredRoom:
    """Register the devices of a role scenario.

    Parametrize indirectly with a ``RoleScenario``. The entities are the
    thermostat first, then a separate cooler if the scenario has one; a
    dual-role device yields a single entity that the entry names twice.
    """
    scenario: RoleScenario = getattr(request, "param", HEAT_ONLY)
    profiles = [scenario.trv]
    if scenario.cooler is not None:
        profiles.append(scenario.cooler)
    return WiredRoom(scenario, await build_devices(hass, *profiles))


@pytest.fixture
async def trv_group(hass, request) -> WiredGroup:
    """Register every head of a group scenario.

    Parametrize indirectly with a ``GroupScenario``. The heads come back in
    the order the scenario lists them, which is the order the config entry
    built from it names them in.
    """
    scenario: GroupScenario = getattr(request, "param", GROUP_OF_THREE)
    return WiredGroup(scenario, await build_devices(hass, *scenario.profiles))


def make_entry(
    devices: DeviceProfile | RoleScenario | GroupScenario,
    *,
    with_window: bool = False,
    with_humidity: bool = False,
    name: str = "BT Test",
    heat_auto_swapped: bool = False,
    with_outdoor_sensor: bool = False,
    off_temperature: int = 5,
    availability_guard_entity_id: str | None = None,
    availability_guard_grace_seconds: int = DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS,
    distribute_valve_by_trv_temperature: bool = False,
    keep_sensor_selection: bool = False,
) -> MockConfigEntry:
    """Build a config entry for ``devices``, matching the current entry schema.

    ``devices`` is the profile of the single device the entry controls, the
    role scenario that says which devices it wires to which channel, or the
    group scenario naming the heads it drives together.

    The heads of a group must agree on ``configured_target_temperature_step``: the
    entry carries one, and it overrides every head's own grid.

    ``off_temperature`` is stored as the flow stores it, in the system unit;
    it only takes effect with ``with_outdoor_sensor``, which wires the sensor
    at ``OUTDOOR_ID``.

    ``availability_guard_entity_id`` is the entity that says whether the TRVs
    have power, and ``availability_guard_grace_seconds`` how long they get to
    come back once it turns on.

    ``distribute_valve_by_trv_temperature`` is the group's split of its valve
    command by the heads' readings, and ``keep_sensor_selection`` is set on
    every head.
    """
    if isinstance(devices, GroupScenario):
        profiles, cooler = list(devices.profiles), None
    elif isinstance(devices, RoleScenario):
        profiles, cooler = [devices.trv], devices.cooler_entity_id
    else:
        profiles, cooler = [devices], None
    steps = {p.configured_target_temperature_step for p in profiles}
    if len(steps) > 1:
        raise ValueError(f"one entry cannot carry the steps {sorted(steps)}")
    data = {
        "name": name,
        "thermostat": [
            {
                "trv": profile.entity_id,
                "integration": profile.integration,
                "model": "Generic",
                "advanced": {
                    "calibration": profile.calibration,
                    "calibration_mode": profile.calibration_mode,
                    # Every flag the config flow normalises is spelled out,
                    # with the value it normalises an unset one to. An entry
                    # that omits one is not a weaker fixture but a different
                    # one: the flag reaches production as ``None``, and a
                    # guard that tells ``None`` from ``False`` then takes
                    # neither branch, which removes the path from the run
                    # rather than testing it loosely.
                    "protect_overheating": False,
                    "no_off_system_mode": False,
                    "heat_auto_swapped": heat_auto_swapped,
                    "valve_maintenance": profile.valve_maintenance,
                    "child_lock": False,
                    "homematicip": False,
                    "keep_sensor_selection": keep_sensor_selection,
                },
            }
            for profile in profiles
        ],
        "temperature_sensor": SENSOR_ID,
        "model": "Generic",
        "target_temp_step": profiles[0].configured_target_temperature_step,
        "tolerance": 0.3,
        "off_temperature": off_temperature,
        "availability_guard": availability_guard_entity_id,
        "availability_guard_grace_seconds": availability_guard_grace_seconds,
        "distribute_valve_by_trv_temperature": distribute_valve_by_trv_temperature,
    }
    if with_outdoor_sensor:
        data["outdoor_sensor"] = OUTDOOR_ID
    if cooler is not None:
        data["cooler"] = cooler
    if with_window:
        data["window_sensors"] = WINDOW_ID
        data["window_off_delay"] = 0
        data["window_off_delay_after"] = 0
    if with_humidity:
        data["humidity_sensor"] = HUMIDITY_ID
    return MockConfigEntry(domain=DOMAIN, version=18, data=data, title=name)


async def setup_entry(hass, entry) -> None:
    """Set the entry up and let the startup sequence settle."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def wait_for(hass, predicate, timeout_seconds=10.0) -> bool:
    """Yield to the loop until ``predicate()`` is true or time runs out."""
    deadline = hass.loop.time() + timeout_seconds
    while hass.loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0)
        await hass.async_block_till_done()
    return predicate()


async def writes_confirmed(hass, bt: BetterThermostat) -> bool:
    """Wait until the room is at rest and every TRV has confirmed its writes.

    A setpoint or mode a device reports before then counts as Better
    Thermostat's own write coming back, not as a turn at the device. The
    confirmation ends a settle window after the device's report, which a
    slow runner can still find open once the control cycle has ended, so a
    test that lets a device report a turn waits for this first.
    """
    return await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and all(
                trv.system_mode_received and trv.target_temperature_received
                for trv in bt.real_trvs.values()
            )
        ),
    )


async def wait_for_startup(
    hass, entry: BetterThermostatConfigEntry
) -> BetterThermostat:
    """Return the BT entity once its startup task has fully finished.

    The startup background task keeps running after the entry setup
    returns; events fired before it registers its state listeners would
    be lost. ``_async_unsub_state_changed`` is assigned in the listener
    registration block at the end of the sequence.
    """
    bt = entry.runtime_data.climate
    assert bt is not None
    assert await wait_for(
        hass,
        lambda: not bt.startup_running and bt._async_unsub_state_changed is not None,
    )
    return bt


def form_default(form, key):
    """Return the value a form pre-fills ``key`` with.

    An entity selector carries its pre-fill as a suggested value rather than a
    schema default, so both places have to be read to see what the user is
    actually shown.
    """
    for marker in form["data_schema"].schema:
        if marker != key:
            continue
        description = getattr(marker, "description", None)
        if isinstance(description, dict) and "suggested_value" in description:
            return description["suggested_value"]
        default = getattr(marker, "default", None)
        assert default is not None and default is not vol.UNDEFINED, (
            f"{key} carries no pre-filled value"
        )
        return default()
    raise AssertionError(f"step {form['step_id']} publishes no field {key!r}")


def accepted_form(form, **overrides):
    """Return the submission a user accepting every pre-filled value sends.

    The submission carries what the form itself offers rather than what a test
    puts in a dict, so a pre-fill that disagrees with what the entry runs on
    reaches the handler the way the user would send it.
    """
    submission = {}
    for marker in form["data_schema"].schema:
        key = str(marker.schema)
        description = getattr(marker, "description", None)
        if isinstance(description, dict) and "suggested_value" in description:
            submission[key] = description["suggested_value"]
            continue
        default = getattr(marker, "default", None)
        if default is None or default is vol.UNDEFINED:
            continue
        value = default()
        if value is not vol.UNDEFINED:
            submission[key] = value
    return submission | overrides


async def click_through_the_options(hass, entry, **overrides):
    """Walk the options flow accepting every pre-filled value, and return the forms.

    This is "the user opened the settings and changed nothing": every step is
    submitted with what it offered. ``overrides`` replace single fields on the
    steps that publish them, for the user who changed exactly one thing.
    """
    result = await hass.config_entries.options.async_init(entry.entry_id)
    forms = []
    # A flow that keeps handing back the same step would otherwise hang the
    # suite instead of failing it. No step of this flow repeats, so the bound
    # is generous.
    for _ in range(MAX_FLOW_STEPS):
        if result["type"] != "form":
            break
        forms.append(result)
        step_overrides = {
            key: value
            for key, value in overrides.items()
            if any(marker == key for marker in result["data_schema"].schema)
        }
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], accepted_form(result, **step_overrides)
        )
    else:
        raise AssertionError(f"options flow did not finish: {result}")
    # A step that aborts also leaves the loop, and the caller would then read
    # the state the entry had before the flow ran.
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return forms


@contextlib.asynccontextmanager
async def counting_reloads(hass, entry):
    """Count the reloads of ``entry`` that happen inside the block.

    A reload restarts the thermostat, and one that lands while the previous
    one is still starting up arrives before the state has been restored. How
    many reloads a user action costs is therefore a behaviour, not a detail.
    """
    reloads = []
    original = hass.config_entries.async_reload

    async def counting(entry_id, **kwargs):
        if entry_id == entry.entry_id:
            reloads.append(entry_id)
        return await original(entry_id, **kwargs)

    with patch.object(hass.config_entries, "async_reload", counting):
        yield reloads


def profile_id(spec) -> str:
    """Name a parametrized case after the device form or wiring it drives."""
    return spec.name


def set_room_sensor(hass, value, unit=UnitOfTemperature.CELSIUS) -> None:
    """Publish an external room temperature reading in ``unit``."""
    hass.states.async_set(SENSOR_ID, str(value), {"unit_of_measurement": unit})


def set_room_humidity(hass, value) -> None:
    """Publish an external relative humidity reading in percent."""
    hass.states.async_set(HUMIDITY_ID, str(value), {"unit_of_measurement": "%"})


def mode_commands(events, entity_id: str) -> list[str]:
    """The hvac modes dispatched at ``entity_id``, whatever became of them.

    Read off the bus rather than off the device, because Home Assistant
    rejects a mode the entity does not offer before the entity ever sees it:
    a command that was never sent and one that was sent and refused are
    indistinguishable at the device.
    """
    return [
        event.data["service_data"]["hvac_mode"]
        for event in events
        if event.data["domain"] == CLIMATE_DOMAIN
        and event.data["service"] == SERVICE_SET_HVAC_MODE
        and event.data["service_data"].get("entity_id") == entity_id
    ]


def setpoint_commands(events, entity_id: str) -> list[dict[str, object]]:
    """The setpoint payloads dispatched at ``entity_id``, whatever became of them.

    Read off the bus for the same reason as ``mode_commands``, and for one
    more: Home Assistant throws a service call at an unavailable entity away
    before the entity sees it, so at the device a command that was never sent
    and one that was sent into an outage look exactly alike.
    """
    return [
        event.data["service_data"]
        for event in events
        if event.data["domain"] == CLIMATE_DOMAIN
        and event.data["service"] == SERVICE_SET_TEMPERATURE
        and event.data["service_data"].get("entity_id") == entity_id
    ]


def cooling_setpoint(call: float | dict[str, float]) -> float:
    """Return the cooling setpoint a recorded setpoint write carries.

    A cooler that publishes a band takes its cooling setpoint as the upper
    bound of that band; one that publishes a single setpoint takes it plain.
    """
    if isinstance(call, dict):
        return call[ATTR_TARGET_TEMP_HIGH]
    return call


def assert_on_device_grid(value: float, profile: DeviceProfile) -> None:
    """Fail unless ``value`` is a multiple of the device's setpoint step.

    A device only accepts setpoints on the grid it published, so every value
    that leaves the integration has to be zero-anchored on that grid — which
    is a different number per device form. ``value`` is in the device's own
    unit, like the step it is checked against.
    """
    step = profile.target_temperature_step
    assert step > 0, f"{profile.name} publishes no setpoint grid to check against"
    assert value == pytest.approx(round(value / step) * step, abs=1e-6)


def assert_write_is(value: float, expected: float, profile: DeviceProfile) -> None:
    """Fail unless ``value`` is ``expected`` as this device can express it.

    Both are in the device's own unit. ``assert_on_device_grid`` alone
    accepts any point on the grid, so it also passes for a write that
    carries an entirely different temperature; this pins the value as
    well, within the half step the grid costs, and without assuming
    which way the integration breaks a tie.
    """
    assert_on_device_grid(value, profile)
    half_step = profile.target_temperature_step / 2 + 1e-6
    assert value == pytest.approx(expected, abs=half_step)


def assert_profile_adopted(bt, profile: DeviceProfile) -> None:
    """Fail if Better Thermostat did not read this device's capabilities.

    The guard that keeps a parametrized axis honest: a device whose state
    arrived too late is read as a device without capabilities, and every
    assertion downstream then measures that one case instead of the profile.
    """
    trv = bt.real_trvs[profile.entity_id]
    assert trv.hvac_modes == list(profile.hvac_modes)
    # Home Assistant publishes the step as the device states it, unconverted,
    # so it is read in the unit everything else is published in.
    assert trv.target_temp_step == pytest.approx(
        _celsius_step(profile.target_temperature_step, published_unit(profile)),
        abs=1e-3,
    )
    for bound, read in (
        (profile.min_temp, trv.min_temp),
        (profile.max_temp, trv.max_temp),
    ):
        assert read == pytest.approx(
            _celsius(bound, profile.temperature_unit),
            abs=_bound_tolerance(profile, bound),
        )
    assert trv.capabilities().supports_off_mode is (HVACMode.OFF in profile.hvac_modes)
    assert trv.capabilities().supports_offset_write is (
        profile.offset_channel is not OffsetChannel.NONE
    )
    # The discovered valve surface, not the capability: every model carries a
    # quirk-driven valve override, so the capability is true for devices that
    # publish no valve entity at all.
    valve_entity = bool(trv.valve_position_entity and trv.valve_position_writable)
    assert valve_entity is (profile.valve_channel is ValveChannel.NUMBER_ENTITY)


def _bound_tolerance(profile: DeviceProfile, bound: float) -> float:
    """Return how far a bound Better Thermostat read may sit from the device's.

    A bound that survives publication is read exactly. One that Home
    Assistant rounded to its precision on the way out is only known to within
    half a precision step, and where inside that window the integration
    places it is its own business, as long as it is the device's bound it
    places there.

    A whole degree Fahrenheit is what that rounding produces for an entity
    that states no precision of its own, and the state does not say whether
    the entity stated one, so such a bound is only known to within half a
    degree whatever the profile's precision.
    """
    unit = published_unit(profile)
    published = published_temperature(profile, bound)
    if unit is UnitOfTemperature.FAHRENHEIT and published == round(published):
        return _celsius_step(1.0, unit) / 2
    if _celsius(published, unit) == pytest.approx(
        _celsius(bound, profile.temperature_unit), abs=1e-9
    ):
        return 1e-2
    return _celsius_step(published_precision(profile), unit) / 2


def _celsius(value: float, unit: UnitOfTemperature) -> float:
    """Convert a temperature reading from the device's unit to Celsius."""
    return TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS)


def _celsius_step(value: float, unit: UnitOfTemperature) -> float:
    """Convert a step from the device's unit to Celsius.

    A step is a difference, so a Fahrenheit step is scaled instead of run
    through the absolute conversion, which is the rule the integration
    applies to a reported step.
    """
    if unit is UnitOfTemperature.FAHRENHEIT:
        return round(value * 5.0 / 9.0, 4)
    return value
