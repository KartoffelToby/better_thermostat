"""Delegate adapter."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import contextlib
from dataclasses import dataclass
from datetime import datetime
import logging
import math
import re
import time
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.importlib import async_import_module
from homeassistant.util import dt as dt_util

from custom_components.better_thermostat.utils.helpers import (
    SETPOINT_MATCH_TOLERANCE,
    celsius_to_system_temperature,
    defers_to_bound_sensor,
    device_released,
    published_setpoint_grid,
    round_by_step,
    sibling_disabled_at_write,
    supports_single_target_temperature,
    supports_temperature_range,
)

from ..model_fixes.model_quirks import (
    highest_applied_calibration_offset,
    local_calibration_inverted,
    lowest_applied_calibration_offset,
    offset_from_device,
    offset_to_device,
    override_set_hvac_mode,
)
from ..model_fixes.types import ValveChannelQuirk, ValveQuirk
from ..utils.clock import wait_for_ha_timer
from ..utils.retry import (
    DeviceCallTimeoutError,
    WriteWithheldError,
    async_retry,
    command_cancellation_as_disconnect,
    device_call_deadline,
)
from .types import TrvAdapter

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant, State

    from custom_components.better_thermostat.climate import BetterThermostat

    from .types import AdapterHost, AdapterProbeHost

_LOGGER = logging.getLogger(__name__)

_ADAPTER_PACKAGE: Final = "custom_components.better_thermostat.adapters"

_OUT_OF_RANGE_TRANSLATION_KEYS: Final = frozenset(
    {"temp_out_of_range", "temperature_out_of_range"}
)
_OUT_OF_RANGE_RE: Final = re.compile(
    r"out of range|temp_out_of_range|accepted range|valid range|"
    r"above (?:the )?max(?:imum)?|exceeds .*max|max_heat_setpoint_limit|"
    r"too high|greater than .*max|must be <=",
    re.IGNORECASE,
)
_LOWER_BOUND_REFUSAL_RE: Final = re.compile(
    r"below (?:the )?min(?:imum)?|under .*min|min_heat_setpoint_limit|"
    r"too low|less than .*min|must be >=",
    re.IGNORECASE,
)
_MAX_OUT_OF_RANGE_STEP_DOWNS: Final = 10


class _SetpointOutOfRangeError(ServiceValidationError):
    """Wrap a setpoint refusal so ``async_retry`` stops on the first attempt."""

    def __init__(self, original: Exception) -> None:
        super().__init__(str(original))
        self.original = original


def _placeholder_float(placeholders: object, key: str) -> float | None:
    """Return a finite float for ``key`` from translation placeholders."""
    if not isinstance(placeholders, Mapping) or key not in placeholders:
        return None
    try:
        value = float(placeholders[key])
    except TypeError, ValueError:
        return None
    return value if math.isfinite(value) else None


def _has_preserved_range_high(state: State | None, outgoing_low: float) -> bool:
    """Return True when a range-only entity preserves ``target_temp_high`` above ``outgoing_low``."""
    if state is None or not isinstance(getattr(state, "attributes", None), Mapping):
        return False
    if not isinstance(state.attributes.get("supported_features", 0), int):
        return False
    if not supports_temperature_range(state) or supports_single_target_temperature(
        state
    ):
        return False
    try:
        high = float(state.attributes["target_temp_high"])
    except KeyError, TypeError, ValueError:
        return False
    return math.isnan(high) or high > outgoing_low


def _is_out_of_range_refusal(
    exc: Exception,
    *,
    candidate_system: float | None = None,
    has_preserved_range_high: bool = False,
) -> bool:
    """Return True when ``exc`` reports the outgoing heating setpoint above the ceiling."""
    if not isinstance(exc, HomeAssistantError):
        return False
    if _LOWER_BOUND_REFUSAL_RE.search(str(exc)) is not None:
        return False
    if (
        isinstance(exc, ServiceValidationError)
        and getattr(exc, "translation_key", None) in _OUT_OF_RANGE_TRANSLATION_KEYS
    ):
        placeholders = getattr(exc, "translation_placeholders", None)
        reported_temperature = _placeholder_float(placeholders, "check_temp")
        reported_minimum = _placeholder_float(placeholders, "min_temp")
        compared_temperature = (
            reported_temperature
            if reported_temperature is not None
            else candidate_system
        )
        if (
            compared_temperature is not None
            and reported_minimum is not None
            and compared_temperature < reported_minimum
        ):
            return False
        if (
            reported_temperature is not None
            and candidate_system is not None
            and not math.isclose(
                reported_temperature, candidate_system, rel_tol=0.0, abs_tol=1e-9
            )
        ):
            return False
        if has_preserved_range_high and reported_temperature is None:
            return False
        return True
    if has_preserved_range_high:
        return False
    return _OUT_OF_RANGE_RE.search(str(exc)) is not None


class AdapterContractError(ImportError):
    """An adapter module imported but lacks a member of :class:`.TrvAdapter`.

    It derives from ``ImportError``: a module that cannot serve as an
    adapter is as unusable as one that cannot be imported, and every
    handler of the import failure handles it the same way.
    """


async def _import_adapter(hass: HomeAssistant, name: str) -> TrvAdapter:
    """Import one adapter module and check that it provides every member.

    Raises
    ------
    ImportError
        The module cannot be imported
    AdapterContractError
        The module imported but lacks a member of :class:`.TrvAdapter`
    """
    # Held as ``object`` so the check below narrows it: the type checker does
    # not narrow a ``ModuleType``, whose attributes are read-only, to a
    # protocol whose members are not.
    module: object = await async_import_module(hass, f"{_ADAPTER_PACKAGE}.{name}")
    if not isinstance(module, TrvAdapter):
        raise AdapterContractError(
            f"adapter module {name} lacks a member of the adapter protocol"
        )
    return module


async def load_adapter(
    self: AdapterProbeHost, integration: str, entity_id: str
) -> TrvAdapter:
    """Load the adapter module that speaks to one integration.

    An integration without an adapter module of its own is served by the
    generic adapter, and so is one whose module lacks a member of
    :class:`.TrvAdapter`. The error that leads there is logged with its
    traceback: a broken adapter module reads exactly like an unsupported
    ecosystem from the outside, and only the traceback tells them apart.

    Parameters
    ----------
    self : AdapterProbeHost
        The Better Thermostat climate entity instance, or the config flow
        standing in for it
    integration : str
        Name of the integration owning the TRV
    entity_id : str
        Entity ID of the TRV the adapter is loaded for

    Returns
    -------
    TrvAdapter
        The adapter module

    Raises
    ------
    ImportError
        The generic adapter itself cannot be imported, or lacks a member of
        :class:`.TrvAdapter`
    """
    if integration == "generic_thermostat":
        integration = "generic"

    try:
        adapter = await _import_adapter(self.hass, integration)
        _LOGGER.debug(
            "better_thermostat %s: uses adapter %s for trv %s",
            self.device_name,
            integration,
            entity_id,
        )
    except Exception:
        _LOGGER.debug(
            "better_thermostat %s: adapter %s could not be imported for trv %s",
            self.device_name,
            integration,
            entity_id,
            exc_info=True,
        )
        adapter = await _import_adapter(self.hass, "generic")
        _LOGGER.info(
            "better_thermostat %s: integration: %s isn't native supported, feel free to open an issue, fallback adapter %s",
            self.device_name,
            integration,
            "generic",
        )

    return adapter


def _adapter(self: AdapterHost, entity_id: str) -> TrvAdapter:
    """Answer the adapter module of the TRV.

    Raises
    ------
    KeyError
        The thermostat holds no TRV under ``entity_id``
    """
    return self.real_trvs[entity_id].adapter


async def init(self: AdapterHost, entity_id: str) -> None:
    """Init adapter.

    Transient unavailability is handled inside the adapter's
    ``wait_for_calibration_entity_or_timeout`` (6 × 5 s polls). The call
    is invoked under a 30 s outer budget in ``_initialize_trvs``.
    """
    return await _adapter(self, entity_id).init(self, entity_id)


@async_retry(retries=5)
async def get_calibration_offset(self: AdapterHost, entity_id: str) -> float:
    """Get current offset, in Better Thermostat's convention."""
    device_offset = await _adapter(self, entity_id).get_calibration_offset(
        self, entity_id
    )
    return offset_from_device(self, entity_id, device_offset)


