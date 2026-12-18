"""Offline batch re-identification of the RC2 plant prior.

The controller's plant prior is static for the lifetime of a room. The
information needed to correct it lives in the few moments with real
excitation — the morning heat-up after a night setback and free cool-downs
with the valve closed; regulation at a constant setpoint carries almost
none. This module collects one sample per control cycle into a bounded
in-memory buffer, extracts those transients, fits ``tau_room_min`` and
``gain_heater`` by minimising the prediction error of a full RC2
simulation over the training segments, and validates the candidate on a
held-out segment. Only a fit that predicts the held-out transient
measurably better than the current prior is offered for adoption;
everything else leaves the prior untouched.

``tau_rad_min`` and ``coupling_rad_room`` stay at their defaults: with a
room-temperature output they are weakly identifiable, and across realistic
building profiles a fixed value is more robust than per-room derivation.

The module also holds the per-cycle learning decisions the entity applies.

Everything here is pure CPU work with no HA dependencies. The caller runs
:func:`run_reid_fit` in an executor and applies an accepted result through
the state manager's bumpless adopt path.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import math
from typing import Final, Literal

from ..mpc_v2_internals.plant import (
    GAIN_HEATER_BOUNDS,
    TAU_ROOM_BOUNDS_MIN,
    PlantParams,
)
from ..plant_preset import DEFAULT_FLOW_TEMPERATURE

# Offline re-identification cadence: at most one fit attempt per key in this
# interval, and only once the sample buffer holds enough history to plausibly
# contain full transients (240 samples ≈ 4-20 h depending on cycle rate).
REID_FIT_INTERVAL_SECONDS: Final = 6 * 3600.0
REID_MIN_SAMPLES: Final = 240

# A stored re-identification result counts as fitted under the flow
# temperature the plant model uses when the two differ by less than this, in
# kelvin. It absorbs float error, not a real change.
REID_FLOW_TOLERANCE_KELVIN: Final = 0.05

# The activity a sample shows: valve well open, valve (almost) closed, or
# neither, which no segment is cut from.
type SampleClass = Literal["heating", "idle", "other"]
type SegmentKind = Literal["heatup", "cooldown"]
type ReidStatus = Literal["accepted", "rejected", "insufficient_data"]


@dataclass
class ReidSample:
    """One per-cycle observation of the room/TRV/valve state."""

    t_s: float
    T_room: float
    u_frac: float
    T_outdoor: float | None = None
    T_trv: float | None = None
    window_open: bool = False
    # Recorded while learning was paused: like an open-contact sample it
    # never enters a fit and cuts the run it falls into.
    learning_paused: bool = False


@dataclass
class ReidBuffer:
    """Bounded, spacing-deduplicated sample buffer for one MPC key.

    Held in memory only — after a restart the buffer refills within a day,
    while the *result* of a fit is persisted separately. The spacing floor
    also collapses the per-TRV dispatches of a multi-TRV group (milliseconds
    apart) into one sample per control pass.
    """

    maxlen: int = 2016
    min_spacing_s: float = 60.0
    samples: list[ReidSample] = field(default_factory=list)

    def append(self, sample: ReidSample) -> bool:
        """Add a sample; returns ``False`` when deduped or non-finite.

        A paused sample deduped by the spacing floor marks the sample it
        follows as paused instead, so a pause cuts the buffer even when it
        starts right after a sample.
        """
        for value in (sample.t_s, sample.T_room, sample.u_frac):
            if not math.isfinite(value):
                return False
        for optional in (sample.T_outdoor, sample.T_trv):
            if optional is not None and not math.isfinite(optional):
                return False
        if self.samples and sample.t_s - self.samples[-1].t_s < self.min_spacing_s:
            if sample.learning_paused:
                self.samples[-1] = replace(self.samples[-1], learning_paused=True)
            return False
        self.samples.append(sample)
        if len(self.samples) > self.maxlen:
            del self.samples[: len(self.samples) - self.maxlen]
        return True


@dataclass
class MpcV2ReidData:
    """Persisted result of an accepted offline re-identification.

    Carries the fitted plant-prior components plus the validation metrics
    of the accepting fit; the sample buffer that produced it is in-memory
    only and never persisted. ``flow_temperature`` is the supply water
    temperature in °C the fit simulated the room with: the fitted gain
    absorbs any error in it, so the result only describes the room under
    that flow temperature.
    """

    tau_room_minutes: float = 0.0
    gain_heater: float = 0.0
    fitted_ts: float = 0.0
    rmse_prior_kelvin: float = 0.0
    rmse_fit_kelvin: float = 0.0
    n_segments: int = 0
    flow_temperature: float = DEFAULT_FLOW_TEMPERATURE


@dataclass
class MpcV2ReidRuntime:
    """In-memory collection/scheduling state for one MPC key.

    Lost on restart by design: the buffer refills within a day and the
    attempt timer simply starts over.
    """

    buffer: ReidBuffer = field(default_factory=ReidBuffer)
    last_fit_attempt_ts: float = 0.0
    fit_inflight: bool = False


@dataclass
class Segment:
    """A contiguous, informative transient cut from the sample buffer."""

    kind: SegmentKind
    samples: list[ReidSample]

    @property
    def end_t_s(self) -> float:
        """Timestamp of the segment's last sample."""
        return self.samples[-1].t_s


