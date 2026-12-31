"""Shared structural types for the model-fix quirk modules.

These Protocols describe the minimal Better Thermostat surface the quirk
helpers read, so every helper states what it needs from its host. No member
is assignable: a quirk reaches its device through Home Assistant services,
and keeps write state of its own in the TRV record's ``extra`` mapping.

The other direction is described here too. :class:`ModelQuirks` is what
every quirk module provides; each of the single-member Protocols after it
is one function or constant a module may add, and that the dispatch looks
for before it calls. A quirk module is a plain module, so each one lists
its own surface in a ``_Surface`` class and binds that class to every
Protocol it implements, which lets the type checker hold the module to the
signatures written here.

``climate.py`` binds the BetterThermostat entity to :class:`ModelFixHost`
under ``TYPE_CHECKING``, so a member declared here that the entity does not
provide is an error rather than a promise nobody checks.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Mapping, Sequence, Set
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    NamedTuple,
    Protocol,
    TypedDict,
    runtime_checkable,
)

if TYPE_CHECKING:
    from datetime import datetime

    from homeassistant.core import Context, HomeAssistant, State

    from custom_components.better_thermostat.core.decide import KernelState
    from custom_components.better_thermostat.core.write_log import TrvWriteLog
    from custom_components.better_thermostat.utils.const import CalibrationOutput
    from custom_components.better_thermostat.utils.telemetry import ValveCommand


class QuirkScratchpad(TypedDict, total=False):
    """Write state the quirk modules keep on a TRV record.

    Each key belongs to the one quirk module that reads and writes it. The
    record of what went out as the room temperature is forgotten when the TRV
    is released, see ``Trv.forget_external_temperature_writes``.
    """

    _trvzb_valve_bump_seq: int
    """Sequence number of the TRVZB valve bump scheduled last."""

    _trvzb_valve_bump_task: asyncio.Task[None]
    """Delayed TRVZB valve write that follows a bump."""

    _zwa021_valve_mode_engaged: bool
    """Whether the ZWA021 manufacturer-specific valve mode went through."""

    _zwa021_external_temperature_last_sent: float
    """Last room temperature reported to the ZWA021, in °C."""

    _zwa021_external_temperature_sent_at: float
    """Monotonic time of the last report, for the periodic refresh."""

    _danfoss_external_sensor_celsius: float
    """Room temperature the Danfoss Ally external room sensor input was last
    written, in degrees Celsius, as the input holds it."""

    _danfoss_external_sensor_written_at: float
    """Monotonic clock reading, in seconds, of that write."""

    _shelly_blu_external_temperature_celsius: float
    """Room temperature the Shelly BLU TRV external temperature number was
    last written, in degrees Celsius, as the number holds it."""

    _shelly_blu_external_temperature_written_at: float
    """Monotonic clock reading, in seconds, of that write."""

    _shelly_blu_external_temperature_missing_logged: bool
    """Whether the missing Shelly BLU TRV external temperature number has
    been reported in the log."""

    _liljebagge_heating: bool
    """Whether the IKEA LILJEBAGGE was last given its heating setpoint."""

    _liljebagge_switched_at: float
    """Monotonic clock reading, in seconds, of the last switch between the
    LILJEBAGGE's heating and closing setpoints."""

    _liljebagge_handovers: int
    """The TRV's handover count when the LILJEBAGGE's state was last chosen."""

    _liljebagge_write_id: int
    """The TRV's last setpoint write id when the LILJEBAGGE's state was last
    chosen; a hold is in force only once a write went out after it."""