@async_retry(retries=5)
async def get_calibration_offset_step(self: AdapterHost, entity_id: str) -> float:
    """Get offset steps."""
    return await _adapter(self, entity_id).get_calibration_offset_step(self, entity_id)


@async_retry(retries=5)
async def get_min_calibration_offset(self: AdapterHost, entity_id: str) -> float:
    """Get min offset, in Better Thermostat's convention.

    For a device that negates its offset this is the negation of the
    highest offset the device applies. A device applies every offset its
    calibration entity accepts, unless its model's quirk names a narrower
    range.
    """
    trv = self.real_trvs[entity_id]
    adapter = trv.adapter
    if local_calibration_inverted(self, entity_id):
        highest = highest_applied_calibration_offset(
            trv.model_quirks, await adapter.get_max_calibration_offset(self, entity_id)
        )
        return offset_from_device(self, entity_id, highest)
    return lowest_applied_calibration_offset(
        trv.model_quirks, await adapter.get_min_calibration_offset(self, entity_id)
    )


@async_retry(retries=5)
async def get_max_calibration_offset(self: AdapterHost, entity_id: str) -> float:
    """Get max offset, in Better Thermostat's convention.

    For a device that negates its offset this is the negation of the
    lowest offset the device applies. A device applies every offset its
    calibration entity accepts, unless its model's quirk names a narrower
    range.
    """
    trv = self.real_trvs[entity_id]
    adapter = trv.adapter
    if local_calibration_inverted(self, entity_id):
        lowest = lowest_applied_calibration_offset(
            trv.model_quirks, await adapter.get_min_calibration_offset(self, entity_id)
        )
        return offset_from_device(self, entity_id, lowest)
    return highest_applied_calibration_offset(
        trv.model_quirks, await adapter.get_max_calibration_offset(self, entity_id)
    )