# Room time constants (minutes) the fit also starts from besides the prior.
# The training error has local minima at the parameter bounds; a single start
# from a prior far from the room can settle in one of them.
_FIT_START_TAU_ROOM_MIN: Final = (120.0, 480.0, 1500.0)


@dataclass
class ReidConfig:
    """Thresholds for segment extraction, fitting, and validation."""

    # Segment extraction. A sample is "heating" above u_heating_frac and
    # "idle" below u_idle_frac; runs are cut at window-open samples, missing
    # outdoor readings, class changes, and sampling gaps.
    u_heating_frac: float = 0.5
    u_idle_frac: float = 0.05
    max_gap_s: float = 1800.0
    min_duration_s: float = 2400.0
    min_samples: int = 8
    min_heatup_rise_K: float = 0.8
    min_cooldown_drop_K: float = 0.3

    # Fit and validation. Acceptance needs both a relative win (so the fit
    # must clearly beat the prior) and an absolute one (so a near-perfect
    # prior is not replaced over discretisation noise).
    min_segments: int = 3
    min_improvement: float = 0.1
    min_improvement_K: float = 0.05
    substep_s: float = 150.0
    max_iterations: int = 200


@dataclass(frozen=True)
class ReidFit:
    """Fitted plant parameters and the holdout RMSEs that judged them."""

    tau_room_min: float
    gain_heater: float
    rmse_prior_K: float
    rmse_fit_K: float


@dataclass(frozen=True)
class ReidOutcome:
    """Result of one batch fit attempt.

    ``fit`` is present exactly when a fit ran, that is for ``accepted`` and
    ``rejected``; ``insufficient_data`` carries none.
    """

    status: ReidStatus
    n_segments: int = 0
    n_samples: int = 0
    fit: ReidFit | None = None

    def __post_init__(self) -> None:
        """Hold ``fit`` to the status it belongs to."""
        if (self.fit is None) != (self.status == "insufficient_data"):
            raise ValueError(
                f"ReidOutcome status {self.status!r} with fit={self.fit!r}"
            )

    @property
    def accepted_fit(self) -> ReidFit | None:
        """The fit to adopt, or ``None`` unless the holdout accepted it."""
        return self.fit if self.status == "accepted" else None


def _classify(sample: ReidSample, config: ReidConfig) -> SampleClass:
    if sample.u_frac >= config.u_heating_frac:
        return "heating"
    if sample.u_frac <= config.u_idle_frac:
        return "idle"
    return "other"


def extract_segments(samples: list[ReidSample], config: ReidConfig) -> list[Segment]:
    """Cut the buffer into informative heat-up / cool-down transients.

    Runs are contiguous stretches of one activity class with the window
    closed, an outdoor reading present, and no sampling gap larger than
    ``max_gap_s``. A run qualifies as a segment when it is long enough and
    the room temperature actually moved: rose by ``min_heatup_rise_K``
    during heating, or fell by ``min_cooldown_drop_K`` while idle with the
    outdoors colder than the room (free cool-down, not solar gain).
    """
    segments: list[Segment] = []
    run: list[ReidSample] = []
    run_class: SampleClass | None = None

    def _flush() -> None:
        nonlocal run
        if len(run) >= config.min_samples and (
            run[-1].t_s - run[0].t_s >= config.min_duration_s
        ):
            delta = run[-1].T_room - run[0].T_room
            if run_class == "heating" and delta >= config.min_heatup_rise_K:
                segments.append(Segment(kind="heatup", samples=list(run)))
            elif run_class == "idle" and -delta >= config.min_cooldown_drop_K:
                outdoor = [s.T_outdoor for s in run if s.T_outdoor is not None]
                if outdoor and (sum(outdoor) / len(outdoor)) < run[-1].T_room:
                    segments.append(Segment(kind="cooldown", samples=list(run)))
        run = []

    for sample in samples:
        if sample.window_open or sample.learning_paused or sample.T_outdoor is None:
            _flush()
            run_class = None
            continue
        sample_class = _classify(sample, config)
        gap_broken = bool(run) and sample.t_s - run[-1].t_s > config.max_gap_s
        if sample_class != run_class or gap_broken or sample_class == "other":
            _flush()
            run_class = sample_class
        if sample_class != "other":
            run.append(sample)
    _flush()
    return segments


