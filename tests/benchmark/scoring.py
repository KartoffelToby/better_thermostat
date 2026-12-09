"""Weighted scoring across the user-priority dimensions.

Each (controller, scenario) pair produces a continuous 0..1 score per
dimension (comfort, actuator longevity, energy) and a weighted aggregate
under a chosen ``UserProfile``.

Each dimension is normalised against the reference (``runner.reference_metrics``,
DESIGN.md §3): every comfort component against the best value a
clairvoyant run of ``adapters/oracle.py`` reaches in it, valve travel and
energy against the run without foresight:

* The reference's value → ``1.0`` (a candidate that beats it, within the
  tolerances of :func:`beaten_components`, also scores ``1.0``)
* Controller value ≥ "failure" threshold → ``0.0``
* Linear interpolation in between

Failure thresholds are chosen so the score scale is interpretable:

* Comfort: weighted penalty of discomfort (0.5), overshoot (0.25) and
  settling (0.25). Discomfort is the deviation beyond the ±0.2 K band in
  K·h; it saturates at 0.5 K beyond the reference's, averaged over the
  scored phase (at least 4 h). Overshoot saturates at 1 K extra. Settling
  is the time until the room enters the band to stay; it saturates at
  four times the larger of the reference's settling and
  :data:`SETTLING_FLOOR_MIN` beyond the reference's, and a run that never
  settles counts as settling at the end of its settling window. Only a
  scenario whose scored phase opens with a move of the setpoint scores
  settling; elsewhere discomfort and overshoot share the comfort score in
  the ratio 2:1. A single saturated component costs its weight; comfort
  reaches 0 only when all its components saturate
* Actuator: valve travel per day of the run; a controller with ≥ 5× the
  reference's travel per day scores 0; below a small floor per day the excess
  is scored against the floor, and above a ceiling per day the reference's
  travel counts as the ceiling, so a reference that moves the valve a lot
  does not make valve travel free
* Energy: heat delivered to the room beyond the reference's — ≥ 2× the
  reference's heat scores 0. Heating less earns no extra credit: where it
  misses the setpoint, comfort counts that

Resilience is not a continuous per-run dimension — it shows up as
catastrophic comfort/actuator scores in the edge-case scenarios
(sensor dropout, large outdoor steps, etc.). It is captured implicitly
by averaging across all scenarios.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from .metrics import MetricValues


@dataclass(frozen=True)
class DimensionScores:
    """Sub-scores per dimension, plus the weighted overall score.

    Attributes
    ----------
    comfort : float
        Comfort sub-score in 0..1.
    actuator : float
        Actuator-longevity sub-score in 0..1.
    energy : float
        Energy sub-score in 0..1.
    overall : float
        Profile-weighted aggregate of the three sub-scores.
    """

    comfort: float
    actuator: float
    energy: float
    overall: float


@dataclass(frozen=True)
class UserProfile:
    """Weights expressing the user's relative priorities.

    The three weights must sum to 1. ``balanced`` is the safe default;
    the other profiles bias the score toward a specific axis.

    Attributes
    ----------
    name : str
        Profile identifier used in reports and the CLI.
    w_comfort : float
        Weight of the comfort dimension.
    w_actuator : float
        Weight of the actuator-longevity dimension.
    w_energy : float
        Weight of the energy dimension.
    """

    name: str
    w_comfort: float
    w_actuator: float
    w_energy: float

    def __post_init__(self) -> None:
        """Validate that each weight is in [0, 1] and the three sum to 1.0.

        Raises
        ------
        ValueError
            If any weight falls outside [0, 1], or the weights do not sum
            to 1.0 within tolerance.
        """
        weights = (self.w_comfort, self.w_actuator, self.w_energy)
        if any(w < 0.0 or w > 1.0 for w in weights):
            raise ValueError(
                f"UserProfile weights must each be in [0, 1], got {weights} for {self.name}"
            )
        s = sum(weights)
        if not math.isclose(s, 1.0, abs_tol=1e-3):
            raise ValueError(
                f"UserProfile weights must sum to 1.0, got {s:.4f} for {self.name}"
            )


PROFILES: dict[str, UserProfile] = {
    "balanced": UserProfile("balanced", 0.50, 0.30, 0.20),
    "comfort_first": UserProfile("comfort_first", 0.75, 0.15, 0.10),
    "longevity_first": UserProfile("longevity_first", 0.30, 0.55, 0.15),
    "energy_first": UserProfile("energy_first", 0.30, 0.15, 0.55),
}


# --- Sub-score helpers ---


def _clamp_01(x: float) -> float:
    return max(0.0, min(1.0, x))


#: The settling, in minutes, a candidate's excess is scored against where
#: the reference settles faster: against a reference that settles at once
#: a candidate reaches the full penalty at four floors, against a slower
#: one at five times the reference's settling. DESIGN.md §5 gives the data
#: behind the value.
SETTLING_FLOOR_MIN = 30.0


def settling_penalty(metrics: MetricValues, reference: MetricValues) -> float:
    """Return the settling component's penalty in 0..1.

    A candidate that never settles is taken to settle at the end of its
    settling window, the least the run shows. Without a reference settling
    there is nothing to compare against, and no penalty.
    """
    if math.isinf(reference.settling_time_min):
        return 0.0
    settling = metrics.settling_time_min
    if math.isinf(settling):
        settling = metrics.settling_window_min
    excess = max(0.0, settling - reference.settling_time_min)
    scale = 4.0 * max(reference.settling_time_min, SETTLING_FLOOR_MIN)
    return _clamp_01(excess / scale)


#: Mean deviation beyond the comfort band, in excess of the oracle's, at
#: which the discomfort component saturates; and the shortest phase it is
#: averaged over, so a brief event in a short run still weighs.
_DISCOMFORT_FAILURE_K = 0.5
_DISCOMFORT_MIN_DURATION_H = 4.0


def comfort_score(metrics: MetricValues, oracle: MetricValues) -> float:
    """Score comfort across discomfort, overshoot and settling.

    Weights inside comfort: 0.5 discomfort, 0.25 overshoot, 0.25 settling,
    or 2/3 discomfort and 1/3 overshoot where the scenario scores no
    settling. Failure thresholds: 0.5 K mean excess discomfort, +1 K
    overshoot, settling four times the larger of the reference's and
    :data:`SETTLING_FLOOR_MIN` beyond the reference's.

    Parameters
    ----------
    metrics : MetricValues
        Candidate controller's metrics.
    oracle : MetricValues
        Oracle baseline metrics for the same scenario.

    Returns
    -------
    float
        Comfort score; 1.0 matches the reference, 0.0 is at/beyond the
        failure thresholds.
    """
    discomfort_excess = max(0.0, metrics.discomfort_K_h - oracle.discomfort_K_h)
    duration_h = max(metrics.transient_duration_h, _DISCOMFORT_MIN_DURATION_H)
    discomfort_pen = _clamp_01(discomfort_excess / (_DISCOMFORT_FAILURE_K * duration_h))

    overshoot_excess = max(0.0, metrics.max_overshoot_K - oracle.max_overshoot_K)
    overshoot_pen = _clamp_01(overshoot_excess / 1.0)

    if not oracle.settling_scored:
        return 1.0 - (0.5 * discomfort_pen + 0.25 * overshoot_pen) / 0.75
    settling_pen = settling_penalty(metrics, oracle)
    penalty = 0.5 * discomfort_pen + 0.25 * overshoot_pen + 0.25 * settling_pen
    return 1.0 - penalty


#: Valve travel per day (Σ|Δu|, percent per 24 h) below which an oracle
#: counts as practically idle. Excess travel is scored against this floor
#: instead of the oracle's own travel, so the score stays continuous as the
#: oracle's travel approaches zero: against an idle oracle a candidate
#: reaches 0 at four floors, against a busy one at five times the oracle.
#: DESIGN.md §6 gives the data behind the value.
ACTUATOR_FLOOR_PCT_PER_DAY = 200.0

#: Valve travel per day above which the reference's travel no longer sets
#: the yardstick: where the run without foresight re-plans at every window
#: or setpoint change it moves the valve thousands of percent a day, and a
#: candidate would move it as much for free. Ten full strokes a day lies
#: above what that run travels in nine of ten cells (DESIGN.md §6).
ACTUATOR_CEILING_PCT_PER_DAY = 1000.0

_HOURS_PER_DAY = 24.0


def valve_travel_per_day(metrics: MetricValues) -> float:
    """Return the run's valve travel per 24 h, in percent.

    A run of a single sample spans no time and moved nothing; it returns 0.
    """
    if metrics.run_duration_h <= 0.0:
        return 0.0
    return metrics.total_valve_travel_percent * _HOURS_PER_DAY / metrics.run_duration_h


def actuator_score(metrics: MetricValues, oracle: MetricValues) -> float:
    """Score valve travel per day relative to the oracle's.

    Travel is taken per 24 h of the run, so a run's length does not change
    the score of the same daily behaviour. The yardstick is the oracle's
    travel per day, at most ``ACTUATOR_CEILING_PCT_PER_DAY``. Failure
    threshold: 4× the yardstick, at least ``ACTUATOR_FLOOR_PCT_PER_DAY``, in
    excess of the yardstick. Cycle count is *not* used directly — see
    DESIGN.md §5 (actuator metric): tracking-precise controllers (oracle)
    cycle many small times; total travel is the honest wear/battery proxy.

    Parameters
    ----------
    metrics : MetricValues
        Candidate controller's metrics.
    oracle : MetricValues
        Oracle baseline metrics for the same scenario.

    Returns
    -------
    float
        Actuator score in 0..1.
    """
    candidate_per_day = valve_travel_per_day(metrics)
    yardstick = min(valve_travel_per_day(oracle), ACTUATOR_CEILING_PCT_PER_DAY)
    excess = max(0.0, candidate_per_day - yardstick)
    scale = 4.0 * max(yardstick, ACTUATOR_FLOOR_PCT_PER_DAY)
    return _clamp_01(1.0 - excess / scale)


#: Below this oracle heat the ratio is ill-conditioned (the scenario
#: barely heated), so the deviation is scored against this absolute floor
#: instead. A candidate that deviates by a full floor scores 0.
_ENERGY_FLOOR_K = 0.1


def energy_score(metrics: MetricValues, oracle: MetricValues) -> float:
    """Score heat delivered to the room beyond the oracle's.

    The oracle delivers the heat required to track the setpoint, so heat
    beyond it is waste: ≥ 2× the oracle's heat scores 0. Less heat than
    the oracle's earns no extra credit. It is usually a missed setpoint,
    which comfort scores, and counting it here as well would charge it
    twice; where the oracle over-heats, as under sun, it is a saving this
    score does not reward.

    Parameters
    ----------
    metrics : MetricValues
        Candidate controller's metrics.
    oracle : MetricValues
        Oracle baseline metrics for the same scenario.

    Returns
    -------
    float
        Energy score in 0..1.
    """
    if oracle.delivered_heat_K < _ENERGY_FLOOR_K:
        # Oracle barely heated, so the ratio is ill-conditioned. Score the
        # candidate's absolute excess over the oracle against the floor
        # rather than treating every candidate as oracle-equivalent.
        excess = max(0.0, metrics.delivered_heat_K - oracle.delivered_heat_K)
        return _clamp_01(1.0 - excess / _ENERGY_FLOOR_K)
    ratio = metrics.delivered_heat_K / oracle.delivered_heat_K
    return _clamp_01(1.0 - max(0.0, ratio - 1.0))


def compute_scores(
    metrics: MetricValues, oracle: MetricValues, profile: UserProfile
) -> DimensionScores:
    """Compute all three sub-scores plus the profile-weighted overall.

    Parameters
    ----------
    metrics : MetricValues
        Candidate controller's metrics.
    oracle : MetricValues
        Oracle baseline metrics for the same scenario.
    profile : UserProfile
        Weighting profile for the overall aggregate.

    Returns
    -------
    DimensionScores
        Sub-scores and the weighted overall score.
    """
    c = comfort_score(metrics, oracle)
    a = actuator_score(metrics, oracle)
    e = energy_score(metrics, oracle)
    overall = profile.w_comfort * c + profile.w_actuator * a + profile.w_energy * e
    return DimensionScores(comfort=c, actuator=a, energy=e, overall=overall)


# --- The reference as a bound ---

#: How far a candidate may come out ahead of the reference in a comfort
#: component before the reference counts as beaten. The reference plans on
#: two-minute blocks, so it can miss the optimum by a little: discomfort in
#: K averaged over the scored phase (at least
#: :data:`_DISCOMFORT_MIN_DURATION_H`, as the score averages it), overshoot
#: in K and settling in minutes. DESIGN.md §3 gives the counts.
REFERENCE_TOLERANCE_DISCOMFORT_K = 0.005
REFERENCE_TOLERANCE_OVERSHOOT_K = 0.05
REFERENCE_TOLERANCE_SETTLING_MIN = 2.0


def beaten_components(metrics: MetricValues, reference: MetricValues) -> list[str]:
    """Return the comfort components in which a run beats the reference.

    Parameters
    ----------
    metrics : MetricValues
        A candidate's metrics.
    reference : MetricValues
        The reference metrics of the same scenario in the same room.

    Returns
    -------
    list[str]
        ``discomfort``, ``overshoot`` or ``settling`` for each component in
        which the candidate is ahead by more than its tolerance; settling
        only where the scenario scores it.
    """
    beaten: list[str] = []
    duration_h = max(metrics.transient_duration_h, _DISCOMFORT_MIN_DURATION_H)
    ahead_K = (reference.discomfort_K_h - metrics.discomfort_K_h) / duration_h
    if ahead_K > REFERENCE_TOLERANCE_DISCOMFORT_K:
        beaten.append("discomfort")
    if (
        reference.max_overshoot_K - metrics.max_overshoot_K
        > REFERENCE_TOLERANCE_OVERSHOOT_K
    ):
        beaten.append("overshoot")
    if reference.settling_scored and not math.isinf(reference.settling_time_min):
        settling = metrics.settling_time_min
        if math.isinf(settling):
            settling = metrics.settling_window_min
        if reference.settling_time_min - settling > REFERENCE_TOLERANCE_SETTLING_MIN:
            beaten.append("settling")
    return beaten