def setpoint_write_step(self: BetterThermostat, entity_id: str) -> float:
    """Return the step, as a °C delta, a setpoint is written to the TRV on.

    Step precedence: per-TRV > global config > default 0.5. Both sources
    hold a Celsius step, matching the Celsius temperature being rounded; the
    device's raw attribute carries the device's unit and is therefore not a
    candidate here. A TRV Home Assistant publishes in whole degrees
    Fahrenheit is written on whole degrees: those are the only setpoints it
    reports back as written.
    """
    trv = self.real_trvs.get(entity_id)
    per_trv_step = trv.target_temp_step if trv is not None else None
    global_cfg_step = self.bt_target_temperature_step
    if global_cfg_step in (0, 0.0):
        global_cfg_step = None
    step = float(per_trv_step or global_cfg_step or 0.5)
    return published_setpoint_grid(
        step, self.hass.states.get(entity_id), self.hass.config.units.temperature_unit
    )


async def set_temperature(
    self: BetterThermostat, entity_id: str, temperature: float | str | None
) -> None:
    """Set new target temperature.

    Round to device step if known and clamp to min/max before delegating.
    The TRV's recorded setpoint follows the value that actually goes out.

    A target that is not a number is refused rather than replaced by a
    stand-in. A stand-in is indistinguishable from a setpoint the user
    asked for: a device that reports a range would receive its lower
    bound, and a device that reports none would receive the stand-in
    itself. NaN and the infinities are refused on the same grounds:
    ``float()`` takes them, rounding carries them through, and the clamp
    turns them into a bound — a NaN target would reach the device as its
    maximum setpoint.

    A setpoint withheld because the device was released while it waited
    for an attempt is not sent, and is no failure either.
    """
    # Normalize input to float early
    t: float | None = None
    if temperature is not None:
        try:
            t = float(temperature)
        except TypeError, ValueError:
            t = None
    if t is None or not math.isfinite(t):
        _LOGGER.error(
            "better_thermostat %s: target temperature %r for %s is not a number, "
            "nothing was written",
            self.device_name,
            temperature,
            entity_id,
        )
        return

    rounded, step = _onto_device_grid(self, entity_id, t)

    if rounded != t:
        _LOGGER.debug(
            "better_thermostat %s: delegate.set_temperature rounded %s -> %s (step=%s)",
            self.device_name,
            t,
            rounded,
            step,
        )
    # The recorded setpoint is what the TRV event handler compares an inbound
    # report against to tell BT's own write apart from someone turning the
    # knob. The state change this write causes can be handled while the
    # service call is still in flight, so the value is recorded before it goes
    # out: recorded afterwards, the device's echo would arrive while the
    # previous value still stood and would be adopted as a user setpoint.
    # ``set_calibration_offset`` records after its write for the opposite reason: its
    # record says a calibration command is in flight, which a write that never
    # went out must not claim.
    trv = self.real_trvs[entity_id]
    adapter_write = _adapter(self, entity_id).set_temperature

    async def _write_checked(
        host: BetterThermostat, target: str, payload: float
    ) -> None:
        candidate_system = celsius_to_system_temperature(host.hass, payload)
        has_preserved_high = _has_preserved_range_high(
            host.hass.states.get(target), candidate_system
        )
        try:
            await adapter_write(host, target, payload)
        except Exception as exc:
            if _is_out_of_range_refusal(
                exc,
                candidate_system=candidate_system,
                has_preserved_range_high=has_preserved_high,
            ):
                raise _SetpointOutOfRangeError(exc) from exc
            raise

    candidate = rounded
    initial_ceiling = trv.held_ceiling
    warned_ceiling = False
    for step_down in range(_MAX_OUT_OF_RANGE_STEP_DOWNS + 1):
        attempt_maximum = trv.max_temp
        trv.commanded_setpoint = candidate
        try:
            with contextlib.suppress(WriteWithheldError):
                await _write_on_channel(
                    self,
                    entity_id,
                    "temperature",
                    f"setpoint {candidate}",
                    _write_checked,
                    candidate,
                )
        except _SetpointOutOfRangeError as refused:
            lowered = trv.lower_setpoint_ceiling(
                candidate, step, published_max=attempt_maximum
            )
            if lowered is None or step_down >= _MAX_OUT_OF_RANGE_STEP_DOWNS:
                if (
                    trv.min_temp is not None
                    and candidate <= trv.min_temp + SETPOINT_MATCH_TOLERANCE
                ):
                    if (
                        initial_ceiling is not None
                        and initial_ceiling.published == trv.max_temp
                    ):
                        trv.held_ceiling = initial_ceiling
                    elif (
                        trv.held_ceiling is not None
                        and trv.held_ceiling.published == trv.max_temp
                    ):
                        trv.held_ceiling = None
                raise refused.original from None
            if not warned_ceiling:
                _LOGGER.warning(
                    "better_thermostat %s: %s refused setpoint %s as out of range; "
                    "lowering setpoint ceiling to %s",
                    self.device_name,
                    entity_id,
                    candidate,
                    lowered,
                )
                warned_ceiling = True
            else:
                _LOGGER.debug(
                    "better_thermostat %s: %s refused setpoint %s as out of range; "
                    "lowering setpoint ceiling to %s",
                    self.device_name,
                    entity_id,
                    candidate,
                    lowered,
                )
            candidate = lowered
            continue
        return


