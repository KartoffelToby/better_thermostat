"""Shell-side thermal evidence tracker for the anomaly FSM region.

``AnomalyEvidenceTracker`` bridges the imperative shell (MPC v2 observer
diagnostics, ``HeatLossTracker``, and per-TRV raw local temperature history)
into pure ``ThermalEvidence`` and per-TRV slope values on ``WorldSnapshot``.

``observe_snapshot`` is strictly read-only so reconciler probes and repeated
``build_snapshot`` calls within a single cycle do not mutate rolling statistics
or advance TRV slope state. State advances exclusively inside ``commit_cycle``
when a control cycle commits.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import math
from typing import TYPE_CHECKING, Final, NamedTuple, TypedDict

from ..core.desired import HeatingBlock
from ..core.fsm.anomaly import (
    DEFAULT_ANOMALY_PARAMS,
    AnomalyState,
    FaultPhase,
    FaultSlot,
    ParasiticLossWatch,
    gating_codes,
    next_evaluation_monotonic,
    open_valve_without_steady_heat,
    parasitic_loss_watch,
    radiators_give_off_heat,
    visible_codes,
)
from ..core.fsm.control_mode import ControlMode
from ..core.snapshot import HeatingReference, ObserverReading, ThermalEvidence
from .calibration.mpc_v2_internals.dob import DobParams
from .thermal_learning import COOLING_TIME_CONSTANT_BOUNDS_MINUTES

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..core.snapshot import WorldSnapshot

DEFAULT_ARM_SAMPLES: Final[int] = 12
DEFAULT_RESIDUAL_TAU_SECONDS: Final[float] = 1800.0
DEFAULT_MIN_SIGMA_KELVIN_PER_MIN: Final[float] = 0.005
# A source the radiator does not explain is a disturbance that leaves the
# room's own baseline. The threshold is the residual floor the anomaly
# detectors use, so both read the same magnitude as a finding; the smaller
# one ends the finding again, so a source around the threshold does not
# flicker.
DEFAULT_SOURCE_ON_KELVIN_PER_MIN: Final[float] = 0.005
DEFAULT_SOURCE_OFF_KELVIN_PER_MIN: Final[float] = 0.002
DEFAULT_STRONG_SOURCE_ON_KELVIN_PER_MIN: Final[float] = 0.015
DEFAULT_STRONG_SOURCE_OFF_KELVIN_PER_MIN: Final[float] = 0.010
DEFAULT_BASELINE_TAU_SECONDS: Final[float] = 43_200.0
SOURCE_SMOOTHING_TAU_SECONDS: Final[float] = 3600.0
MAX_SMOOTHING_STEP_SECONDS: Final[float] = 3600.0
RADIATOR_REST_AFTER_SECONDS: Final[float] = 5400.0
DEFAULT_ROOM_AVERAGE_TAU_SECONDS: Final[float] = 21_600.0
DEFAULT_TRV_MIN_DT_SECONDS: Final[float] = 30.0
DEFAULT_TRV_TAU_SECONDS: Final[float] = 180.0
DEFAULT_TRV_MAX_GAP_SECONDS: Final[float] = 1800.0
TRV_DROP_WINDOW_SECONDS: Final[float] = 3600.0
DEFAULT_INNOVATION_HOLD_TAU_SECONDS: Final[float] = 300.0
ROOM_SLOPE_WINDOW_MIN_SECONDS: Final[float] = 150.0
ROOM_SLOPE_WINDOW_TARGET_SECONDS: Final[float] = 180.0
ROOM_SLOPE_WINDOW_MAX_SECONDS: Final[float] = 240.0
POST_CONTACT_FLUSH_SECONDS: Final[float] = 300.0
COOLING_WINDOW_MIN_SECONDS: Final[float] = 3600.0
COOLING_WINDOW_MAX_SECONDS: Final[float] = 5400.0
TRUSTED_TIME_CONSTANT_MAX_MINUTES: Final[float] = (
    0.625 * COOLING_TIME_CONSTANT_BOUNDS_MINUTES[1]
)
BOUNDED_TIME_CONSTANT_MIN_MINUTES: Final[float] = (
    0.85 * COOLING_TIME_CONSTANT_BOUNDS_MINUTES[1]
)
HEATING_REFERENCE_LEARNING_SECONDS: Final[float] = 21_600.0
HEATING_SHORTFALL_TAU_SECONDS: Final[float] = 21_600.0
HEATING_SHORTFALL_BOUND_KELVIN_PER_MIN: Final[float] = DobParams().max_abs_K_per_min
RESTORED_SHORTFALL_OPENING_WEIGHT: Final[float] = 0.25
LEARNED_SHORTFALL_MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR: Final[float] = 0.01
# Blocks under which the room's slope is not read. The room's devices are
# then out of Better Thermostat's hands, or an open contact drives the room.
# A block that only shuts the valves leaves the room as readable as before:
# heating switched off, no call for heat, and a suspected window, whose
# finding rests on the very slope that keeps being read.
UNREAD_ROOM_BLOCKS: Final[frozenset[HeatingBlock]] = frozenset(
    {
        HeatingBlock.DEVICES_RELEASED,
        HeatingBlock.STARTUP,
        HeatingBlock.VALVE_MAINTENANCE,
        HeatingBlock.WINDOW,
        HeatingBlock.DOOR,
    }
)


class HeatSourceStrength(StrEnum):
    """How strong a heat gain the radiator does not explain is.

    The observer measures the gain, not where it comes from: sun, a stove
    and a second heater all read as a source of some strength.
    """

    NONE = "none"
    WEAK = "weak"
    STRONG = "strong"


class SourceReading(StrEnum):
    """Whether the source flags follow the room or keep their last value.

    They follow the room only while the radiator is at rest: its valve has
    stayed shut long enough that its own heat no longer moves the room. The
    heat source flags also need to know how the room cooled.
    """

    LIVE = "live"
    HELD = "held"


class HeatingReferenceState(StrEnum):
    """Whether the heating reference rests on a learned heating shortfall.

    Published as an attribute of an entity, so the values are a user-facing
    contract.
    """

    LEARNING = "learning"
    LEARNED = "learned"


@dataclass(frozen=True)
class HeatingShortfall:
    """The heating shortfall the tracker learned, as the store keeps it.

    ``kelvin_per_min`` is the disturbance below the baseline per full valve
    opening, ``heating_seconds`` the time of the heating steps it learned
    from. The default is a shortfall that has learned nothing.
    """

    kelvin_per_min: float = 0.0
    heating_seconds: float = 0.0


class FaultSlotExport(TypedDict):
    """JSON-serializable representation of a single ``FaultSlot``."""

    phase: str
    since: float | None
    active_since: float | None


class TrvFaultExport(TypedDict):
    """JSON-serializable representation of per-TRV fault slots."""

    no_heat_delivery: FaultSlotExport
    valve_stuck_open: FaultSlotExport


class AnomalyDiagnosticsExport(TypedDict):
    """JSON-serializable diagnostics payload for the anomaly subsystem."""

    enabled: bool
    visible_anomalies: list[str]
    trv_anomalies: dict[str, list[str]]
    gating_anomalies: list[str]
    next_evaluation_monotonic: float | None
    slots: dict[str, FaultSlotExport]
    trv_slots: dict[str, TrvFaultExport]
    residual_mean_kelvin_per_min: float
    residual_sigma_kelvin_per_min: float | None
    residual_samples: int
    disturbance_baseline_kelvin_per_min: float
    trv_raw_slopes_kelvin_per_min: dict[str, float | None]


def compute_expected_passive_slope(
    *,
    room_temperature: float | None,
    outdoor_temperature: float | None,
    heat_loss_rate_kelvin_per_min: float | None,
    cooling_time_constant_minutes: float | None,
) -> float | None:
    """Return the slope a room cools at by itself, from what its idle hours taught.

    The time constant describes the room at every outdoor temperature, so it
    decides while it is learned. ``HeatLossTracker`` takes no sample above
    its upper bound: a time constant near that bound only says that the room
    cools no faster than that, and the learned rate can say it cools slower.
    Between ``TRUSTED_TIME_CONSTANT_MAX_MINUTES`` and
    ``BOUNDED_TIME_CONSTANT_MIN_MINUTES`` the slope moves from the one to the
    other in equal ratios.

    Parameters
    ----------
    room_temperature : float | None
        Current room temperature in degrees Celsius.
    outdoor_temperature : float | None
        Current outdoor temperature in degrees Celsius.
    heat_loss_rate_kelvin_per_min : float | None
        Learned fall of the idle room in ``K/min``, as a positive number.
    cooling_time_constant_minutes : float | None
        Learned time constant of the idle room in minutes.

    Returns
    -------
    float | None
        Expected passive cooling slope in ``K/min`` (non-positive), 0 when it
        is no colder outdoors, or ``None`` without a room temperature or with
        nothing learned.
    """
    if room_temperature is None:
        return None
    outdoor_difference = (
        None
        if outdoor_temperature is None
        else max(0.0, room_temperature - outdoor_temperature)
    )
    if outdoor_difference == 0.0:
        return 0.0
    rate = heat_loss_rate_kelvin_per_min or 0.0
    if (
        outdoor_difference is None
        or cooling_time_constant_minutes is None
        or cooling_time_constant_minutes <= 0.0
    ):
        return -rate if rate > 0.0 else None
    fall = outdoor_difference / cooling_time_constant_minutes
    if not 0.0 < rate < fall:
        return -fall
    share_of_the_rate = _share_between(
        TRUSTED_TIME_CONSTANT_MAX_MINUTES,
        BOUNDED_TIME_CONSTANT_MIN_MINUTES,
        cooling_time_constant_minutes,
    )
    return -(fall ** (1.0 - share_of_the_rate) * rate**share_of_the_rate)


def _share_between(low: float, high: float, value: float) -> float:
    """Return how far ``value`` stands from ``low`` to ``high``, from 0 to 1."""
    return min(max((value - low) / (high - low), 0.0), 1.0)


def compute_rc2_model_slope(
    *,
    room_temperature_hat: float | None,
    radiator_temperature_hat: float | None,
    outdoor_temperature: float | None,
    disturbance_baseline_kelvin_per_min: float,
    k_rad_room_per_min: float | None,
    k_loss_per_min: float | None,
) -> float | None:
    """Compute the 2R2C model-predicted room temperature slope in K/min.

    Parameters
    ----------
    room_temperature_hat : float | None
        Kalman-estimated room air temperature in degrees Celsius.
    radiator_temperature_hat : float | None
        Kalman-estimated radiator surface temperature in degrees Celsius.
    outdoor_temperature : float | None
        Outdoor temperature in degrees Celsius, or ``None`` when unavailable.
    disturbance_baseline_kelvin_per_min : float
        Slow baseline disturbance in ``K/min``.
    k_rad_room_per_min : float | None
        Radiator-to-room coupling rate ``1 / (R_rad * C_room)`` in ``1/min``.
    k_loss_per_min : float | None
        Envelope loss rate ``1 / (R_env * C_room)`` in ``1/min``.

    Returns
    -------
    float | None
        Predicted room slope in ``K/min``, or ``None`` when observer parameters
        are unavailable.
    """
    if (
        room_temperature_hat is None
        or radiator_temperature_hat is None
        or k_rad_room_per_min is None
        or k_loss_per_min is None
    ):
        return None
    loss_term = (
        k_loss_per_min * (room_temperature_hat - outdoor_temperature)
        if outdoor_temperature is not None
        else 0.0
    )
    return (
        k_rad_room_per_min * (radiator_temperature_hat - room_temperature_hat)
        - loss_term
        + disturbance_baseline_kelvin_per_min
    )


def compute_slope_residual(
    *,
    observed_slope_kelvin_per_min: float | None,
    expected_slope_kelvin_per_min: float | None,
) -> float | None:
    """Return ``observed_slope - expected_slope`` in K/min when both are known.

    Parameters
    ----------
    observed_slope_kelvin_per_min : float | None
        Measured room temperature slope in ``K/min``.
    expected_slope_kelvin_per_min : float | None
        Model-predicted room temperature slope in ``K/min``.

    Returns
    -------
    float | None
        Slope residual in ``K/min``, or ``None`` when either input is missing.
    """
    if observed_slope_kelvin_per_min is None or expected_slope_kelvin_per_min is None:
        return None
    return observed_slope_kelvin_per_min - expected_slope_kelvin_per_min


@dataclass
class _TrvSample:
    """Last committed raw temperature sample and EMA slope for one TRV."""

    monotonic: float
    raw_temperature: float
    ema_slope_kelvin_per_min: float | None = None


@dataclass(frozen=True)
class _CoolingSample:
    """One committed room reading, its target and the slope expected until the next one."""

    monotonic: float
    room_temperature: float
    heat_target_temperature: float
    expected_slope_kelvin_per_min: float


class _CoolingSlopes(NamedTuple):
    """The room's slope over the cooling window and the one expected, in K/min."""

    observed: float
    expected: float

    @property
    def residual(self) -> float:
        """How much less than expected the room cooled."""
        return self.observed - self.expected


