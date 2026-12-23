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
  is the deviation beyond the band in the settling window weighted by how
  late in the window it lies (``MetricValues.settling_error_K_h``); it
  saturates at 0.5 K beyond the reference's, averaged with that weight
  over the window. Only a scenario whose scored phase opens with a move of
  the setpoint scores settling, and only in a room where the reference
  settles within half the settling window
  (:func:`reference_settling_is_scored`); elsewhere discomfort and
  overshoot share the comfort score in the ratio 2:1. A single saturated
  component costs its weight; comfort reaches 0 only when all its
  components saturate
* Actuator: valve travel plus a fixed travel per motor start, per day of
  the run, against the reference's, both offset by a small floor per day;
  the score falls with the logarithm of the ratio of the offset costs and
  reaches 0 where it is 30. Above a ceiling per day the reference's travel
  counts as the ceiling, and its starts count at most once per control
  tick, so a reference that moves the valve a lot does not make valve
  travel free
* Energy: heat delivered to the room beyond the reference's, against the
  heat that would warm the room 0.5 K above its held state and hold it
  there over the run, the wall's charge included
  (``MetricValues.heat_per_kelvin_K``): that much extra heat scores 0.
  Heating less earns no extra credit: where it misses the setpoint,
  comfort counts that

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


def reference_settling_is_scored(reference: MetricValues) -> bool:
    """Return whether settling is scored against ``reference``.

    It is where the scenario scores settling and the reference settles
    within half its settling window. Where even the reference is still
    outside the band in the window's second half, the late deviation is
    the radiator's shortfall, which every candidate shares, and scoring it
    would hand every candidate settling credit for the room's physics.
    """
    return (
        reference.settling_scored
        and not math.isinf(reference.settling_time_min)
        and 2.0 * reference.settling_time_min <= reference.settling_window_min
    )


#: Mean deviation beyond the comfort band, in excess of the oracle's, at
#: which the discomfort component saturates; and the shortest phase it is
#: averaged over, so a brief event in a short run still weighs.
_DISCOMFORT_FAILURE_K = 0.5
_DISCOMFORT_MIN_DURATION_H = 4.0

#: Mean deviation beyond the band, weighted by lateness in the settling
#: window and in excess of the reference's, at which the settling
#: component saturates: the discomfort component's threshold.
SETTLING_FAILURE_K = _DISCOMFORT_FAILURE_K


def _settling_weight_h(window_min: float) -> float:
    """Return the integral of the lateness weight over a settling window, in h.

    The weight grows from 0 as the window opens to 1 as it closes, so it
    integrates to half the window.
    """
    return window_min / 60.0 / 2.0


def settling_penalty(metrics: MetricValues, reference: MetricValues) -> float:
    """Return the settling component's penalty in 0..1.

    The candidate's lateness-weighted deviation beyond the band
    (``settling_error_K_h``) in excess of the reference's, as a mean over
    the window under that weight, against :data:`SETTLING_FAILURE_K`. A
    deviation that is still there late in the window costs most; one that
    closes right after the setpoint moves costs almost nothing here, and
    discomfort counts it.
    """
    weight_h = _settling_weight_h(reference.settling_window_min)
    if weight_h <= 0.0:
        return 0.0
    excess = max(0.0, metrics.settling_error_K_h - reference.settling_error_K_h)
    return _clamp_01(excess / (SETTLING_FAILURE_K * weight_h))