def _onto_device_grid(
    self: BetterThermostat, entity_id: str, temperature: float
) -> tuple[float, float]:
    """Round a finite setpoint onto the TRV's step and clamp it to its range.

    The top of that range is the highest setpoint the device holds, which can
    be one step below the maximum it publishes.

    Returns the value and the step it was rounded by.
    """
    t = temperature
    # Initialize step with default value
    step = 0.5
    try:
        step = setpoint_write_step(self, entity_id)
        rounded = round_by_step(float(t), step)
    except TypeError, ValueError, OverflowError:
        rounded = float(t)

    # Clamp to the device range once startup has read its minimum
    trv = self.real_trvs.get(entity_id)
    if trv is not None and trv.min_temp is not None:
        low = float(trv.min_temp)
        high = float(trv.setpoint_ceiling)
        if rounded < low:
            rounded = low
        elif rounded > high:
            rounded = high

    return rounded, step


def setpoint_on_device_grid(
    self: BetterThermostat, entity_id: str, temperature: float
) -> float:
    """Return the setpoint :func:`set_temperature` writes for ``temperature``.

    The TRV holds and reports that value, not the one asked for, so a
    comparison against the TRV's report has to use it.
    """
    if not math.isfinite(temperature):
        return temperature
    return _onto_device_grid(self, entity_id, temperature)[0]