@dataclass
class _ObserverCache:
    """Latest MPC v2 observer state cached from ``_compute_mpc_v2_balance``."""

    monotonic: float
    room_temperature_hat: float
    radiator_temperature_hat: float
    disturbance_kelvin_per_min: float
    disturbance_at_bound: bool
    normalised_innovation: float
    room_time_constant_minutes: float
    k_rad_room_per_min: float
    k_loss_per_min: float


def _export_slot(slot: FaultSlot) -> FaultSlotExport:
    """Serialize a ``FaultSlot`` into a JSON-compatible dictionary."""
    return {
        "phase": slot.phase.value,
        "since": slot.since,
        "active_since": slot.active_since,
    }


def _source_active(
    current: bool, deviation: float, *, threshold: float, release: float, sign: int
) -> bool:
    """Return whether a source is active, with a band between the thresholds.

    Parameters
    ----------
    current : bool
        Whether the source was active before this reading.
    deviation : float
        The observer disturbance relative to the room's baseline, or the
        room's cooling residual, in K/min.
    threshold : float
        Deviation from which the source counts as active.
    release : float
        Deviation below which an active source is over.
    sign : int
        ``1`` for a heat gain and ``-1`` for a heat loss, so the deviation
        is read in the direction of the source it belongs to.

    Returns
    -------
    bool
        Whether the source is active now.
    """
    value = sign * deviation
    if current:
        return value >= release
    return value >= threshold


@dataclass(frozen=True)
class _ResidualBand:
    """How much less than expected a room has to cool to confirm a heat source.

    A source starts at ``start`` and ends below ``release``, both in K/min.
    Walls that give their heat back slow the fall of a leaky room by more
    than that, so each limit is at least its share of the fall expected. The
    start adds ``start_rise`` to its share: with a share of one the room has
    to rise by that much.
    """

    start: float
    release: float
    start_share: float
    release_share: float
    start_rise: float = 0.0

    def confirms(self, current: bool, *, residual: float, expected_fall: float) -> bool:
        """Return whether the room shows the source, active before or not."""
        return _source_active(
            current,
            residual,
            threshold=max(
                self.start, self.start_share * expected_fall + self.start_rise
            ),
            release=max(self.release, self.release_share * expected_fall),
            sign=1,
        )


HEAT_SOURCE_RESIDUAL: Final = _ResidualBand(
    start=0.0055, release=0.003, start_share=1.0, release_share=0.7, start_rise=0.0015
)
STRONG_HEAT_SOURCE_RESIDUAL: Final = _ResidualBand(
    start=0.0135, release=0.0095, start_share=2.0, release_share=1.5
)


def _has_any_non_clear_slot(state: AnomalyState) -> bool:
    """Return whether any room or TRV slot is outside ``FaultPhase.CLEAR``."""
    return state.parasitic_loss.phase != FaultPhase.CLEAR or _has_other_non_clear_slot(
        state
    )


