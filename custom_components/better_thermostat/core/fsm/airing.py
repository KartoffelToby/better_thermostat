"""Airing region: closed -> airing -> finished -> closed.

An airing runs from the reading that opens the window to the one that
closes it. It is finished once the open window has done its work and only
costs heat from then on. The region informs: it reaches neither the control
law nor the learners.

Each phase is its own class, so only a finished airing carries a reason and
no airing is without a start.

The time limits follow the German environment ministry, which names 5 to 10
minutes of airing for winter and 20 to 30 for summer.

The humidity is judged as water vapour in g/m³. The relative humidity barely
moves while a room cools and dries at once. The vapour is computed from two
sensors, so it is only right once both have reported: while one report is
still on its way, it would show a peak or a dip the room never had. The vapour
of the last complete pair holds until then.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
import math
from typing import ClassVar, Final

COLD_OUTDOOR_TEMPERATURE: Final = 0.0
MILD_OUTDOOR_TEMPERATURE: Final = 15.0
COLD_TIME_LIMIT_SECONDS: Final = 600.0
MILD_TIME_LIMIT_SECONDS: Final = 1800.0
UNKNOWN_OUTDOOR_TIME_LIMIT_SECONDS: Final = 1200.0

CLEAR_FALL_GRAMS_PER_CUBIC_METER: Final = 1.0
SETTLING_SECONDS: Final = 480.0
SETTLED_SHARE: Final = 0.2

DEFAULT_TEMPERATURE_DROP_KELVIN: Final = 4.0


class AiringPhase(StrEnum):
    """Discrete phases of the airing region."""

    CLOSED = "closed"
    AIRING = "airing"
    FINISHED = "finished"


class AiringReason(StrEnum):
    """What finished an airing."""

    TEMPERATURE_DROP = "temperature_drop"
    HUMIDITY = "humidity"
    TIME = "time"


@dataclass(frozen=True)
class AiringClosed:
    """Airing region with the window closed."""

    phase: ClassVar[AiringPhase] = AiringPhase.CLOSED


@dataclass(frozen=True)
class HumiditySample:
    """An absolute humidity in g/m³ and the monotonic time it was first seen."""

    seen_monotonic: float
    absolute_humidity: float


@dataclass(frozen=True)
class AiringRunning:
    """Airing region with the window open and still of use.

    ``started_at`` is the wall-clock time of the reading that opened the
    window, ``started_monotonic`` the same moment on the clock that ages are
    measured on. ``start_temperature`` is the first room temperature of this
    airing, None until there is one, and ``start_temperature_reported_at`` the
    time of the report it came with, which can precede the opening.
    ``highest_humidity`` is the highest absolute humidity of this airing.
    ``humidity_samples`` holds each value from the moment it was first seen,
    oldest first, back to the one that held ``SETTLING_SECONDS`` ago.
    """

    phase: ClassVar[AiringPhase] = AiringPhase.AIRING

    started_at: datetime
    started_monotonic: float
    start_temperature: float | None = None
    start_temperature_reported_at: datetime | None = None
    highest_humidity: HumiditySample | None = None
    humidity_samples: tuple[HumiditySample, ...] = ()


@dataclass(frozen=True)
class AiringFinished:
    """Airing region with the window open for longer than it is of use."""

    phase: ClassVar[AiringPhase] = AiringPhase.FINISHED

    started_at: datetime
    finished_at: datetime
    reason: AiringReason


type AiringState = AiringClosed | AiringRunning | AiringFinished


@dataclass(frozen=True)
class AiringObservation:
    """What the room shows at one moment.

    ``window_open`` is the contact's reading, None when this observation does
    not come from the contact: the window is then as the region knows it.
    ``would_heat`` says whether the room would be heated with the window
    closed. Temperatures are in °C and the relative humidity in percent, each
    None without a reading. ``room_temperature_reported_at`` is the wall-clock
    time of the report the room temperature came with, ``humidity_reported_at``
    that of the humidity sensor's last report, one that repeats its value
    included.
    ``readings_belong_together`` is False for an observation that a report of
    the room temperature caused: its humidity may still be on its way, so only
    the temperature is judged.
    ``humidity_pair_is_complete`` is False while one of the two sensors has just
    reported and the report of the other may still be on its way.
    """

    now: datetime
    now_monotonic: float
    would_heat: bool
    window_open: bool | None = None
    room_temperature: float | None = None
    room_temperature_reported_at: datetime | None = None
    relative_humidity: float | None = None
    humidity_reported_at: datetime | None = None
    outdoor_temperature: float | None = None
    readings_belong_together: bool = True
    humidity_pair_is_complete: bool = True


@dataclass(frozen=True)
class AiringParams:
    """How far the room may cool during an airing, in kelvin."""

    temperature_drop_kelvin: float = DEFAULT_TEMPERATURE_DROP_KELVIN


def step(
    state: AiringState, observation: AiringObservation, params: AiringParams
) -> AiringState:
    """Advance the airing region by one observation.

    Parameters
    ----------
    state : AiringState
        Current state of the region.
    observation : AiringObservation
        What the room shows now.
    params : AiringParams
        The user's limit, as it is now.

    Returns
    -------
    AiringState
        The advanced state. A finished airing stays as it is until the
        window closes.
    """
    if observation.window_open is False:
        return AiringClosed()
    if isinstance(state, AiringFinished):
        return state
    if isinstance(state, AiringClosed):
        if observation.window_open is None:
            return state
        state = AiringRunning(
            started_at=observation.now, started_monotonic=observation.now_monotonic
        )
    if state.start_temperature is None and observation.room_temperature is not None:
        state = replace(
            state,
            start_temperature=observation.room_temperature,
            start_temperature_reported_at=observation.room_temperature_reported_at,
        )
    absolute_humidity = (
        _absolute_humidity(observation)
        if observation.humidity_pair_is_complete
        else _last_absolute_humidity(state)
    )
    if observation.readings_belong_together:
        state = _with_humidity(state, absolute_humidity, observation.now_monotonic)
    if not observation.would_heat:
        return state
    reason = _finish_reason(state, absolute_humidity, observation, params)
    if reason is None:
        return state
    return AiringFinished(
        started_at=state.started_at, finished_at=observation.now, reason=reason
    )


def _absolute_humidity(observation: AiringObservation) -> float | None:
    """Return the water vapour in the room's air in g/m³.

    The Magnus formula gives the vapour pressure that saturates air of the
    room's temperature, the ideal gas law the mass of the share present.
    """
    temperature = observation.room_temperature
    if temperature is None or observation.relative_humidity is None:
        return None
    saturation_hectopascal = 6.112 * math.exp(
        17.62 * temperature / (243.12 + temperature)
    )
    vapour_hectopascal = observation.relative_humidity / 100.0 * saturation_hectopascal
    return 216.7 * vapour_hectopascal / (273.15 + temperature)


def _last_absolute_humidity(airing: AiringRunning) -> float | None:
    """Return the water vapour last computed in this airing, None before any."""
    samples = airing.humidity_samples
    return samples[-1].absolute_humidity if samples else None


def _with_humidity(
    airing: AiringRunning, absolute_humidity: float | None, now_monotonic: float
) -> AiringRunning:
    """Return the airing with the humidity of now added to what it knows."""
    if absolute_humidity is None:
        return airing
    samples = airing.humidity_samples
    current = HumiditySample(now_monotonic, absolute_humidity)
    if not samples or samples[-1].absolute_humidity != absolute_humidity:
        samples = (*samples, current)
    settling_since = now_monotonic - SETTLING_SECONDS
    outlived = sum(sample.seen_monotonic <= settling_since for sample in samples) - 1
    highest = airing.highest_humidity
    return replace(
        airing,
        highest_humidity=(
            current
            if highest is None or absolute_humidity > highest.absolute_humidity
            else highest
        ),
        humidity_samples=samples[max(0, outlived) :],
    )


def _finish_reason(
    airing: AiringRunning,
    absolute_humidity: float | None,
    observation: AiringObservation,
    params: AiringParams,
) -> AiringReason | None:
    """Return what finishes the airing now, or None while it goes on.

    The temperatures are compared in hundredths of a kelvin, so a room that
    has cooled by exactly the limit has reached it. A humidity sensor that has
    not reported since the window opened tells nothing: a room that cools
    lowers the vapour computed from a humidity that stands still.
    """
    if (
        airing.start_temperature is not None
        and observation.room_temperature is not None
        and round(airing.start_temperature - observation.room_temperature, 2)
        >= round(params.temperature_drop_kelvin, 2)
    ):
        return AiringReason.TEMPERATURE_DROP
    if not observation.readings_belong_together:
        return None
    highest = airing.highest_humidity
    has_reported = (
        observation.humidity_reported_at is not None
        and observation.humidity_reported_at >= airing.started_at
    )
    if has_reported and absolute_humidity is not None and highest is not None:
        fall = highest.absolute_humidity - absolute_humidity
        if fall >= CLEAR_FALL_GRAMS_PER_CUBIC_METER:
            settling_since = observation.now_monotonic - SETTLING_SECONDS
            if highest.seen_monotonic > settling_since:
                return None
            recent_fall = (
                airing.humidity_samples[0].absolute_humidity - absolute_humidity
            )
            return (
                AiringReason.HUMIDITY if recent_fall <= SETTLED_SHARE * fall else None
            )
    open_seconds = observation.now_monotonic - airing.started_monotonic
    if open_seconds >= _time_limit_seconds(observation.outdoor_temperature):
        return AiringReason.TIME
    return None


def _time_limit_seconds(outdoor_temperature: float | None) -> float:
    """Return how long an airing is of use that nothing else ends."""
    if outdoor_temperature is None:
        return UNKNOWN_OUTDOOR_TIME_LIMIT_SECONDS
    mildness = (outdoor_temperature - COLD_OUTDOOR_TEMPERATURE) / (
        MILD_OUTDOOR_TEMPERATURE - COLD_OUTDOOR_TEMPERATURE
    )
    return COLD_TIME_LIMIT_SECONDS + min(1.0, max(0.0, mildness)) * (
        MILD_TIME_LIMIT_SECONDS - COLD_TIME_LIMIT_SECONDS
    )