async def set_hvac_mode(self: AdapterHost, entity_id: str, hvac_mode: str) -> bool:
    """Set a new hvac mode on the TRV.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to write to
    hvac_mode : str
        The mode to switch the TRV to

    Returns
    -------
    bool
        True when the mode went out, False when every attempt raised

    Raises
    ------
    DeviceCallTimeoutError
        When the write did not return within ``DEVICE_CALL_TIMEOUT_S``. Unlike
        a refusal, the device may still apply the mode once it answers.
    """
    write = _adapter(self, entity_id).set_hvac_mode
    try:
        await _write_on_channel(
            self, entity_id, "hvac_mode", f"hvac mode {hvac_mode}", write, hvac_mode
        )
    except DeviceCallTimeoutError:
        raise
    except Exception:  # noqa: BLE001 - _write_on_channel logged the failure
        return False
    return True


async def write_hvac_mode(self: AdapterHost, entity_id: str, hvac_mode: str) -> bool:
    """Put an hvac mode on the TRV the way its model takes it.

    Every TRV mode write goes through here. A model quirk's
    ``override_set_hvac_mode`` is asked first, since some models reach a
    mode through a write of their own, a preset for instance, and take the
    plain mode as something else. Only a quirk that answers it did not
    handle the mode leaves it to :func:`set_hvac_mode`.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to write to
    hvac_mode : str
        The mode to switch the TRV to

    Returns
    -------
    bool
        True when the quirk handled the mode or the adapter's write went
        out, False when the device is released or every adapter attempt
        raised

    Raises
    ------
    DeviceCallTimeoutError
        When the quirk's or the adapter's write did not return within
        ``DEVICE_CALL_TIMEOUT_S``
    """
    if device_released(self, entity_id):
        return False
    if await override_set_hvac_mode(self, entity_id, hvac_mode) is not False:
        return True
    return await set_hvac_mode(self, entity_id, hvac_mode)


# A path a TRV write goes out through, the key its reachability is kept
# under. The two valve paths are tried one after the other for the same
# position, so each keeps a reachability of its own.
type WritePath = Literal[
    "temperature", "hvac_mode", "offset", "valve override", "valve adapter"
]

# How often an outage that goes on is named again in the log.
OUTAGE_REPORT_INTERVAL_S: Final = 3600.0


@dataclass
class WriteOutage:
    """A write channel of one TRV whose last write spent every attempt.

    Attributes
    ----------
    since : datetime
        When the attempts were spent.
    reported_at : float
        Monotonic time the outage was last named at WARNING.
    """

    since: datetime
    reported_at: float


async def _write_on_channel[H: AdapterHost, T, R](
    self: H,
    entity_id: str,
    channel: WritePath,
    what: str,
    write: Callable[[H, str, T], Awaitable[R]],
    value: T,
) -> R:
    """Put one value on one write channel of the TRV and answer the write's answer.

    The write runs under the room's control lock, so every attempt it
    makes is time the other TRVs of the room wait. A channel whose writes
    have been going through gets the retry chain, which covers a dropped
    message within the cycle. A channel whose last write spent that chain
    and still raised gets one attempt: the device is out of reach, the next
    cycle asks again anyway, and the chain would cost the room its backoff
    on every cycle. Only a write that goes through ends the outage. A TRV
    that keeps dropping out and coming back, or that takes a write while
    raising, keeps costing one attempt per write rather than a chain per
    return. The outage is named at WARNING when it begins, once an hour
    while it lasts, and at INFO when it ends.

    No attempt starts once the device is released, so a retry still due
    then, and a write that follows another one inside an adapter, is not
    sent; the write raises :class:`WriteWithheldError` instead and leaves
    the channel's reachability as it was.

    Each attempt is bounded by ``DEVICE_CALL_TIMEOUT_S``. A write that does
    not return by then is cancelled and fails like one that raised, without
    the rest of the retry chain: the device did not answer, and the room has
    already waited the full deadline for it.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to write to
    channel : WritePath
        The path the write goes out through, the key its reachability is
        kept under
    what : str
        The command as the log names it
    write : Callable
        The adapter or quirk write, called as ``write(self, entity_id, value)``
    value : T
        The value to write

    Returns
    -------
    R
        What the write answered

    Raises
    ------
    WriteWithheldError
        When the device is released before an attempt
    Exception
        The write's own exception, once the attempts it gets are spent
    """
    outages = self.real_trvs[entity_id].unreachable_write_channels
    device_name = self.device_name
    outage = outages.get(channel)

    async def write_to_device(host: H, target: str, payload: T) -> R:
        # Every attempt asks: a retry, or the next valve channel, is a new
        # write, and none goes out once the device is the user's.
        if device_released(host, target):
            _LOGGER.debug(
                "better_thermostat %s: device released, %s for %s not sent",
                device_name,
                what,
                target,
            )
            raise WriteWithheldError(what)
        async with device_call_deadline():
            with command_cancellation_as_disconnect():
                return await write(host, target, payload)

    attempt = (
        write_to_device
        if outage is not None
        else async_retry(retries=5, identifier=f"{device_name} {channel}")(
            write_to_device
        )
    )
    try:
        answer = await attempt(self, entity_id, value)
    except WriteWithheldError:
        raise
    except _SetpointOutOfRangeError:
        raise
    except Exception:
        now = time.monotonic()
        if outage is None:
            outages[channel] = WriteOutage(since=dt_util.utcnow(), reported_at=now)
            _LOGGER.warning(
                "better_thermostat %s: %s for %s could not be written; each "
                "following cycle tries it once until a write goes through",
                device_name,
                what,
                entity_id,
            )
        elif now - outage.reported_at >= OUTAGE_REPORT_INTERVAL_S:
            outage.reported_at = now
            _LOGGER.warning(
                "better_thermostat %s: %s for %s is still out of reach, as it "
                "has been since %s",
                device_name,
                what,
                entity_id,
                outage.since.isoformat(timespec="seconds"),
            )
        else:
            _LOGGER.debug(
                "better_thermostat %s: %s for %s is still out of reach",
                device_name,
                what,
                entity_id,
                exc_info=True,
            )
        raise
    if outage is not None:
        del outages[channel]
        _LOGGER.info(
            "better_thermostat %s: %s for %s went through, the channel is back "
            "in reach",
            device_name,
            what,
            entity_id,
        )
    return answer