def _simulate_room(
    params: PlantParams, segment: Segment, substep_s: float
) -> list[float]:
    """Simulate T_room over a segment; returns one value per sample.

    Plain-float forward Euler with sub-stepping so the radiator time
    constant stays resolved even when samples are many minutes apart.
    Inputs (valve fraction, outdoor) are held zero-order from the left
    sample of each interval. The initial radiator state is seeded from the
    TRV reading when available, otherwise from the room temperature.
    """
    first = segment.samples[0]
    T_room = first.T_room
    T_rad = first.T_trv if first.T_trv is not None else first.T_room
    out: list[float] = [T_room]
    for prev, cur in zip(segment.samples, segment.samples[1:]):
        dt_s = cur.t_s - prev.t_s
        n_sub = max(1, math.ceil(dt_s / substep_s))
        h_min = (dt_s / n_sub) / 60.0
        u = max(0.0, min(1.0, prev.u_frac))
        T_outdoor = prev.T_outdoor if prev.T_outdoor is not None else T_room
        for _ in range(n_sub):
            dT_rad = (
                params.gain_heater * u * (params.T_water - T_rad) - (T_rad - T_room)
            ) / params.tau_rad_min
            dT_room = (
                params.coupling_rad_room * (T_rad - T_room) - (T_room - T_outdoor)
            ) / params.tau_room_min
            T_room += dT_room * h_min
            T_rad += dT_rad * h_min
        out.append(T_room)
    return out


def _sse(params: PlantParams, segments: list[Segment], config: ReidConfig) -> float:
    total = 0.0
    for segment in segments:
        simulated = _simulate_room(params, segment, config.substep_s)
        for sim, sample in zip(simulated[1:], segment.samples[1:]):
            err = sim - sample.T_room
            total += err * err
    return total


def _rmse(params: PlantParams, segments: list[Segment], config: ReidConfig) -> float:
    n = sum(len(s.samples) - 1 for s in segments)
    if n <= 0:
        return math.inf
    return math.sqrt(_sse(params, segments, config) / n)


def _nelder_mead(
    objective: Callable[[list[float]], float],
    x0: list[float],
    step: float,
    max_iterations: int,
) -> list[float]:
    """Minimise ``objective`` from ``x0`` with a standard Nelder-Mead simplex.

    Deterministic and dependency-free; adequate for the smooth 2-parameter
    log-space landscape of the RC2 fit. Stops on iteration budget or when
    the simplex collapses below a fixed spread.
    """
    n = len(x0)
    simplex = [list(x0)]
    for i in range(n):
        vertex = list(x0)
        vertex[i] += step
        simplex.append(vertex)
    values = [objective(v) for v in simplex]

    for _ in range(max_iterations):
        order = sorted(range(len(simplex)), key=lambda i: values[i])
        simplex = [simplex[i] for i in order]
        values = [values[i] for i in order]
        if abs(values[-1] - values[0]) < 1e-12:
            break
        centroid = [sum(vertex[i] for vertex in simplex[:-1]) / n for i in range(n)]
        worst = simplex[-1]
        reflected = [c + (c - w) for c, w in zip(centroid, worst)]
        f_reflected = objective(reflected)
        if f_reflected < values[0]:
            expanded = [c + 2.0 * (c - w) for c, w in zip(centroid, worst)]
            f_expanded = objective(expanded)
            if f_expanded < f_reflected:
                simplex[-1], values[-1] = expanded, f_expanded
            else:
                simplex[-1], values[-1] = reflected, f_reflected
        elif f_reflected < values[-2]:
            simplex[-1], values[-1] = reflected, f_reflected
        else:
            contracted = [c + 0.5 * (w - c) for c, w in zip(centroid, worst)]
            f_contracted = objective(contracted)
            if f_contracted < values[-1]:
                simplex[-1], values[-1] = contracted, f_contracted
            else:
                best = simplex[0]
                simplex = [best] + [
                    [b + 0.5 * (v - b) for b, v in zip(best, vertex)]
                    for vertex in simplex[1:]
                ]
                values = [values[0]] + [objective(v) for v in simplex[1:]]
    order = sorted(range(len(simplex)), key=lambda i: values[i])
    return simplex[order[0]]


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    return max(bounds[0], min(bounds[1], value))