def _has_other_non_clear_slot(state: AnomalyState) -> bool:
    """Return whether a slot other than the sustained loss is outside ``CLEAR``."""
    if (
        state.rapid_loss.phase != FaultPhase.CLEAR
        or state.no_heat_delivery.phase != FaultPhase.CLEAR
    ):
        return True
    return any(
        trv.no_heat_delivery.phase != FaultPhase.CLEAR
        or trv.valve_stuck_open.phase != FaultPhase.CLEAR
        for trv in state.trvs.values()
    )


@dataclass
class AnomalyEvidenceTracker:
    """Stateful shell accumulator producing ``ThermalEvidence`` per snapshot."""

    arm_samples: int = DEFAULT_ARM_SAMPLES
    residual_tau_seconds: float = DEFAULT_RESIDUAL_TAU_SECONDS
    min_sigma_kelvin_per_min: float = DEFAULT_MIN_SIGMA_KELVIN_PER_MIN
    baseline_tau_seconds: float = DEFAULT_BASELINE_TAU_SECONDS
    trv_min_dt_seconds: float = DEFAULT_TRV_MIN_DT_SECONDS
    trv_tau_seconds: float = DEFAULT_TRV_TAU_SECONDS
    trv_max_gap_seconds: float = DEFAULT_TRV_MAX_GAP_SECONDS
    innovation_hold_tau_seconds: float = DEFAULT_INNOVATION_HOLD_TAU_SECONDS
    room_average_tau_seconds: float = DEFAULT_ROOM_AVERAGE_TAU_SECONDS

    _observer: _ObserverCache | None = field(default=None, init=False, repr=False)
    _room_average_temperature: float | None = field(
        default=None, init=False, repr=False
    )
    _room_average_monotonic: float | None = field(default=None, init=False, repr=False)
    _last_observer_room_temperature: float | None = field(
        default=None, init=False, repr=False
    )
    _disturbance_baseline_kelvin_per_min: float = field(
        default=0.0, init=False, repr=False
    )
    _heat_source_active: bool = field(default=False, init=False, repr=False)
    _strong_heat_source_active: bool = field(default=False, init=False, repr=False)
    _cool_source_active: bool = field(default=False, init=False, repr=False)
    _heat_source_confirmable: bool = field(default=False, init=False, repr=False)
    _smoothed_deviation_kelvin_per_min: float = field(
        default=0.0, init=False, repr=False
    )
    _valve_shut_since_monotonic: float | None = field(
        default=None, init=False, repr=False
    )
    _radiator_at_rest: bool = field(default=False, init=False, repr=False)
    _commanded_valve_percent: float | None = field(default=None, init=False, repr=False)
    _valve_percent_in_effect: float | None = field(default=None, init=False, repr=False)
    _weighted_shortfall_kelvin_per_min: float = field(
        default=0.0, init=False, repr=False
    )
    _shortfall_weight: float = field(default=0.0, init=False, repr=False)
    _heating_learned_seconds: float = field(default=0.0, init=False, repr=False)
    _residual_mean_kelvin_per_min: float = field(default=0.0, init=False, repr=False)
    _residual_variance: float = field(default=0.0, init=False, repr=False)
    _residual_samples: int = field(default=0, init=False, repr=False)
    _last_commit_monotonic: float | None = field(default=None, init=False, repr=False)
    _last_contact_or_block_monotonic: float | None = field(
        default=None, init=False, repr=False
    )
    _room_temperature_window: deque[tuple[float, float]] = field(
        default_factory=deque, init=False, repr=False
    )
    _cooling_window: deque[_CoolingSample] = field(
        default_factory=deque, init=False, repr=False
    )
    _trv_history: dict[str, _TrvSample] = field(
        default_factory=dict, init=False, repr=False
    )
    _trv_readings: dict[str, deque[tuple[float, float]]] = field(
        default_factory=dict, init=False, repr=False
    )
    _last_anomaly_state: AnomalyState = field(
        default_factory=AnomalyState, init=False, repr=False
    )
    _last_anomaly_detection: bool = field(default=False, init=False, repr=False)
    _last_now_monotonic: float = field(default=0.0, init=False, repr=False)
    _parasitic_loss_watch: ParasiticLossWatch | None = field(
        default=None, init=False, repr=False
    )
    _open_valve_without_steady_heat: bool = field(default=False, init=False, repr=False)

    def reset(self) -> None:
        """Drop all accumulated evidence and return to the unarmed state."""
        self._observer = None
        self._room_average_temperature = None
        self._room_average_monotonic = None
        self._last_observer_room_temperature = None
        self._disturbance_baseline_kelvin_per_min = 0.0
        self._heat_source_active = False
        self._strong_heat_source_active = False
        self._cool_source_active = False
        self._heat_source_confirmable = False
        self._smoothed_deviation_kelvin_per_min = 0.0
        self._valve_shut_since_monotonic = None
        self._radiator_at_rest = False
        self._commanded_valve_percent = None
        self._valve_percent_in_effect = None
        self._weighted_shortfall_kelvin_per_min = 0.0
        self._shortfall_weight = 0.0
        self._heating_learned_seconds = 0.0
        self._residual_mean_kelvin_per_min = 0.0
        self._residual_variance = 0.0
        self._residual_samples = 0
        self._last_commit_monotonic = None
        self._last_contact_or_block_monotonic = None
        self._room_temperature_window.clear()
        self._cooling_window.clear()
        self._trv_history.clear()
        self._trv_readings.clear()
        self._last_anomaly_state = AnomalyState()
        self._last_anomaly_detection = False
        self._last_now_monotonic = 0.0
        self._parasitic_loss_watch = None
        self._open_valve_without_steady_heat = False

    @property
    def parasitic_loss_watch(self) -> ParasiticLossWatch | None:
        """What the parasitic-loss detector made of the room on the last cycle.

        ``None`` while anomaly detection is off or no cycle has committed:
        nothing watches the room then.
        """
        return self._parasitic_loss_watch

    @property
    def disturbance_baseline_kelvin_per_min(self) -> float:
        """Return the slow EMA baseline of the observer disturbance."""
        return self._disturbance_baseline_kelvin_per_min

    @property
    def heating_shortfall_kelvin_per_min(self) -> float:
        """Return the learned disturbance below the baseline per full valve opening.

        It stays inside the narrowest bound the observer puts on its
        disturbance, and is 0 before the first heating step taught it.
        """
        if self._shortfall_weight <= 0.0:
            return 0.0
        bound = HEATING_SHORTFALL_BOUND_KELVIN_PER_MIN
        return max(
            -bound,
            min(
                bound, self._weighted_shortfall_kelvin_per_min / self._shortfall_weight
            ),
        )

    @property
    def heating_shortfall(self) -> HeatingShortfall:
        """Return the learned shortfall and its heating time, for the store."""
        return HeatingShortfall(
            kelvin_per_min=self.heating_shortfall_kelvin_per_min,
            heating_seconds=self._heating_learned_seconds,
        )

    def restore_heating_shortfall(self, stored: HeatingShortfall) -> None:
        """Take back a shortfall the store kept across a restart.

        The store keeps no weight of the openings it learned from, so the
        restored shortfall weighs as if learned at 50 % for its heating
        time. A learned one moves no faster than its drift limit allows
        from the first heating step after the restore.

        Parameters
        ----------
        stored : HeatingShortfall
            The shortfall and heating time the store read back.
        """
        weight = RESTORED_SHORTFALL_OPENING_WEIGHT * (
            1.0 - math.exp(-stored.heating_seconds / HEATING_SHORTFALL_TAU_SECONDS)
        )
        self._shortfall_weight = weight
        self._weighted_shortfall_kelvin_per_min = stored.kelvin_per_min * weight
        self._heating_learned_seconds = stored.heating_seconds

    @property
    def heating_reference_learned(self) -> bool:
        """Whether the shortfall has learned from 6 hours of heating steps."""
        return self._heating_learned_seconds >= HEATING_REFERENCE_LEARNING_SECONDS

    @property
    def heating_reference_state(self) -> HeatingReferenceState:
        """Whether the detector judges a loss the heating makes up for yet."""
        return (
            HeatingReferenceState.LEARNED
            if self.heating_reference_learned
            else HeatingReferenceState.LEARNING
        )

    @property
    def heat_source_active(self) -> bool:
        """Whether a heat gain the radiator does not explain is active."""
        return self._heat_source_active

    @property
    def heat_source_strength(self) -> HeatSourceStrength:
        """How strong the heat gain the radiator does not explain is."""
        if not self._heat_source_active:
            return HeatSourceStrength.NONE
        if self._strong_heat_source_active:
            return HeatSourceStrength.STRONG
        return HeatSourceStrength.WEAK

    @property
    def source_reading(self) -> SourceReading:
        """Whether the loss flag follows the room or keeps its last value."""
        return SourceReading.LIVE if self._radiator_at_rest else SourceReading.HELD

    @property
    def heat_source_reading(self) -> SourceReading:
        """Whether the heat source flags follow the room or keep their last value.

        The room has to confirm a gain by how it cooled since its radiator
        came to rest, so they follow it an hour after the loss flag does.
        """
        return (
            SourceReading.LIVE if self._heat_source_confirmable else SourceReading.HELD
        )

    @property
    def cool_source_active(self) -> bool:
        """Whether a heat loss the radiator does not explain is active."""
        return self._cool_source_active

    def fresh_observer_disturbance(self, now_monotonic: float) -> float | None:
        """Return the observer disturbance while the reading is fresh.

        Parameters
        ----------
        now_monotonic : float
            Current monotonic timestamp.

        Returns
        -------
        float | None
            The disturbance in ``K/min``, or ``None`` when there is no
            reading or the last one is too old to stand for the room now.
        """
        observer = self._fresh_observer(now_monotonic)
        return None if observer is None else observer.disturbance_kelvin_per_min

    def _fresh_observer(self, now_monotonic: float) -> _ObserverCache | None:
        """Return the last observer reading while it stands for the room now.

        A reading older than ``max_observer_age_seconds``, or one from ahead
        of the clock, is ``None``: the age the anomaly region reads it at.
        """
        if self._observer is None:
            return None
        age = now_monotonic - self._observer.monotonic
        if not 0.0 <= age <= DEFAULT_ANOMALY_PARAMS.max_observer_age_seconds:
            return None
        return self._observer

    @property
    def residual_samples(self) -> int:
        """Return the number of normal samples accumulated in the residual EWMA."""
        return self._residual_samples

    @property
    def residual_sigma_kelvin_per_min(self) -> float | None:
        """Return the armed residual standard deviation in ``K/min``, or ``None``."""
        if self._residual_samples < self.arm_samples:
            return None
        return max(
            self.min_sigma_kelvin_per_min, math.sqrt(max(0.0, self._residual_variance))
        )

    def room_time_constant_minutes(self, now_monotonic: float) -> float | None:
        """Return the observer's room time constant while the reading is fresh.

        A follow-up is then scheduled on the time constant the next
        evaluation uses.
        """
        observer = self._fresh_observer(now_monotonic)
        return None if observer is None else observer.room_time_constant_minutes

    def record_mpc_v2_diagnostics(
        self,
        *,
        now_monotonic: float,
        room_temperature_hat: float,
        radiator_temperature_hat: float,
        disturbance_kelvin_per_min: float,
        disturbance_at_bound: bool,
        normalised_innovation: float,
        room_time_constant_minutes: float,
        k_rad_room_per_min: float,
        k_loss_per_min: float,
        learning_held: bool,
        commanded_valve_percent: float | None,
        room_temperature: float | None = None,
        contact_open: bool = False,
        airing_holds_learning: bool = False,
    ) -> None:
        """Record an MPC v2 observer step and update the slow disturbance baseline.

        The baseline learns from every step, the heating shortfall from a
        step whose opening in effect is above 0 %, read against the baseline
        before the step.

        Parameters
        ----------
        now_monotonic : float
            Monotonic timestamp of the MPC v2 step.
        room_temperature_hat : float
            Kalman-estimated room temperature in degrees Celsius.
        radiator_temperature_hat : float
            Kalman-estimated radiator surface temperature in degrees Celsius.
        disturbance_kelvin_per_min : float
            Clamped DOB disturbance estimate ``D_hat`` in ``K/min``.
        disturbance_at_bound : bool
            Whether ``D_hat`` is saturated at its floor or ceiling.
        normalised_innovation : float
            Prior room prediction innovation divided by innovation sigma.
        room_time_constant_minutes : float
            Effective room thermal time constant in minutes.
        k_rad_room_per_min : float
            Radiator-to-room coupling coefficient in ``1/min``.
        k_loss_per_min : float
            Envelope heat-loss rate coefficient in ``1/min``.
        learning_held : bool
            Whether learner updates are currently held.
        commanded_valve_percent : float | None
            The group valve opening the controller commanded at this step.
            ``None`` when it is not known, which keeps the radiator from
            counting as at rest.
        room_temperature : float | None, optional
            Raw room temperature reading at this step, used to hold innovation
            across quantized sensor plateaus.
        contact_open : bool, optional
            Whether a window/door contact sensor is currently open.
        airing_holds_learning : bool, optional
            Whether a contact is open or the room recovers from it. It keeps
            the baseline and the shortfall as they are, and leaves every
            detector its evidence.
        """
        dt = (
            max(0.0, now_monotonic - self._observer.monotonic)
            if self._observer is not None
            else 60.0
        )

        if contact_open:
            self._last_contact_or_block_monotonic = now_monotonic
        in_post_contact_flush = (
            self._last_contact_or_block_monotonic is not None
            and 0.0
            <= now_monotonic - self._last_contact_or_block_monotonic
            <= POST_CONTACT_FLUSH_SECONDS
        )

        effective_innovation = normalised_innovation
        if contact_open or in_post_contact_flush:
            effective_innovation = 0.0
        elif self._observer is not None and room_temperature is not None:
            prev_room = self._last_observer_room_temperature
            prev_innov = self._observer.normalised_innovation
            if prev_room is not None and abs(room_temperature - prev_room) < 1e-6:
                if (
                    prev_innov < 0.0
                    and normalised_innovation
                    < DEFAULT_ANOMALY_PARAMS.parasitic_recovery_innovation_sigma
                    and abs(normalised_innovation) < abs(prev_innov)
                ):
                    decay = (
                        math.exp(-dt / self.innovation_hold_tau_seconds)
                        if dt > 0.0 and self.innovation_hold_tau_seconds > 0.0
                        else 1.0
                    )
                    effective_innovation = prev_innov * decay
            elif (
                prev_room is not None
                and room_temperature < prev_room
                and prev_innov < 0.0
                and normalised_innovation < 0.0
            ):
                decay = (
                    math.exp(-dt / self.innovation_hold_tau_seconds)
                    if dt > 0.0 and self.innovation_hold_tau_seconds > 0.0
                    else 1.0
                )
                effective_innovation = min(normalised_innovation, prev_innov * decay)

        if room_temperature is not None:
            self._last_observer_room_temperature = room_temperature

        # The source flags read the baseline as it was before this reading,
        # so a source is measured against what the room usually does.
        deviation = (
            disturbance_kelvin_per_min - self._disturbance_baseline_kelvin_per_min
        )
        valve_percent_in_effect = self._commanded_valve_percent
        self._advance_radiator_rest(now_monotonic, commanded_valve_percent)
        cooling = (
            None
            if contact_open
            else self._cooling_at_rest(now_monotonic, room_temperature)
        )
        self._heat_source_confirmable = cooling is not None
        if self._radiator_at_rest:
            self._classify_sources(deviation, dt, cooling)
        if valve_percent_in_effect is not None and self._heating_shortfall_learns(
            valve_percent_in_effect,
            learning_held=learning_held,
            airing_holds_learning=contact_open or airing_holds_learning,
        ):
            self._learn_heating_shortfall(deviation, valve_percent_in_effect, dt)
        self._valve_percent_in_effect = valve_percent_in_effect
        self._commanded_valve_percent = commanded_valve_percent

        has_anomalies = _has_any_non_clear_slot(self._last_anomaly_state)
        if (
            not learning_held
            and not contact_open
            and not airing_holds_learning
            and not has_anomalies
            and self.baseline_tau_seconds > 0.0
        ):
            alpha = 1.0 - math.exp(
                -min(max(dt, 1.0), MAX_SMOOTHING_STEP_SECONDS)
                / self.baseline_tau_seconds
            )
            self._disturbance_baseline_kelvin_per_min += alpha * (
                disturbance_kelvin_per_min - self._disturbance_baseline_kelvin_per_min
            )

        self._observer = _ObserverCache(
            monotonic=now_monotonic,
            room_temperature_hat=room_temperature_hat,
            radiator_temperature_hat=radiator_temperature_hat,
            disturbance_kelvin_per_min=disturbance_kelvin_per_min,
            disturbance_at_bound=disturbance_at_bound,
            normalised_innovation=effective_innovation,
            room_time_constant_minutes=room_time_constant_minutes,
            k_rad_room_per_min=k_rad_room_per_min,
            k_loss_per_min=k_loss_per_min,
        )

    def _advance_radiator_rest(
        self, now_monotonic: float, commanded_valve_percent: float | None
    ) -> None:
        """Track how long the commanded valve opening has stayed at 0 %."""
        if commanded_valve_percent is None or commanded_valve_percent > 0.0:
            self._valve_shut_since_monotonic = None
        elif self._valve_shut_since_monotonic is None:
            self._valve_shut_since_monotonic = now_monotonic
        self._radiator_at_rest = (
            self._valve_shut_since_monotonic is not None
            and now_monotonic - self._valve_shut_since_monotonic
            >= RADIATOR_REST_AFTER_SECONDS
        )

    def _heating_shortfall_learns(
        self, valve_percent: float, *, learning_held: bool, airing_holds_learning: bool
    ) -> bool:
        """Return whether this observer step teaches the heating shortfall.

        Only a heating step teaches it, and none during or after an airing or
        while another anomaly than the sustained loss is in question. Once
        learned, it learns only while the sustained loss watch reads
        ``monitoring``, the radiators hold their heat and learning is not
        held: a loss in question, a paused watch, a loss the watch does not
        count and an open valve without steady heat all stop it.
        While it learns, a found loss does not, nor the hold that loss puts
        on learning.
        """
        if (
            valve_percent <= 0.0
            or airing_holds_learning
            or _has_other_non_clear_slot(self._last_anomaly_state)
        ):
            return False
        if self.heating_reference_learned:
            return (
                not learning_held
                and not self._open_valve_without_steady_heat
                and self._parasitic_loss_watch is ParasiticLossWatch.MONITORING
            )
        loss_found = self._last_anomaly_state.parasitic_loss.phase != FaultPhase.CLEAR
        return not learning_held or loss_found

    def _learn_heating_shortfall(
        self, deviation: float, valve_percent: float, dt: float
    ) -> None:
        """Move the shortfall toward the deviation of this heating step.

        The shortfall is the least-squares slope of the deviation over the
        valve opening, both averaged over the heating steps, so a small
        opening and its noisy ratio weigh little. A learned shortfall moves
        at most ``LEARNED_SHORTFALL_MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR`` per
        hour of heating: it follows a radiator that drifts, and a loss that
        builds up before it is found does not carry it away.
        """
        learned = self.heating_reference_learned
        before = self.heating_shortfall_kelvin_per_min
        opening = min(valve_percent, 100.0) / 100.0
        step = min(max(dt, 1.0), MAX_SMOOTHING_STEP_SECONDS)
        alpha = 1.0 - math.exp(-step / HEATING_SHORTFALL_TAU_SECONDS)
        self._weighted_shortfall_kelvin_per_min += alpha * (
            deviation * opening - self._weighted_shortfall_kelvin_per_min
        )
        self._shortfall_weight += alpha * (opening * opening - self._shortfall_weight)
        self._heating_learned_seconds += step
        if learned:
            limit = LEARNED_SHORTFALL_MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR * step / 3600.0
            drifted = max(
                before - limit,
                min(before + limit, self.heating_shortfall_kelvin_per_min),
            )
            self._weighted_shortfall_kelvin_per_min = drifted * self._shortfall_weight

    def _heating_reference(self) -> HeatingReference:
        """Return the disturbance the room usually reads at the opening in effect.

        That is the opening commanded at the step before the observer's
        last one: its disturbance describes the interval that opening held.
        While the radiator heats, the reference stays inside the narrowest
        bound the observer puts on its disturbance.
        """
        shortfall = self.heating_shortfall_kelvin_per_min
        learned = self.heating_reference_learned
        opening = self._valve_percent_in_effect
        disturbance = self._disturbance_baseline_kelvin_per_min
        if learned and opening is not None and opening > 0.0:
            bound = HEATING_SHORTFALL_BOUND_KELVIN_PER_MIN
            disturbance = max(
                -bound,
                min(bound, disturbance + shortfall * min(opening, 100.0) / 100.0),
            )
        return HeatingReference(
            disturbance_kelvin_per_min=disturbance,
            heating_shortfall_kelvin_per_min=shortfall,
            commanded_valve_percent=opening,
            learned=learned,
        )

    def _classify_sources(
        self, deviation: float, dt: float, cooling: _CoolingSlopes | None
    ) -> None:
        """Smooth the deviation and read the three source flags from it.

        The room has to confirm a heat source: its flags read how the room
        cooled next to the deviation, and keep their value while that is
        unknown. The loss flag reads the deviation alone.

        Parameters
        ----------
        deviation : float
            The observer disturbance relative to the room's baseline, in K/min.
        dt : float
            Seconds since the previous observer step.
        cooling : _CoolingSlopes | None
            How the room cooled over the cooling window, or ``None`` while
            it is unknown.
        """
        alpha = 1.0 - math.exp(
            -min(max(dt, 1.0), MAX_SMOOTHING_STEP_SECONDS)
            / SOURCE_SMOOTHING_TAU_SECONDS
        )
        self._smoothed_deviation_kelvin_per_min += alpha * (
            deviation - self._smoothed_deviation_kelvin_per_min
        )
        smoothed = self._smoothed_deviation_kelvin_per_min
        if cooling is not None:
            self._heat_source_active = _source_active(
                self._heat_source_active,
                smoothed,
                threshold=DEFAULT_SOURCE_ON_KELVIN_PER_MIN,
                release=DEFAULT_SOURCE_OFF_KELVIN_PER_MIN,
                sign=1,
            ) and HEAT_SOURCE_RESIDUAL.confirms(
                self._heat_source_active,
                residual=cooling.residual,
                expected_fall=-cooling.expected,
            )
            self._strong_heat_source_active = _source_active(
                self._strong_heat_source_active,
                smoothed,
                threshold=DEFAULT_STRONG_SOURCE_ON_KELVIN_PER_MIN,
                release=DEFAULT_STRONG_SOURCE_OFF_KELVIN_PER_MIN,
                sign=1,
            ) and STRONG_HEAT_SOURCE_RESIDUAL.confirms(
                self._strong_heat_source_active,
                residual=cooling.residual,
                expected_fall=-cooling.expected,
            )
        self._cool_source_active = _source_active(
            self._cool_source_active,
            smoothed,
            threshold=DEFAULT_SOURCE_ON_KELVIN_PER_MIN,
            release=DEFAULT_SOURCE_OFF_KELVIN_PER_MIN,
            sign=-1,
        )

    def _preview_trv_slope(
        self, entity_id: str, raw_temperature: float | None, now_monotonic: float
    ) -> float | None:
        """Compute the TRV raw temperature slope without mutating state."""
        if raw_temperature is None:
            return None
        sample = self._trv_history.get(entity_id)
        if sample is None:
            return None
        dt = now_monotonic - sample.monotonic
        if dt > self.trv_max_gap_seconds or dt < 0.0:
            return None
        if dt < self.trv_min_dt_seconds:
            return sample.ema_slope_kelvin_per_min
        inst_slope = (raw_temperature - sample.raw_temperature) / (dt / 60.0)
        if sample.ema_slope_kelvin_per_min is None or self.trv_tau_seconds <= 0.0:
            return inst_slope
        alpha = 1.0 - math.exp(-dt / self.trv_tau_seconds)
        return sample.ema_slope_kelvin_per_min + alpha * (
            inst_slope - sample.ema_slope_kelvin_per_min
        )

    def trv_temperature_drops(
        self, *, now_monotonic: float, trv_raw_temperatures: Mapping[str, float | None]
    ) -> dict[str, float | None]:
        """Return how far each TRV reads below its highest reading of the last hour.

        An hour spans the steps of a coarse TRV sensor, which hide a
        radiator that cools down from a slope over a few minutes.

        Parameters
        ----------
        now_monotonic : float
            Monotonic timestamp of the readings.
        trv_raw_temperatures : Mapping[str, float | None]
            Per-TRV raw temperature readings keyed by ``entity_id``.

        Returns
        -------
        dict[str, float | None]
            The drop in kelvin, 0 for a TRV at its highest reading, and
            ``None`` without a reading now or without one committed in the
            last hour.
        """
        return {
            entity_id: self._trv_temperature_drop(
                entity_id, raw_temperature, now_monotonic
            )
            for entity_id, raw_temperature in trv_raw_temperatures.items()
        }

    def _trv_temperature_drop(
        self, entity_id: str, raw_temperature: float | None, now_monotonic: float
    ) -> float | None:
        """Return the drop of one TRV below its committed readings of the last hour."""
        recent = [
            reading
            for monotonic, reading in self._trv_readings.get(entity_id, ())
            if 0.0 <= now_monotonic - monotonic <= TRV_DROP_WINDOW_SECONDS
        ]
        if raw_temperature is None or not recent:
            return None
        return round(max(0.0, max(recent) - raw_temperature), 2)

    def _record_trv_readings(self, snapshot: WorldSnapshot) -> None:
        """Keep the committed TRV readings of the last hour."""
        now_monotonic = snapshot.now_monotonic
        for entity_id, trv in snapshot.trvs.items():
            if trv.raw_temperature is None:
                continue
            readings = self._trv_readings.setdefault(entity_id, deque())
            readings.append((now_monotonic, trv.raw_temperature))
            while now_monotonic - readings[0][0] > TRV_DROP_WINDOW_SECONDS:
                readings.popleft()

    def _windowed_room_slope(
        self,
        *,
        now_monotonic: float,
        room_temperature: float | None,
        fallback_slope_kelvin_per_min: float | None,
        contact_open: bool,
    ) -> tuple[float | None, bool, bool]:
        """Return ``(observed_slope, from_window, measured)`` from the 3-min buffer.

        ``measured`` is ``False`` for the zero slope that stands in while the
        room is not read: under an open contact, and for the flush after it
        or after a block of ``UNREAD_ROOM_BLOCKS``.
        """
        if contact_open:
            return 0.0, True, False

        in_post_contact_flush = (
            self._last_contact_or_block_monotonic is not None
            and 0.0
            <= now_monotonic - self._last_contact_or_block_monotonic
            <= POST_CONTACT_FLUSH_SECONDS
        )

        if room_temperature is not None and self._room_temperature_window:
            last_t, prev_room_temperature = self._room_temperature_window[-1]
            if (
                room_temperature > prev_room_temperature + 1e-6
                and now_monotonic >= last_t
            ):
                dt_last = max(60.0, now_monotonic - last_t)
                return (
                    (room_temperature - prev_room_temperature) / (dt_last / 60.0),
                    True,
                    True,
                )

            if in_post_contact_flush:
                return 0.0, True, False

            best_ref: tuple[float, float] | None = None
            for ref_t, ref_temperature in self._room_temperature_window:
                dt = now_monotonic - ref_t
                if ROOM_SLOPE_WINDOW_MIN_SECONDS <= dt <= ROOM_SLOPE_WINDOW_MAX_SECONDS:
                    if best_ref is None or abs(
                        dt - ROOM_SLOPE_WINDOW_TARGET_SECONDS
                    ) < abs(
                        (now_monotonic - best_ref[0]) - ROOM_SLOPE_WINDOW_TARGET_SECONDS
                    ):
                        best_ref = (ref_t, ref_temperature)
            if best_ref is not None:
                dt = now_monotonic - best_ref[0]
                return (room_temperature - best_ref[1]) / (dt / 60.0), True, True

        if in_post_contact_flush:
            return 0.0, True, False

        return fallback_slope_kelvin_per_min, False, True

    def observe_snapshot(
        self,
        *,
        now_monotonic: float,
        room_temperature: float | None,
        room_temperature_filtered: float | None,
        outdoor_temperature: float | None,
        temperature_slope_kelvin_per_min: float | None,
        heat_loss_rate_kelvin_per_min: float | None,
        cooling_time_constant_minutes: float | None,
        trv_raw_temperatures: Mapping[str, float | None],
        contact_open: bool = False,
    ) -> tuple[ThermalEvidence, dict[str, float | None]]:
        """Build ``ThermalEvidence`` and per-TRV raw slopes without mutating state.

        Parameters
        ----------
        now_monotonic : float
            Monotonic timestamp of the snapshot.
        room_temperature : float | None
            Raw room temperature in degrees Celsius.
        room_temperature_filtered : float | None
            Filtered room temperature in degrees Celsius.
        outdoor_temperature : float | None
            Outdoor temperature in degrees Celsius.
        temperature_slope_kelvin_per_min : float | None
            Room temperature EMA slope in ``K/min``.
        heat_loss_rate_kelvin_per_min : float | None
            Learned fall of the idle room in ``K/min``, as a positive number.
        cooling_time_constant_minutes : float | None
            Learned time constant of the idle room in minutes.
        trv_raw_temperatures : Mapping[str, float | None]
            Per-TRV raw temperature readings keyed by ``entity_id``.
        contact_open : bool, optional
            Whether any contact sensor is currently open or debouncing.

        Returns
        -------
        tuple[ThermalEvidence, dict[str, float | None]]
            Pure ``ThermalEvidence`` and a mapping of ``entity_id`` to its
            previewed raw temperature slope in ``K/min``.
        """
        trv_slopes: dict[str, float | None] = {
            entity_id: self._preview_trv_slope(
                entity_id, raw_temperature, now_monotonic
            )
            for entity_id, raw_temperature in trv_raw_temperatures.items()
        }

        ref_temperature = (
            room_temperature_filtered
            if room_temperature_filtered is not None
            else room_temperature
        )
        passive_slope = compute_expected_passive_slope(
            room_temperature=ref_temperature,
            outdoor_temperature=outdoor_temperature,
            heat_loss_rate_kelvin_per_min=heat_loss_rate_kelvin_per_min,
            cooling_time_constant_minutes=cooling_time_constant_minutes,
        )

        observer_reading: ObserverReading | None = None
        rc2_slope: float | None = None
        if self._observer is not None:
            age_seconds = max(0.0, now_monotonic - self._observer.monotonic)
            observer_reading = ObserverReading(
                age_seconds=age_seconds,
                disturbance_kelvin_per_min=self._observer.disturbance_kelvin_per_min,
                disturbance_baseline_kelvin_per_min=(
                    self._disturbance_baseline_kelvin_per_min
                ),
                disturbance_at_bound=self._observer.disturbance_at_bound,
                normalised_innovation=self._observer.normalised_innovation,
                room_time_constant_minutes=(self._observer.room_time_constant_minutes),
                heating_reference=self._heating_reference(),
            )
            if age_seconds <= DEFAULT_ANOMALY_PARAMS.max_observer_age_seconds:
                rc2_slope = compute_rc2_model_slope(
                    room_temperature_hat=self._observer.room_temperature_hat,
                    radiator_temperature_hat=self._observer.radiator_temperature_hat,
                    outdoor_temperature=outdoor_temperature,
                    disturbance_baseline_kelvin_per_min=(
                        self._disturbance_baseline_kelvin_per_min
                    ),
                    k_rad_room_per_min=self._observer.k_rad_room_per_min,
                    k_loss_per_min=self._observer.k_loss_per_min,
                )

        observed_slope, from_window, slope_measured = self._windowed_room_slope(
            now_monotonic=now_monotonic,
            room_temperature=room_temperature,
            fallback_slope_kelvin_per_min=temperature_slope_kelvin_per_min,
            contact_open=contact_open,
        )

        expected_for_residual = (
            passive_slope
            if passive_slope is not None
            else (
                min(0.0, rc2_slope)
                if rc2_slope is not None
                else (0.0 if from_window else None)
            )
        )
        raw_residual = compute_slope_residual(
            observed_slope_kelvin_per_min=observed_slope,
            expected_slope_kelvin_per_min=expected_for_residual,
        )

        reported_expected_passive = (
            expected_for_residual
            if expected_for_residual is not None and raw_residual is not None
            else passive_slope
        )

        cooling = (
            None
            if contact_open
            else self._cooling_window_slopes(now_monotonic, room_temperature)
        )
        evidence = ThermalEvidence(
            expected_passive_slope_kelvin_per_min=reported_expected_passive,
            slope_residual_kelvin_per_min=raw_residual,
            slope_residual_sigma_kelvin_per_min=self.residual_sigma_kelvin_per_min,
            observer=observer_reading,
            slope_measured=slope_measured,
            room_rise_kelvin=(
                None
                if ref_temperature is None or self._room_average_temperature is None
                else ref_temperature - self._room_average_temperature
            ),
            cooling_residual_kelvin_per_min=(
                None if cooling is None else cooling.residual
            ),
            cooling_window_slope_kelvin_per_min=(
                None
                if contact_open
                else self._slope_at_the_target(now_monotonic, room_temperature)
            ),
        )
        return evidence, trv_slopes

    def _cooling_at_rest(
        self, now_monotonic: float, room_temperature: float | None
    ) -> _CoolingSlopes | None:
        """Return how the room cooled since its radiator came to rest.

        A window that reaches back further holds the rise the radiator's own
        last heat gave the room, and that rise is no additional source.
        ``None`` until the radiator has been at rest for
        ``COOLING_WINDOW_MIN_SECONDS``.
        """
        if self._valve_shut_since_monotonic is None:
            return None
        return self._cooling_window_slopes(
            now_monotonic,
            room_temperature,
            since_monotonic=(
                self._valve_shut_since_monotonic + RADIATOR_REST_AFTER_SECONDS
            ),
        )

    def _cooling_window_slopes(
        self,
        now_monotonic: float,
        room_temperature: float | None,
        *,
        since_monotonic: float = -math.inf,
    ) -> _CoolingSlopes | None:
        """Return the room's slope over the cooling window and the slope expected.

        The window starts at the oldest committed reading at most
        ``COOLING_WINDOW_MAX_SECONDS`` old and taken no sooner than
        ``since_monotonic``. It must span at least
        ``COOLING_WINDOW_MIN_SECONDS``, so it covers the steps of a room
        sensor that reports 0.1 K steps up to an hour apart.
        """
        samples = [
            sample
            for sample in self._cooling_samples(now_monotonic)
            if sample.monotonic >= since_monotonic
        ]
        if (
            room_temperature is None
            or not samples
            or now_monotonic - samples[0].monotonic < COOLING_WINDOW_MIN_SECONDS
        ):
            return None
        ends = [sample.monotonic for sample in samples[1:]] + [now_monotonic]
        expected_change = sum(
            sample.expected_slope_kelvin_per_min * (end - sample.monotonic) / 60.0
            for sample, end in zip(samples, ends, strict=True)
        )
        minutes = (now_monotonic - samples[0].monotonic) / 60.0
        return _CoolingSlopes(
            observed=(room_temperature - samples[0].room_temperature) / minutes,
            expected=expected_change / minutes,
        )

    def _cooling_samples(self, now_monotonic: float) -> list[_CoolingSample]:
        """Return the committed readings of the cooling window, oldest first."""
        return [
            sample
            for sample in self._cooling_window
            if 0.0 <= now_monotonic - sample.monotonic <= COOLING_WINDOW_MAX_SECONDS
        ]

    def _slope_at_the_target(
        self, now_monotonic: float, room_temperature: float | None
    ) -> float | None:
        """Return the room's slope over the cooling window since its target last changed.

        A room held at its old target says nothing about how the heating
        holds the new one, so the slope is unknown until the window spans
        ``COOLING_WINDOW_MIN_SECONDS`` at one target.
        """
        samples = self._cooling_samples(now_monotonic)
        if room_temperature is None or not samples:
            return None
        target = samples[-1].heat_target_temperature
        since = samples[-1]
        for sample in reversed(samples):
            if sample.heat_target_temperature != target:
                break
            since = sample
        elapsed_seconds = now_monotonic - since.monotonic
        if elapsed_seconds < COOLING_WINDOW_MIN_SECONDS:
            return None
        return (room_temperature - since.room_temperature) / (elapsed_seconds / 60.0)

    def _advance_cooling_window(
        self, snapshot: WorldSnapshot, addressed_trvs: Sequence[str]
    ) -> None:
        """Append the committed reading with the slope the room should have next.

        A room whose radiators give off heat should hold; a room whose
        radiators are cold should cool at its passive rate. Without a
        passive rate nothing is expected, and the window starts again.
        """
        evidence = snapshot.thermal_evidence
        passive_slope = (
            evidence.expected_passive_slope_kelvin_per_min
            if evidence is not None
            else None
        )
        if snapshot.room_temperature is None or passive_slope is None:
            self._cooling_window.clear()
            return
        now_monotonic = snapshot.now_monotonic
        if self._cooling_window and now_monotonic <= self._cooling_window[-1].monotonic:
            return
        self._cooling_window.append(
            _CoolingSample(
                monotonic=now_monotonic,
                room_temperature=snapshot.room_temperature,
                heat_target_temperature=snapshot.heat_target_temperature,
                expected_slope_kelvin_per_min=(
                    0.0
                    if radiators_give_off_heat(snapshot, addressed_trvs)
                    else passive_slope
                ),
            )
        )
        while (
            now_monotonic - self._cooling_window[0].monotonic
            > COOLING_WINDOW_MAX_SECONDS
        ):
            self._cooling_window.popleft()

    def _advance_room_average(self, snapshot: WorldSnapshot) -> None:
        """Move the room's average of the last hours toward the committed reading.

        The average is advanced whatever the contacts and blocks, so a room
        that warms back after an open window stands above it as well.
        """
        room_temperature = (
            snapshot.room_temperature_filtered
            if snapshot.room_temperature_filtered is not None
            else snapshot.room_temperature
        )
        if room_temperature is None:
            return
        now_monotonic = snapshot.now_monotonic
        if (
            self._room_average_temperature is None
            or self._room_average_monotonic is None
        ):
            self._room_average_temperature = room_temperature
            self._room_average_monotonic = now_monotonic
            return
        elapsed = max(0.0, now_monotonic - self._room_average_monotonic)
        weight = 1.0 - math.exp(-elapsed / self.room_average_tau_seconds)
        self._room_average_temperature += weight * (
            room_temperature - self._room_average_temperature
        )
        self._room_average_monotonic = now_monotonic

    def commit_cycle(
        self,
        snapshot: WorldSnapshot,
        anomaly_state: AnomalyState,
        *,
        addressed_trvs: Sequence[str],
        anomaly_detection: bool = False,
        control_mode: ControlMode = ControlMode.OPTIMAL,
        learning_held: bool = False,
        heating_blocked_by: HeatingBlock | None = None,
        contact_open: bool = False,
    ) -> None:
        """Advance rolling residual statistics, room buffer, and TRV slopes on commit.

        Parameters
        ----------
        snapshot : WorldSnapshot
            Committed cycle snapshot.
        anomaly_state : AnomalyState
            Post-``decide()`` anomaly region state.
        addressed_trvs : Sequence[str]
            Entity IDs of the TRVs the cycle's decision addressed.
        anomaly_detection : bool, optional
            Whether ``KernelState.anomaly_detection`` is enabled.
        control_mode : ControlMode, optional
            Current control mode of the thermostat.
        learning_held : bool, optional
            Whether learning is held on this cycle.
        heating_blocked_by : HeatingBlock | None, optional
            Active heating block reason, or ``None``.
        contact_open : bool, optional
            Whether any contact sensor is open or debouncing.
        """
        now_monotonic = snapshot.now_monotonic
        self._advance_room_average(snapshot)
        self._last_anomaly_state = anomaly_state
        self._last_anomaly_detection = anomaly_detection
        self._last_now_monotonic = now_monotonic
        # A contact that is open and still debouncing counts as open here, as
        # it does for the room's slope below: the window is open, whatever
        # the region has committed, and the user is shown a paused detector.
        self._parasitic_loss_watch = (
            parasitic_loss_watch(
                anomaly_state,
                snapshot,
                control_mode=control_mode,
                heating_blocked_by=heating_blocked_by,
                contact_open=contact_open,
                addressed_trvs=addressed_trvs,
            )
            if anomaly_detection
            else None
        )
        self._open_valve_without_steady_heat = open_valve_without_steady_heat(
            snapshot, addressed_trvs
        )

        self._record_trv_readings(snapshot)
        for entity_id, trv in snapshot.trvs.items():
            if trv.raw_temperature is None:
                continue
            prev = self._trv_history.get(entity_id)
            if prev is None:
                self._trv_history[entity_id] = _TrvSample(
                    monotonic=now_monotonic,
                    raw_temperature=trv.raw_temperature,
                    ema_slope_kelvin_per_min=None,
                )
                continue
            dt_trv = now_monotonic - prev.monotonic
            if dt_trv > self.trv_max_gap_seconds or dt_trv < 0.0:
                self._trv_history[entity_id] = _TrvSample(
                    monotonic=now_monotonic,
                    raw_temperature=trv.raw_temperature,
                    ema_slope_kelvin_per_min=None,
                )
            elif dt_trv >= self.trv_min_dt_seconds:
                new_slope = self._preview_trv_slope(
                    entity_id, trv.raw_temperature, now_monotonic
                )
                self._trv_history[entity_id] = _TrvSample(
                    monotonic=now_monotonic,
                    raw_temperature=trv.raw_temperature,
                    ema_slope_kelvin_per_min=new_slope,
                )

        room_unread = contact_open or heating_blocked_by in UNREAD_ROOM_BLOCKS
        if (
            room_unread
            or control_mode != ControlMode.OPTIMAL
            or snapshot.room_temperature is None
        ):
            if room_unread:
                self._last_contact_or_block_monotonic = now_monotonic
            self._room_temperature_window.clear()
            self._cooling_window.clear()
        else:
            self._advance_cooling_window(snapshot, addressed_trvs)
            if (
                not self._room_temperature_window
                or now_monotonic > self._room_temperature_window[-1][0]
            ):
                self._room_temperature_window.append(
                    (now_monotonic, snapshot.room_temperature)
                )
            cutoff = now_monotonic - ROOM_SLOPE_WINDOW_MAX_SECONDS
            while (
                len(self._room_temperature_window) > 2
                and self._room_temperature_window[0][0] < cutoff
            ):
                self._room_temperature_window.popleft()

        dt_commit = (
            max(0.0, now_monotonic - self._last_commit_monotonic)
            if self._last_commit_monotonic is not None
            else 60.0
        )
        self._last_commit_monotonic = now_monotonic

        has_anomalies = _has_any_non_clear_slot(anomaly_state)
        evidence = snapshot.thermal_evidence
        residual = (
            evidence.slope_residual_kelvin_per_min if evidence is not None else None
        )
        if (
            not learning_held
            and not contact_open
            and heating_blocked_by is None
            and control_mode == ControlMode.OPTIMAL
            and not has_anomalies
            and residual is not None
            and self.residual_tau_seconds > 0.0
        ):
            alpha = 1.0 - math.exp(
                -min(max(dt_commit, 1.0), MAX_SMOOTHING_STEP_SECONDS)
                / self.residual_tau_seconds
            )
            if self._residual_samples == 0:
                self._residual_mean_kelvin_per_min = residual
                self._residual_variance = 0.0
            else:
                delta = residual - self._residual_mean_kelvin_per_min
                self._residual_mean_kelvin_per_min += alpha * delta
                self._residual_variance = (1.0 - alpha) * (
                    self._residual_variance + alpha * delta * delta
                )
            self._residual_samples += 1

    def export(self) -> AnomalyDiagnosticsExport:
        """Export a JSON-safe snapshot of the anomaly state and evidence tracker."""
        state = self._last_anomaly_state
        now_monotonic = self._last_now_monotonic
        room_codes, trv_codes = (
            visible_codes(state) if self._last_anomaly_detection else ((), {})
        )
        gating = (
            gating_codes(state, now_monotonic)
            if self._last_anomaly_detection
            else frozenset()
        )
        due = (
            next_evaluation_monotonic(
                state,
                room_time_constant_minutes=self.room_time_constant_minutes(
                    now_monotonic
                ),
            )
            if self._last_anomaly_detection
            else None
        )
        return {
            "enabled": self._last_anomaly_detection,
            "visible_anomalies": [code.value for code in room_codes],
            "trv_anomalies": {
                entity_id: [code.value for code in codes]
                for entity_id, codes in trv_codes.items()
            },
            "gating_anomalies": sorted(code.value for code in gating),
            "next_evaluation_monotonic": due,
            "slots": {
                "rapid_loss": _export_slot(state.rapid_loss),
                "parasitic_loss": _export_slot(state.parasitic_loss),
                "no_heat_delivery": _export_slot(state.no_heat_delivery),
                "missing_heat": _export_slot(state.missing_heat),
            },
            "trv_slots": {
                entity_id: {
                    "no_heat_delivery": _export_slot(trv_slot.no_heat_delivery),
                    "valve_stuck_open": _export_slot(trv_slot.valve_stuck_open),
                }
                for entity_id, trv_slot in state.trvs.items()
            },
            "residual_mean_kelvin_per_min": self._residual_mean_kelvin_per_min,
            "residual_sigma_kelvin_per_min": self.residual_sigma_kelvin_per_min,
            "residual_samples": self._residual_samples,
            "disturbance_baseline_kelvin_per_min": (
                self._disturbance_baseline_kelvin_per_min
            ),
            "trv_raw_slopes_kelvin_per_min": {
                entity_id: sample.ema_slope_kelvin_per_min
                for entity_id, sample in sorted(self._trv_history.items())
            },
        }


__all__ = [
    "DEFAULT_ARM_SAMPLES",
    "DEFAULT_BASELINE_TAU_SECONDS",
    "DEFAULT_INNOVATION_HOLD_TAU_SECONDS",
    "DEFAULT_MIN_SIGMA_KELVIN_PER_MIN",
    "DEFAULT_RESIDUAL_TAU_SECONDS",
    "DEFAULT_ROOM_AVERAGE_TAU_SECONDS",
    "DEFAULT_TRV_MAX_GAP_SECONDS",
    "DEFAULT_TRV_MIN_DT_SECONDS",
    "DEFAULT_TRV_TAU_SECONDS",
    "UNREAD_ROOM_BLOCKS",
    "AnomalyDiagnosticsExport",
    "AnomalyEvidenceTracker",
    "FaultSlotExport",
    "HeatSourceStrength",
    "HeatingReferenceState",
    "HeatingShortfall",
    "TrvFaultExport",
    "compute_expected_passive_slope",
    "compute_rc2_model_slope",
    "compute_slope_residual",
]