def _adopted_helper_disabled(
    self: AdapterHost, entity_id: str, helper: str | None, role: str
) -> bool:
    return helper is not None and sibling_disabled_at_write(
        self, entity_id, helper, role
    )


def calibration_entity_disabled(self: AdapterHost, entity_id: str) -> bool:
    """Whether the TRV's adopted calibration entity is disabled right now.

    A disabled entity stays disabled until the user acts, so the offset
    channel is absent rather than failing: a caller does not pursue the
    offset, and does not schedule a retry for it, while this holds.
    """
    return _adopted_helper_disabled(
        self,
        entity_id,
        self.real_trvs[entity_id].local_temperature_calibration_entity,
        "local calibration",
    )


def valve_entity_disabled(self: AdapterHost, entity_id: str) -> bool:
    """Whether the TRV's adopted valve entity is disabled right now.

    A disabled entity stays disabled until the user acts, so the valve
    channel is absent rather than failing: a caller does not pursue the
    valve position, and does not schedule a retry for it, while this holds.
    """
    return _adopted_helper_disabled(
        self,
        entity_id,
        self.real_trvs[entity_id].valve_position_entity,
        "valve position",
    )


async def set_calibration_offset(
    self: AdapterHost, entity_id: str, calibration_offset: float
) -> bool:
    """Set new target offset and record the value that was asked for.

    An adapter answers ``True`` once the offset write went out and
    ``False`` when the device has no offset channel to write to. Only
    ``True`` counts as a command in flight: it is what records
    ``last_calibration_requested`` and what tells the caller to arm the
    confirmation watchdog. The written offset itself is not a usable
    answer, because the legitimate value 0.0 reads the same as a device
    that wrote nothing.

    ``last_calibration_requested`` is written on a write only: a
    swallowed failure would otherwise look like a command in flight.

    A calibration entity disabled in Home Assistant since it was adopted
    is not written to: the call would be dropped, and answering ``True``
    would leave the caller waiting on an offset that never arrives. Nor is
    the entity of a model whose quirk declares that the device ignores its
    offset: every correction would stay without effect, and the next one
    would be computed on top of it.

    The offset of a TRV that regulates on a remote sensor bound to it is
    the user's, for the TRV's own sensor it falls back to, and is not
    written either.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to write to
    calibration_offset : float
        The offset asked for, in Better Thermostat's convention and before
        the adapter's own range clamp; a device that negates its offset is
        written the negation

    Returns
    -------
    bool
        True when the adapter put the offset on the wire, False when the
        device has no offset channel, its calibration entity is disabled,
        its model ignores the offset, its offset is the user's, or every
        attempt raised
    """
    if calibration_entity_disabled(self, entity_id):
        return False
    if self.real_trvs[entity_id].calibration_offset_ignored:
        _LOGGER.debug(
            "better_thermostat %s: %s ignores its calibration offset, "
            "nothing was written",
            self.device_name,
            entity_id,
        )
        return False
    if defers_to_bound_sensor(self.hass, entity_id):
        _LOGGER.debug(
            "better_thermostat %s: %s regulates on a remote sensor, its "
            "calibration offset is left as set",
            self.device_name,
            entity_id,
        )
        return False

    write = _adapter(self, entity_id).set_calibration_offset
    try:
        wrote = await _write_on_channel(
            self,
            entity_id,
            "offset",
            "calibration offset",
            write,
            offset_to_device(self, entity_id, calibration_offset),
        )
    except Exception:  # noqa: BLE001 - _write_on_channel logged the failure
        return False
    if wrote is not True:
        _LOGGER.debug(
            "better_thermostat %s: %s has no calibration offset channel, "
            "nothing was written",
            self.device_name,
            entity_id,
        )
        return False
    self.real_trvs[entity_id].last_calibration_requested = float(calibration_offset)
    if _adapter(self, entity_id).CAPABILITIES.restores_mode_after_offset:
        await restore_mode_after_offset(self, entity_id)
    return True


