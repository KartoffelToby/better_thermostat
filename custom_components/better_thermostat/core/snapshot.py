"""Immutable snapshot of the world as the control path sees it.

A :class:`WorldSnapshot` is the raw observation handed to the decision
kernel: target and measured temperatures, mode flags, environment, and
the reported state of every TRV. It is built once per control cycle by
the shell (``utils/snapshot.py``) and never mutated.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class HvacMode(StrEnum):
    """HVAC mode vocabulary of the core.

    Values match Home Assistant's ``HVACMode`` strings so that members
    compare equal to the shell's enum without importing it.
    """

    OFF = "off"
    HEAT = "heat"
    COOL = "cool"
    HEAT_COOL = "heat_cool"
    AUTO = "auto"


def parse_hvac_mode(value: str | None) -> HvacMode | None:
    """Map a raw mode string (or HA's string enum) onto the core vocabulary.

    Returns ``None`` for unknown or missing values.
    """
    if value is None:
        return None
    try:
        return HvacMode(value)
    except ValueError:
        return None


class Preset(StrEnum):
    """Preset vocabulary of the core.

    Values match Home Assistant's ``PRESET_*`` strings so that members
    compare equal to the shell's preset names without importing them.
    """

    NONE = "none"
    ECO = "eco"
    AWAY = "away"
    BOOST = "boost"
    COMFORT = "comfort"
    HOME = "home"
    SLEEP = "sleep"
    ACTIVITY = "activity"


def parse_preset(value: str | None) -> Preset | None:
    """Map a raw preset name onto the core vocabulary.

    Returns ``None`` for unknown or missing values.
    """
    if value is None:
        return None
    try:
        return Preset(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class HeatingReference:
    """The disturbance the observer usually reads at the valve opening in effect.

    While a room heats, the observer disturbance carries the error of the
    radiator model. ``heating_shortfall_kelvin_per_min`` is that error per
    full valve opening, learned by the shell. ``commanded_valve_percent`` is
    the opening in effect over the interval the disturbance describes: the
    one commanded at the observer step before. ``disturbance_kelvin_per_min``
    is the baseline plus the shortfall times that opening, inside the
    observer's narrowest bound; it is the baseline alone at rest and while
    the shortfall is not ``learned``.
    """

    disturbance_kelvin_per_min: float
    heating_shortfall_kelvin_per_min: float
    commanded_valve_percent: float | None
    learned: bool


@dataclass(frozen=True)
class ObserverReading:
    """Previous cycle's MPC v2 observer state carried into the snapshot.

    ``heating_reference`` is ``None`` in a reading recorded before the shell
    learned one; the disturbance is then read against the baseline alone.
    """

    age_seconds: float
    normalised_innovation: float
    disturbance_kelvin_per_min: float
    disturbance_at_bound: bool
    room_time_constant_minutes: float
    disturbance_baseline_kelvin_per_min: float
    heating_reference: HeatingReference | None = None


@dataclass(frozen=True)
class ThermalEvidence:
    """Continuous shell-computed residual and observer evidence for anomaly gating.

    ``room_rise_kelvin`` is how far the room stands above its average of the
    last hours, ``None`` before the shell has an average.

    ``cooling_residual_kelvin_per_min`` is how much faster the room cooled
    over the last 60 to 90 minutes than expected: at its passive rate while
    its radiators were cold, holding while one gave off heat. ``None`` until
    the shell has read the room for 60 minutes without a break.
    ``cooling_window_slope_kelvin_per_min`` is the room's own change per
    minute over the part of that span since its target last changed, and
    ``None`` while that part is shorter than 60 minutes.
    """

    slope_residual_kelvin_per_min: float | None = None
    slope_residual_sigma_kelvin_per_min: float | None = None
    expected_passive_slope_kelvin_per_min: float | None = None
    observer: ObserverReading | None = None
    # False while the residual stands on a zero slope the tracker puts in
    # for a room it does not read: under an open contact, while the room's
    # devices are not under control, and for the flush after either. Such a
    # residual keeps a loss from being suspected and proves nothing else.
    slope_measured: bool = True
    room_rise_kelvin: float | None = None
    cooling_residual_kelvin_per_min: float | None = None
    cooling_window_slope_kelvin_per_min: float | None = None


@dataclass(frozen=True)
class TrvReported:
    """Reported state of a single TRV at snapshot time."""

    entity_id: str
    available: bool = True
    # The user has released this TRV on its own: it is not commanded until
    # it is taken back, whether it is reachable or not.
    released: bool = False
    hvac_mode: HvacMode | None = None
    current_temperature: float | None = None
    setpoint: float | None = None
    min_temp: float | None = None
    max_temp: float | None = None
    valve_max_opening: float | None = None
    min_local_calibration: float | None = None
    max_local_calibration: float | None = None
    raw_temperature: float | None = None
    valve_percent: float | None = None
    raw_temperature_slope_kelvin_per_min: float | None = None
    raw_temperature_drop_kelvin: float | None = None


@dataclass(frozen=True)
class WorldSnapshot:
    """Complete, immutable observation of one control cycle."""

    now: datetime
    now_monotonic: float
    heat_target_temperature: float
    cool_target_temperature: float | None = None
    hvac_mode: HvacMode | None = None
    room_temperature: float | None = None
    room_temperature_filtered: float | None = None
    temperature_slope: float | None = None
    call_for_heat: bool = True
    # Raw window-sensor reading at snapshot time (None: no sensor
    # configured). Pure observation for the flight recorder — the
    # debounced window region in the kernel state rules the control law.
    window_open: bool | None = None
    preset_mode: Preset | None = None
    # The user has handed the room's devices over: no device is commanded
    # until they are taken back.
    devices_released: bool = False
    tolerance: float = 0.0
    # How far the room may be from its target before the valve is set again
    # while Sleep heats it; 0 leaves Sleep controlled like any other preset.
    sleep_valve_tolerance_kelvin: float = 0.0
    outdoor_temperature: float | None = None
    is_day: bool = True
    solar_intensity: float = 0.0
    min_temp: float | None = None
    max_temp: float | None = None
    trvs: Mapping[str, TrvReported] = field(default_factory=dict)
    thermal_evidence: ThermalEvidence | None = None