def _params_from_x(x: list[float], prior: PlantParams) -> PlantParams:
    """Map log-space optimiser coordinates onto a bounded parameter set."""
    return replace(
        prior,
        tau_room_min=_clamp(math.exp(x[0]), TAU_ROOM_BOUNDS_MIN),
        gain_heater=_clamp(math.exp(x[1]), GAIN_HEATER_BOUNDS),
    )


def run_reid_fit(
    samples: list[ReidSample], prior: PlantParams, config: ReidConfig | None = None
) -> ReidOutcome:
    """Extract segments, fit tau_room/gain, and validate on a holdout.

    The holdout is the most recent segment; training needs at least one
    heat-up (the only place ``gain_heater`` is identifiable — cool-downs
    constrain only ``tau_room_min``). The fit starts from the prior and from
    each of :data:`_FIT_START_TAU_ROOM_MIN` and keeps the lowest training
    error. The candidate is accepted when its holdout RMSE beats the prior's
    by at least ``config.min_improvement``.

    A holdout without meaningful heating (all valve fractions at or below
    ``config.u_idle_frac``) carries no information about ``gain_heater``: the
    simulated heater term is near zero on every step, so any gain yields
    the same holdout prediction and a badly fitted gain could ride in on a
    tau improvement alone. In that case the candidate keeps the prior's
    gain and only the tau value is up for adoption — the holdout then
    validates exactly the parameter set the caller would adopt.
    """
    config = config or ReidConfig()
    segments = extract_segments(samples, config)
    n_samples = sum(len(s.samples) for s in segments)
    if len(segments) < config.min_segments:
        return ReidOutcome(
            status="insufficient_data", n_segments=len(segments), n_samples=n_samples
        )

    segments = sorted(segments, key=lambda s: s.end_t_s)
    train, holdout = segments[:-1], [segments[-1]]
    if not any(s.kind == "heatup" for s in train):
        return ReidOutcome(
            status="insufficient_data", n_segments=len(segments), n_samples=n_samples
        )

    def objective(x: list[float]) -> float:
        return _sse(_params_from_x(x, prior), train, config)

    start_gain = math.log(_clamp(prior.gain_heater, GAIN_HEATER_BOUNDS))
    starts = [
        [math.log(_clamp(tau, TAU_ROOM_BOUNDS_MIN)), start_gain]
        for tau in dict.fromkeys((prior.tau_room_min, *_FIT_START_TAU_ROOM_MIN))
    ]
    x_best = min(
        (
            _nelder_mead(
                objective, x0, step=math.log(1.3), max_iterations=config.max_iterations
            )
            for x0 in starts
        ),
        key=objective,
    )
    fitted = _params_from_x(x_best, prior)

    holdout_max_u = max((s.u_frac for seg in holdout for s in seg.samples), default=0.0)
    if holdout_max_u <= config.u_idle_frac:
        fitted = replace(fitted, gain_heater=prior.gain_heater)

    rmse_prior = _rmse(prior, holdout, config)
    rmse_fit = _rmse(fitted, holdout, config)
    accepted = (
        math.isfinite(rmse_fit)
        and math.isfinite(rmse_prior)
        and rmse_fit <= (1.0 - config.min_improvement) * rmse_prior
        and rmse_prior - rmse_fit >= config.min_improvement_K
    )
    return ReidOutcome(
        status="accepted" if accepted else "rejected",
        n_segments=len(segments),
        n_samples=n_samples,
        fit=ReidFit(
            tau_room_min=fitted.tau_room_min,
            gain_heater=fitted.gain_heater,
            rmse_prior_K=rmse_prior,
            rmse_fit_K=rmse_fit,
        ),
    )


def reid_fits_flow(data: MpcV2ReidData, flow_temperature: float) -> bool:
    """Return whether ``data`` was fitted under ``flow_temperature`` (°C).

    Its heater gain carries whatever error the flow temperature of the fit
    had, so under another one it misstates the room.
    """
    return abs(data.flow_temperature - flow_temperature) < REID_FLOW_TOLERANCE_KELVIN