# Seconds a head gets to report its mode after an offset write.
OFFSET_MODE_SETTLE_S: Final = 3.0


async def restore_mode_after_offset(self: AdapterHost, entity_id: str) -> None:
    """Send the last mode again to a head that left it on an offset write.

    Some heads drop out of their mode when their offset is written, so the
    mode is sent again once the head had time to report. A head still in
    the mode is not told it again: a mode write makes some heads fall back
    to a setpoint of their own.

    The offset is written and recorded before this runs, outside the offset
    channel's write and its deadline, so nothing that happens to the mode
    turns the offset into one that was not written. The mode goes out the
    way every TRV mode write does, through :func:`write_hvac_mode`. A refused
    or unanswered mode write is logged; the next control cycle sends the
    mode again.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV whose offset was written
    """
    last_hvac_mode = self.real_trvs[entity_id].last_hvac_mode
    if last_hvac_mode is None or last_hvac_mode == "off":
        return
    await wait_for_ha_timer(self.hass, OFFSET_MODE_SETTLE_S)
    reported = self.hass.states.get(entity_id)
    if reported is not None and reported.state == last_hvac_mode:
        return
    try:
        await write_hvac_mode(self, entity_id, last_hvac_mode)
    except (HomeAssistantError, DeviceCallTimeoutError) as err:
        _LOGGER.warning(
            "better_thermostat %s: TRV %s did not take the mode %s "
            "sent again after its offset: %s",
            self.device_name,
            entity_id,
            last_hvac_mode,
            err,
        )


type ValveWrite = Callable[[BetterThermostat, str, int], Awaitable[bool | None]]

# Who writes a valve position: the model quirk's override or the adapter.
type ValveMethod = Literal["override", "adapter"]

VALVE_WRITE_PATHS: Final[Mapping[ValveMethod, WritePath]] = {
    "override": "valve override",
    "adapter": "valve adapter",
}


class ValveChannel(NamedTuple):
    """One channel a valve position can go out through.

    Attributes
    ----------
    method : ValveMethod
        Who writes through the channel
    write : ValveWrite
        The write, called as ``write(self, entity_id, percent)``
    answer_decides : bool
        Whether the write's answer says if the position was taken; a quirk
        answers that, while an adapter call that returns is the write
    """

    method: ValveMethod
    write: ValveWrite
    answer_decides: bool