def comfort_score(metrics: MetricValues, oracle: MetricValues) -> float:
    """Score comfort across discomfort, overshoot and settling.

    Weights inside comfort: 0.5 discomfort, 0.25 overshoot, 0.25 settling,
    or 2/3 discomfort and 1/3 overshoot where settling is not scored
    against the reference (:func:`reference_settling_is_scored`). Failure
    thresholds: 0.5 K mean excess discomfort, +1 K overshoot, 0.5 K mean
    excess lateness-weighted deviation in the settling window
    (:func:`settling_penalty`).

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

    if not reference_settling_is_scored(oracle):
        return 1.0 - (0.5 * discomfort_pen + 0.25 * overshoot_pen) / 0.75
    settling_pen = settling_penalty(metrics, oracle)
    penalty = 0.5 * discomfort_pen + 0.25 * overshoot_pen + 0.25 * settling_pen
    return 1.0 - penalty


#: What one motor start costs, in percent of valve travel: the motor's
#: inrush, the gear's backlash taken up and the position or end-stop check
#: run about 0.5–1 s of motor time on every start, whatever distance
#: follows, and a TRV drive runs its full stroke in 25–40 s, so a start
#: costs about as much as 1.3–4 % of travel. DESIGN.md §6 gives the
#: ranking's sensitivity to it.
MOTOR_START_COST_PCT = 2.0

#: Motor starts per day above which the reference's starts no longer set
#: the yardstick: one per 300 s control tick of Better Thermostat. The
#: reference commands its valve without a cost per command and may move it
#: at every step of its plan; BT reaches the valve once per control cycle.
#: The value is fixed here rather than derived from the integration, so a
#: change of the integration's tick changes no score;
#: ``test_scoring.py`` flags when the two part.
MAX_REFERENCE_STARTS_PER_DAY = 288.0

#: Actuator cost per day (valve travel plus motor starts at
#: :data:`MOTOR_START_COST_PCT`, percent a day) by which every cost is
#: offset before costs are compared, so the score stays continuous as the
#: reference's cost approaches zero: against an idle reference a candidate
#: needs this much a day to lose as much as against a busy one that moves
#: this much. DESIGN.md §6 gives the data behind the value.
ACTUATOR_FLOOR_PCT_PER_DAY = 200.0

#: Valve travel per day above which the reference's travel no longer sets
#: the yardstick: where the run without foresight re-plans at every window
#: or setpoint change it moves the valve thousands of percent a day, and a
#: candidate would move it as much for free. Ten full strokes a day lies
#: above what that run travels in 85 % of the training cells (DESIGN.md §6).
ACTUATOR_CEILING_PCT_PER_DAY = 1000.0

#: The ratio of a candidate's actuator cost to the reference's, each
#: offset by :data:`ACTUATOR_FLOOR_PCT_PER_DAY`, at which the actuator
#: score reaches 0. The score falls with the logarithm of that ratio, so
#: each doubling of the offset cost costs the same share of it, as each
#: doubling of the wear halves the battery's or the gear's life; well
#: above the floor that is close to a doubling of the cost itself. A TRV
#: whose batteries last a heating season of about 210 days at the
#: reference's wear lasts a week at 30 times it, which no user keeps:
#: that is 0. DESIGN.md §6.
ACTUATOR_FAILURE_RATIO = 30.0

_HOURS_PER_DAY = 24.0


def valve_travel_per_day(metrics: MetricValues) -> float:
    """Return the run's valve travel per 24 h, in percent.

    A run of a single sample spans no time and moved nothing; it returns 0.
    """
    if metrics.run_duration_h <= 0.0:
        return 0.0
    return metrics.total_valve_travel_percent * _HOURS_PER_DAY / metrics.run_duration_h


def actuator_cost_per_day(metrics: MetricValues) -> float:
    """Return the run's actuator cost per 24 h, in percent of valve travel.

    Its valve travel plus :data:`MOTOR_START_COST_PCT` for each motor start.
    """
    return (
        valve_travel_per_day(metrics)
        + MOTOR_START_COST_PCT * metrics.motor_starts_per_day
    )


def actuator_yardstick_per_day(reference: MetricValues) -> float:
    """Return the actuator cost per 24 h a candidate is scored against.

    The reference's cost, its travel taken at most at
    :data:`ACTUATOR_CEILING_PCT_PER_DAY` and its motor starts at most at
    :data:`MAX_REFERENCE_STARTS_PER_DAY`.
    """
    return min(
        valve_travel_per_day(reference), ACTUATOR_CEILING_PCT_PER_DAY
    ) + MOTOR_START_COST_PCT * min(
        reference.motor_starts_per_day, MAX_REFERENCE_STARTS_PER_DAY
    )


def actuator_score(metrics: MetricValues, oracle: MetricValues) -> float:
    """Score the actuator cost per day relative to the oracle's.

    The cost is valve travel plus a fixed travel per motor start
    (:func:`actuator_cost_per_day`), each taken per 24 h of the run, so a
    run's length does not change the score of the same daily behaviour.
    The yardstick is the oracle's cost (:func:`actuator_yardstick_per_day`).
    At or below it the score is 1; above it the score falls with the
    logarithm of the ratio of the two, each offset by
    :data:`ACTUATOR_FLOOR_PCT_PER_DAY`, and reaches 0 where that ratio is
    :data:`ACTUATOR_FAILURE_RATIO`. Halving the offset cost gains the
    same share wherever it lies; well above the floor that is close to
    halving the cost itself, so a controller that halves 4000 % a day
    gains almost as much as one that halves 400 %.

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
    cost = actuator_cost_per_day(metrics) + ACTUATOR_FLOOR_PCT_PER_DAY
    yardstick = actuator_yardstick_per_day(oracle) + ACTUATOR_FLOOR_PCT_PER_DAY
    if cost <= yardstick:
        return 1.0
    return _clamp_01(
        1.0 - math.log(cost / yardstick) / math.log(ACTUATOR_FAILURE_RATIO)
    )