def build_reid_sample(
    *,
    room_temperature: float,
    applied_valve_percent: float | None,
    trv_temperature: float | None,
    outdoor_temperature: float | None,
    learning_held: bool,
    last_sample: ReidSample | None,
    read_time_seconds: Callable[[], float],
    read_sensor_optimal: Callable[[], bool],
    read_contact_open: Callable[[], bool],
) -> ReidSample | None:
    """Return the observation one control cycle adds to the buffer, if any.

    The three readers are called only on the path that needs them: the
    monotonic time only for a sample this returns, the rung only on a cycle
    that is not held, and the contact only for a real sample.

    Sampling is gated to the OPTIMAL rung of the fail-soft ladder
    (``read_sensor_optimal``): under SENSOR_FALLBACK
    ``room_temperature`` freezes at the last valid reading while the valve
    keeps moving, so a recorded sample would pair a frozen temperature with
    live valve activity and bias the tau/gain fit (the holdout is drawn from
    the same buffer and cannot catch this). The resulting recording pause
    leaves a time gap that the segmenter cuts on (``ReidConfig.max_gap_s``),
    keeping transients on either side of a degraded episode separate.

    ``applied_valve_percent`` is the valve input the room saw; without one
    the cycle records nothing, because a proposal is not evidence of a
    physical valve input. ``read_contact_open`` reports an open window or door
    whether or not window detection acts on it: the fit learns the room's
    physics, and an open-contact sample never enters a fit but cuts the
    segment at the right place.

    While learning is held the cycle returns a paused sample instead, which
    cuts the buffer like an open contact, so no fitted transient spans the
    pause however short it is, but only when ``last_sample`` is not one
    already: more would only push real samples out of the bounded buffer
    during a long pause. A pause cuts the buffer on any rung.
    """
    if learning_held:
        if last_sample is None or not last_sample.learning_paused:
            return ReidSample(
                t_s=read_time_seconds(),
                T_room=room_temperature,
                u_frac=0.0,
                learning_paused=True,
            )
        return None
    if not read_sensor_optimal():
        return None
    if applied_valve_percent is None:
        return None
    u_frac = applied_valve_percent / 100.0
    if not math.isfinite(u_frac):
        return None
    u_frac = max(0.0, min(1.0, u_frac))
    return ReidSample(
        t_s=read_time_seconds(),
        T_room=room_temperature,
        u_frac=u_frac,
        T_outdoor=outdoor_temperature,
        T_trv=trv_temperature if isinstance(trv_temperature, (int, float)) else None,
        window_open=read_contact_open(),
    )


def claim_reid_fit(
    runtime: MpcV2ReidRuntime, *, now_seconds: float, learning_held: bool
) -> list[ReidSample] | None:
    """Claim a due fit for ``runtime`` and return the samples it runs on.

    A fit is due at most once per :data:`REID_FIT_INTERVAL_SECONDS` of the
    monotonic ``now_seconds``, only once the buffer holds
    :data:`REID_MIN_SAMPLES` samples, never while one is in flight and
    never while learning is held. Claiming stamps the attempt and marks the
    fit in flight; the caller clears ``fit_inflight`` once it finishes or
    fails to start. The samples are a snapshot, so a fit running on another
    thread never races later appends.
    """
    if learning_held:
        return None
    if runtime.fit_inflight:
        return None
    if now_seconds - runtime.last_fit_attempt_ts < REID_FIT_INTERVAL_SECONDS:
        return None
    if len(runtime.buffer.samples) < REID_MIN_SAMPLES:
        return None
    runtime.last_fit_attempt_ts = now_seconds
    runtime.fit_inflight = True
    return list(runtime.buffer.samples)


def reid_result_from_outcome(
    outcome: ReidOutcome, *, fitted_at_seconds: float, flow_temperature: float
) -> MpcV2ReidData | None:
    """Return the result to store for ``outcome``, or ``None`` unless accepted.

    ``fitted_at_seconds`` is the wall-clock time of the fit and
    ``flow_temperature`` (°C) the one of the prior the fit started from.
    """
    fit = outcome.accepted_fit
    if fit is None:
        return None
    return MpcV2ReidData(
        tau_room_minutes=fit.tau_room_min,
        gain_heater=fit.gain_heater,
        fitted_ts=fitted_at_seconds,
        rmse_prior_kelvin=fit.rmse_prior_K,
        rmse_fit_kelvin=fit.rmse_fit_K,
        n_segments=outcome.n_segments,
        flow_temperature=flow_temperature,
    )