class ModelFixTrv(Protocol):
    """Minimal per-TRV record the model fixes read."""

    @property
    def advanced(self) -> Mapping[str, object]:
        """Per-TRV advanced options, keyed by option name."""
        ...

    @property
    def integration(self) -> str:
        """Integration that owns the physical TRV."""
        ...

    @property
    def local_temperature_calibration_entity(self) -> str | None:
        """Discovered entity that publishes this TRV's local offset."""
        ...

    @local_temperature_calibration_entity.setter
    def local_temperature_calibration_entity(self, value: str | None) -> None:
        """Cache the discovered local offset entity."""
        ...

    @property
    def model(self) -> str:
        """Device model string."""
        ...

    @property
    def current_temperature(self) -> float | None:
        """Temperature the TRV reports, in °C; None while it reports none."""
        ...

    @property
    def min_temp(self) -> float | None:
        """Lowest setpoint the TRV publishes, in °C; None while unknown."""
        ...

    @property
    def max_temp(self) -> float:
        """Highest setpoint the TRV publishes, in °C."""
        ...

    @property
    def commanded_setpoint(self) -> float | None:
        """Setpoint last sent to the TRV, in °C; None while none was sent."""
        ...

    @property
    def last_setpoint_write_id(self) -> int:
        """Id of the last setpoint write that went out to the TRV."""
        ...

    @property
    def handovers(self) -> int:
        """How often the TRV was released to the user or taken back."""
        ...

    @property
    def calibration(self) -> CalibrationOutput | None:
        """What Better Thermostat writes to calibrate the TRV, if anything."""
        ...

    @property
    def calibration_offset_ignored(self) -> bool:
        """Whether the model's quirk says the TRV ignores its offset."""
        ...

    @property
    def extra(self) -> QuirkScratchpad:
        """Scratch space a quirk keeps its own write state in."""
        ...

    @property
    def external_temperature_writes_forgotten(self) -> int:
        """How often the record of the room temperature sent was dropped."""
        ...

    @property
    def model_quirks(self) -> ModelQuirks:
        """Quirk module loaded for the TRV."""
        ...

    @property
    def last_valve_percent(self) -> float | None:
        """Valve opening last commanded, or None while none is on record.

        Nothing is on record before the first write, nor after a quirk
        forgot a write the device did not take.
        """
        ...

    @property
    def calibration_balance(self) -> ValveCommand | None:
        """Valve command the calibration last computed; None while it has none."""
        ...

    @property
    def write_log(self) -> TrvWriteLog:
        """What went out to the TRV, channel by channel."""
        ...

    def forget_valve_write(self) -> None:
        """Forget the valve opening last commanded, so the next cycle writes it."""
        ...


class QuirkTaskOwner(Protocol):
    """Where a quirk starts work that runs past the call that scheduled it."""

    def create_task(
        self, coro: Coroutine[Any, Any, None], name: str | None = None
    ) -> asyncio.Task[None] | None:
        """Start ``coro`` as a task the thermostat cancels on removal.

        Returns ``None``, and starts nothing, once the thermostat is being
        removed.
        """
        ...


class ModelFixHost(Protocol):
    """Minimal BetterThermostat surface the model-fix quirks read."""

    @property
    def room_temperature(self) -> float | None:
        """Room temperature Better Thermostat is regulating on.

        None while no reading is available, which the entity reports from
        construction until the startup sequence has resolved a temperature.
        """
        ...

    @property
    def heat_target_temperature(self) -> float:
        """Setpoint Better Thermostat is regulating towards."""
        ...

    @property
    def in_maintenance(self) -> bool:
        """Whether a valve maintenance run is under way."""
        ...

    @property
    def devices_released(self) -> bool:
        """Whether the room's devices are the user's, so nothing is sent to them."""
        ...

    @property
    def released_trvs(self) -> Set[str]:
        """The TRVs the user has released one by one; nothing is sent to them."""
        ...

    @property
    def device_name(self) -> str:
        """Name of the Better Thermostat instance, for log lines."""
        ...

    @property
    def context(self) -> Context | None:
        """Origin passed straight back into service calls.

        A command a quirk issues is attributed to the same origin as the
        rest of the cycle.
        """
        ...

    @property
    def hass(self) -> HomeAssistant:
        """Home Assistant core the BetterThermostat instance is attached to."""
        ...

    @property
    def entity_id(self) -> str:
        """Entity id of the Better Thermostat climate entity itself."""
        ...

    @property
    def unique_id(self) -> str:
        """Unique id of the thermostat, which its entity id's changes leave alone."""
        ...

    @property
    def kernel_state(self) -> KernelState:
        """Controller-side state of the thermostat.

        Its control mode names the temperature the room is controlled on:
        the room sensor's while it stands on ``OPTIMAL``, the TRVs' own on
        the rungs below.
        """
        ...

    @property
    def sensor_entity_id(self) -> str:
        """Entity id of the room temperature sensor."""
        ...

    @property
    def window_sensor_entity_id(self) -> str | None:
        """Entity id of the window sensor, if one is configured."""
        ...

    @property
    def door_sensor_entity_id(self) -> str | None:
        """Entity id of the door sensor, if one is configured."""
        ...

    @property
    def real_trvs(self) -> Mapping[str, ModelFixTrv]:
        """Per-TRV records, keyed by climate entity id."""
        ...

    @property
    def task_manager(self) -> QuirkTaskOwner:
        """Owner of the background work the thermostat cancels on removal."""
        ...

    @property
    def is_removed(self) -> bool:
        """Whether the thermostat has been removed from Home Assistant."""
        ...


class OffsetConventionHost(Protocol):
    """Surface the offset sign conversion reads from its caller.

    The conversion runs inside the adapters as well as in the shell, so it
    asks for no more than an adapter's host provides.
    """

    @property
    def hass(self) -> HomeAssistant:
        """Home Assistant core the caller is attached to."""
        ...

    @property
    def real_trvs(self) -> Mapping[str, ModelFixTrv]:
        """Per-TRV records, keyed by climate entity id."""
        ...