def _valve_channels(self: BetterThermostat, entity_id: str) -> list[ValveChannel]:
    """List the channels a valve position can go out through, in the order tried."""
    trv_state = self.real_trvs.get(entity_id)

    # The answer says a command went out, so the adapter's channel is tied to
    # the adapter's own declaration rather than to the discovered entity: an
    # ecosystem that declares no valve channel writes nothing, and reporting
    # the discovery as a completed write would tell the caller a position was
    # taken that the device never saw.
    declared = trv_state.adapter.CAPABILITIES if trv_state is not None else None
    adapter_writes_valve = declared is None or declared.valve_write
    # An adapter whose valve channel is an ecosystem service call has no
    # helper entity to discover. `Trv.capabilities` already reads the flag
    # that way, so requiring an entity here would report a TRV as valve
    # capable and then never write to it.
    adapter_needs_valve_entity = declared is None or declared.valve_needs_entity
    valve_entity = trv_state.valve_position_entity if trv_state is not None else None
    valve_writable = (
        trv_state.valve_position_writable if trv_state is not None else None
    )
    adapter_write = trv_state.adapter.set_valve if trv_state is not None else None

    # Each channel carries whether its own answer decides the outcome: a quirk
    # reports whether it took the position, while an adapter call that returns
    # is the write. The adapter's channel exists once a helper entity was
    # discovered and is known to be writable, or once the adapter declares it
    # needs no such entity because its valve channel is a service call.
    #
    # A quirk that can tell whether its device offers a valve to write to
    # answers ``has_valve_channel``; one that cannot is taken at its word
    # that ``override_set_valve`` is a channel.
    channels: list[ValveChannel] = []
    model_quirks = trv_state.model_quirks if trv_state is not None else None
    if isinstance(model_quirks, ValveQuirk) and (
        not isinstance(model_quirks, ValveChannelQuirk)
        or model_quirks.has_valve_channel(self, entity_id)
    ):
        channels.append(ValveChannel("override", model_quirks.override_set_valve, True))
    # A valve entity disabled in Home Assistant since it was adopted drops
    # every write, so it is no channel until it is enabled again.
    if (
        adapter_write is not None
        and adapter_writes_valve
        and (
            not adapter_needs_valve_entity
            or (
                valve_entity
                and valve_writable is True
                and not valve_entity_disabled(self, entity_id)
            )
        )
    ):
        channels.append(ValveChannel("adapter", adapter_write, False))
    return channels


def valve_channel_available(self: BetterThermostat, entity_id: str) -> bool:
    """Whether any channel exists to write the TRV's valve position through.

    Without one, the valve is out of reach for a reason that lasts until
    the user acts (no valve entity, or only a disabled one), so a caller
    does not pursue the valve position, and does not schedule a retry for
    it, while this holds. A channel that exists but fails a write is a
    different matter and is retried.
    """
    return bool(_valve_channels(self, entity_id))


async def set_valve(self: BetterThermostat, entity_id: str, valve: float) -> bool:
    """Set a new valve position and record the value that went out.

    A model quirk's ``override_set_valve`` owns the valve channel where
    one exists and is asked first; a quirk that answers it did not take
    the position falls through to the adapter's own channel. Whichever
    wrote records ``last_valve_percent`` and ``last_valve_method``.

    A device with no valve channel is not a failure and is answered
    ``False`` without a single attempt: no number of attempts turns a
    missing channel into one. A write that raises is an infrastructure
    failure and is retried as :func:`_write_on_channel` describes; a
    channel whose attempts are spent leaves the position to the next
    channel. Only once no channel took it is it answered ``False``, which
    leaves the caller free to re-derive the position on its next cycle.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV to write to
    valve : int
        The valve position to take, in percent

    Returns
    -------
    bool
        True when a position was put on the wire, False when the device
        has no valve channel or every attempt raised
    """
    try:
        target_percent = int(valve)
    except TypeError, ValueError, OverflowError:
        # `int()` refuses the infinities with OverflowError rather than
        # ValueError, and a position that cannot be converted is not one to
        # raise on: the caller re-derives it on the next cycle either way.
        _LOGGER.error(
            "better_thermostat %s: valve position %r for %s is not a number, "
            "nothing was written",
            self.device_name,
            valve,
            entity_id,
        )
        return False

    channels = _valve_channels(self, entity_id)

    # A channel that raised leaves the position to the next channel, as one
    # that declined it does.
    for channel in channels:
        try:
            answer = await _write_on_channel(
                self,
                entity_id,
                VALVE_WRITE_PATHS[channel.method],
                f"valve position {target_percent}% through the {channel.method} "
                "channel",
                channel.write,
                target_percent,
            )
        except Exception:  # noqa: BLE001 - _write_on_channel logged the failure
            continue
        if channel.answer_decides and not answer:
            continue
        # A channel exists only for a TRV the thermostat holds.
        trv = self.real_trvs[entity_id]
        trv.last_valve_percent = target_percent
        trv.last_valve_method = channel.method
        trv.valve_report_answered = True
        return True
    return False