#: Room-temperature excess whose heat over the run makes the energy score
#: 0: the discomfort component's threshold, read as warming the room that
#: much too far and holding it there, the wall's charge included. In the
#: runs of several days the heat that holds a room 1 K warmer is a median
#: 4.8–5.5 % of the reference's heat, close to the rule of thumb of 6 % per
#: K; shorter runs also pay for charging the wall (DESIGN.md §6).
ENERGY_FAILURE_K = 0.5


def energy_score(metrics: MetricValues, oracle: MetricValues) -> float:
    """Score heat delivered to the room beyond the oracle's.

    The oracle delivers the heat required to track the setpoint, so heat
    beyond it is waste. It is scored against the heat that would warm the
    room :data:`ENERGY_FAILURE_K` above its held state and hold it there
    over the run, the air, the loss to outdoor and the wall's charge
    (``plant.heat_to_hold_warmer_K``), which scores 0. Less
    heat than the oracle's earns no extra credit. It is usually a missed
    setpoint, which comfort scores, and counting it here as well would
    charge it twice; where the oracle over-heats, as under sun, it is a
    saving this score does not reward.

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

    Raises
    ------
    ValueError
        If the oracle's metrics carry no heat per kelvin, so the run was
        measured without the room's loss rate.
    """
    if oracle.heat_per_kelvin_K <= 0.0:
        raise ValueError(
            "energy_score needs the reference's heat_per_kelvin_K; "
            "pass the room's loss rate to compute_metrics"
        )
    excess = max(0.0, metrics.delivered_heat_K - oracle.delivered_heat_K)
    return _clamp_01(1.0 - excess / (ENERGY_FAILURE_K * oracle.heat_per_kelvin_K))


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
#: in K and settling in K averaged under its lateness weight, as
#: :func:`settling_penalty` averages it. DESIGN.md §3 gives the counts.
REFERENCE_TOLERANCE_DISCOMFORT_K = 0.005
REFERENCE_TOLERANCE_OVERSHOOT_K = 0.05
REFERENCE_TOLERANCE_SETTLING_K = 0.005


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
        only where it is scored against the reference.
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
    weight_h = _settling_weight_h(reference.settling_window_min)
    if reference_settling_is_scored(reference) and weight_h > 0.0:
        ahead_K = (reference.settling_error_K_h - metrics.settling_error_K_h) / weight_h
        if ahead_K > REFERENCE_TOLERANCE_SETTLING_K:
            beaten.append("settling")
    return beaten