class RegistryHost(Protocol):
    """Surface a quirk reads Home Assistant's registries through.

    The config flow asks some quirks before any thermostat exists, so this
    asks for no more than a flow provides.
    """

    @property
    def hass(self) -> HomeAssistant:
        """Home Assistant core the caller is attached to."""
        ...


class QuirkLoaderHost(Protocol):
    """Surface the quirk loader reads from its caller."""

    @property
    def device_name(self) -> str:
        """Name of the caller, for log lines."""
        ...

    @property
    def hass(self) -> HomeAssistant:
        """Home Assistant core the caller is attached to."""
        ...


@runtime_checkable
class ModelQuirks(Protocol):
    """Functions every model quirk module provides.

    The dispatch in ``model_quirks.py`` calls these without asking first.
    Each takes the Better Thermostat host as its first argument, which the
    modules name ``self``. The parameters are positional only here, so their
    names are not part of the contract.
    """

    def fix_local_calibration(
        self, host: ModelFixHost, entity_id: str, calibration_offset: float, /
    ) -> float:
        """Return the calibration offset the TRV is to be written."""
        ...

    def fix_target_temperature_calibration(
        self, host: ModelFixHost, entity_id: str, temperature: float, /
    ) -> float:
        """Return the setpoint the TRV is to be written."""
        ...

    async def override_set_hvac_mode(
        self, host: ModelFixHost, entity_id: str, hvac_mode: str, /
    ) -> bool:
        """Write the HVAC mode the model's own way; True when it did."""
        ...

    async def override_set_temperature(
        self, host: ModelFixHost, entity_id: str, temperature: float, /
    ) -> bool:
        """Write the setpoint the model's own way; True when it did."""
        ...


class OffsetResetNotSentError(Exception):
    """The reset of a TRV's calibration offset to 0 could not be sent.

    Home Assistant drops an unavailable entity from a service call and
    returns as if the call went out, so a reset aimed at an unavailable
    offset entity changes nothing on the device. An initial tweak raises
    this instead; the TRV is then initialised again once it reports.

    Parameters
    ----------
    entity_id : str
        The offset entity the reset was meant for.
    observed_at : datetime | None
        When the unavailable state the reset was dropped for was last
        updated; None when it is not known.
    remote_sensing_read : tuple[str, datetime | None] | None
        The TRV's remote-sensing sensor and when the state the tweak read
        before the reset was last updated, None for a sensor without a
        state. None when the tweak read no such sensor.
    """

    def __init__(
        self,
        entity_id: str,
        observed_at: datetime | None = None,
        remote_sensing_read: tuple[str, datetime | None] | None = None,
    ) -> None:
        super().__init__(entity_id)
        self.entity_id = entity_id
        self.observed_at = observed_at
        self.remote_sensing_read = remote_sensing_read


@runtime_checkable
class InitialTweakQuirk(Protocol):
    """A quirk that prepares its device once the TRV is set up."""

    async def initial_tweak(self, host: ModelFixHost, entity_id: str, /) -> None:
        """Bring the device's own settings in line with Better Thermostat.

        Raises :class:`OffsetResetNotSentError` when the offset to reset is
        unavailable on a TRV that is calibrated through its offset or
        ignores it.
        """
        ...


@runtime_checkable
class LowestSetpointQuirk(Protocol):
    """A quirk that knows the published minimum means something else."""

    def lowest_setpoint(
        self, host: ModelFixHost, entity_id: str, lowest: float, /
    ) -> float:
        """Return the lowest setpoint to write, in Celsius."""
        ...


@runtime_checkable
class UnknownStateQuirk(Protocol):
    """A quirk that can tell an ``unknown`` state from a missing device."""

    def trv_state_unknown_as_available(
        self, host: ModelFixHost, entity_id: str, /
    ) -> bool:
        """Whether ``unknown`` is how the model reports operating."""
        ...


@runtime_checkable
class SetpointOffsetQuirk(Protocol):
    """A quirk that knows on which side its device applies the offset."""

    def local_calibration_shifts_setpoint(
        self, host: ModelFixHost, entity_id: str, /
    ) -> bool:
        """Whether the device adds the offset to its setpoint."""
        ...


@runtime_checkable
class InvertedOffsetQuirk(Protocol):
    """A quirk that knows its device applies the offset with the opposite sign."""

    def local_calibration_inverted(
        self, host: OffsetConventionHost, entity_id: str, /
    ) -> bool:
        """Whether the device subtracts the offset from its reading."""
        ...


@runtime_checkable
class OffsetRangeQuirk(Protocol):
    """A quirk that knows its device applies only part of the offset range it publishes.

    The bounds are in the device's own convention, as its calibration entity
    holds them. An offset beyond them is accepted by the entity and left
    unapplied by the device.
    """

    MIN_CALIBRATION_OFFSET: Final[float]
    """Lowest offset the device applies, in Kelvin."""

    MAX_CALIBRATION_OFFSET: Final[float]
    """Highest offset the device applies, in Kelvin."""


@runtime_checkable
class IgnoredOffsetQuirk(Protocol):
    """A quirk that knows when its device ignores its calibration offset.

    The answer may depend on how the device is paired: the same model can
    apply its offset through one integration and ignore it through another.
    """

    def calibration_offset_ignored(self, host: RegistryHost, entity_id: str, /) -> bool:
        """Whether the device leaves every offset written to it unapplied."""
        ...


@runtime_checkable
class PlausibleTemperatureQuirk(Protocol):
    """A quirk that knows a value its device reports in place of a measurement."""

    def is_plausible_trv_temperature(
        self, host: ModelFixHost, entity_id: str, reading: float, /
    ) -> bool:
        """Whether ``reading``, in Celsius, can be a measurement of the device."""
        ...


@runtime_checkable
class ValveQuirk(Protocol):
    """A quirk that drives its device's valve itself."""

    async def override_set_valve(
        self, host: ModelFixHost, entity_id: str, percent: int, /
    ) -> bool:
        """Write the valve opening; True when the quirk took it."""
        ...


@runtime_checkable
class ValveChannelQuirk(Protocol):
    """A valve quirk that can tell whether its device offers a valve to write."""

    def has_valve_channel(self, host: ModelFixHost, entity_id: str, /) -> bool:
        """Whether ``override_set_valve`` has a device entity to write to."""
        ...


class ValveReading(NamedTuple):
    """One device entity that reports what a valve write put there.

    Attributes
    ----------
    state : State | None
        The entity's current state, None when it has none
    expected_value : float
        The value the entity holds once the device took the commanded
        opening, in the entity's own units: the value the write sent it
    """

    state: State | None
    expected_value: float


@runtime_checkable
class ValveReadingsQuirk(Protocol):
    """A valve quirk that can name the entities its valve write sets."""

    def valve_readings(
        self, host: ModelFixHost, entity_id: str, percent: int, /
    ) -> Sequence[ValveReading]:
        """Return the entities a write of ``percent`` set, with what each holds.

        An empty answer means nothing can be read back at the moment.
        """
        ...


@runtime_checkable
class SingleValveWriteQuirk(Protocol):
    """A valve quirk that can answer for each write it splits a position into."""

    def single_valve_write_readings(
        self, host: ModelFixHost, entity_id: str, percent: int, /
    ) -> Sequence[ValveReading]:
        """Return the entities one write of ``percent`` set, with what each holds.

        The answer holds while a further write of the same position is due.
        """
        ...


@runtime_checkable
class ExternalTemperatureQuirk(Protocol):
    """A quirk that mirrors the room temperature into its device."""

    async def maybe_set_external_temperature(
        self, host: ModelFixHost, entity_id: str, temperature: float, /
    ) -> bool:
        """Write the room temperature to the device; True when it did."""
        ...


# Hours between two valve maintenance runs for a TRV whose quirks set none.
DEFAULT_VALVE_MAINTENANCE_INTERVAL_HOURS: Final = 7 * 24


@runtime_checkable
class MaintenanceIntervalQuirk(Protocol):
    """A quirk that sets how often its valve is exercised."""

    VALVE_MAINTENANCE_INTERVAL_HOURS: Final[int]
    """Hours between two valve maintenance runs."""


@runtime_checkable
class ValveKeepaliveQuirk(Protocol):
    """A quirk whose device forgets a valve opening it is not written again."""

    VALVE_KEEPALIVE_INTERVAL_SECONDS: Final[float]
    """Seconds after a valve write at which the same opening is written again."""


__all__ = [
    "DEFAULT_VALVE_MAINTENANCE_INTERVAL_HOURS",
    "ExternalTemperatureQuirk",
    "IgnoredOffsetQuirk",
    "InitialTweakQuirk",
    "InvertedOffsetQuirk",
    "LowestSetpointQuirk",
    "MaintenanceIntervalQuirk",
    "ModelFixHost",
    "ModelFixTrv",
    "ModelQuirks",
    "OffsetConventionHost",
    "OffsetRangeQuirk",
    "QuirkLoaderHost",
    "QuirkScratchpad",
    "SetpointOffsetQuirk",
    "SingleValveWriteQuirk",
    "UnknownStateQuirk",
    "ValveChannelQuirk",
    "ValveKeepaliveQuirk",
    "ValveQuirk",
    "ValveReading",
    "ValveReadingsQuirk",
]
