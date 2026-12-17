"""Tests for the weighted scoring system."""

from __future__ import annotations

from dataclasses import replace
import math

import pytest

from custom_components.better_thermostat.core.watchdog import CONTROL_TICK_S
from tests.benchmark.metrics import MetricValues, TimeSeries, compute_metrics
from tests.benchmark.plant import PlantParams
from tests.benchmark.scoring import (
    ACTUATOR_CEILING_PCT_PER_DAY,
    ACTUATOR_FAILURE_RATIO,
    ACTUATOR_FLOOR_PCT_PER_DAY,
    ENERGY_FAILURE_K,
    MAX_REFERENCE_STARTS_PER_DAY,
    MOTOR_START_COST_PCT,
    PROFILES,
    SETTLING_FAILURE_K,
    UserProfile,
    actuator_cost_per_day,
    actuator_score,
    actuator_yardstick_per_day,
    beaten_components,
    comfort_score,
    compute_scores,
    energy_score,
    reference_settling_is_scored,
    settling_penalty,
    valve_travel_per_day,
)


def _zero_metrics(**overrides) -> MetricValues:
    base = MetricValues(
        max_overshoot_K=0.0,
        max_undershoot_K=0.0,
        settling_time_min=10.0,
        steady_state_error_K=0.0,
        rmse_tracking_K=0.0,
        valve_cycle_count=0,
        integral_valve_percent_minutes=1000.0,
        delivered_heat_K=1.0,
        heat_per_kelvin_K=1.0,
        total_valve_travel_percent=100.0,
        motor_start_count=0.0,
        motor_starts_per_day=0.0,
        radio_write_count=0,
        radio_writes_per_day=0.0,
        time_above_setpoint_K_h=0.0,
        time_below_setpoint_K_h=0.0,
        valve_sweet_spot_residency_percent=0.0,
        settling_scored=True,
        settling_window_min=8.0 * 60.0,
        settling_error_K_h=0.0,
        held_offset_K=0.0,
        discomfort_K_h=0.0,
        transient_duration_h=8.0,
        # A day, so travel in these tests reads as travel per day.
        run_duration_h=24.0,
    )
    return replace(base, **overrides)


# ---------- Profile invariants ----------


def test_profiles_weights_sum_to_one():
    """Every UserProfile's weights sum to 1.0 (constructor invariant)."""
    for p in PROFILES.values():
        assert math.isclose(p.w_comfort + p.w_actuator + p.w_energy, 1.0, abs_tol=1e-6)


def test_profile_rejects_invalid_weights():
    """Constructor refuses weights that don't sum to 1."""
    with pytest.raises(ValueError):
        UserProfile("bad", 0.5, 0.5, 0.5)


def test_profile_rejects_out_of_range_weights():
    """Weights summing to 1 but outside [0, 1] are rejected (no inverted priorities)."""
    with pytest.raises(ValueError):
        UserProfile("neg", 1.2, -0.1, -0.1)
    with pytest.raises(ValueError):
        UserProfile("over", 1.5, 0.5, -1.0)


# ---------- Comfort score ----------


def test_comfort_score_matches_oracle_returns_one():
    """A controller matching the oracle exactly scores 1.0 on comfort."""
    oracle = _zero_metrics()
    candidate = _zero_metrics()
    assert comfort_score(candidate, oracle) == pytest.approx(1.0)


def test_comfort_score_overshoot_penalty():
    """Extra overshoot drops the comfort score proportionally."""
    oracle = _zero_metrics()
    candidate = _zero_metrics(max_overshoot_K=1.0)
    # 1 K excess overshoot → comfort drops by 0.25 (weight in comfort)
    assert comfort_score(candidate, oracle) == pytest.approx(0.75, abs=0.01)


#: The lateness weight integrates to half the 8 h window of ``_zero_metrics``.
_SETTLING_WEIGHT_H = 4.0


def test_a_deviation_that_lingers_at_the_failure_costs_the_settling_weight():
    """A late-weighted mean of 0.5 K beyond the reference costs the full 0.25."""
    oracle = _zero_metrics()
    candidate = _zero_metrics(
        settling_time_min=math.inf,
        settling_error_K_h=SETTLING_FAILURE_K * _SETTLING_WEIGHT_H,
    )
    assert comfort_score(candidate, oracle) == pytest.approx(0.75)


def test_a_run_that_never_settles_still_shows_how_far_off_it_stays():
    """Two runs outside the band to the window's end score by how far they stay out."""
    oracle = _zero_metrics()
    near = _zero_metrics(settling_time_min=math.inf, settling_error_K_h=0.05 * 4.0)
    far = _zero_metrics(settling_time_min=math.inf, settling_error_K_h=0.2 * 4.0)
    assert 1.0 > comfort_score(near, oracle) > comfort_score(far, oracle) > 0.75


def test_no_settling_penalty_without_an_oracle_settling():
    oracle = _zero_metrics(settling_time_min=math.inf)
    candidate = _zero_metrics(settling_time_min=math.inf)
    assert comfort_score(candidate, oracle) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("reference_settling", "scored"),
    [(60.0, True), (240.0, True), (241.0, False), (math.inf, False)],
)
def test_settling_is_scored_where_the_reference_settles_in_half_the_window(
    reference_settling: float, scored: bool
) -> None:
    """Settling counts only where the window shows a candidate twice as slow as the reference."""
    oracle = _zero_metrics(
        settling_time_min=reference_settling, settling_window_min=480.0
    )
    assert reference_settling_is_scored(oracle) is scored
    late = _zero_metrics(
        settling_time_min=math.inf,
        settling_window_min=480.0,
        settling_error_K_h=1.0,
        max_overshoot_K=0.6,
    )
    expected = 1.0 - 0.25 * 0.6 / 0.75 if not scored else None
    if expected is not None:
        assert comfort_score(late, oracle) == pytest.approx(expected)
    else:
        assert comfort_score(late, oracle) < 1.0 - 0.25 * 0.6


def test_a_reference_that_never_settles_gives_no_settling_credit() -> None:
    """Without a reference settling the other components carry the whole score."""
    oracle = _zero_metrics(settling_time_min=math.inf)
    overshooting = _zero_metrics(settling_time_min=math.inf, max_overshoot_K=1.0)
    assert comfort_score(overshooting, oracle) == pytest.approx(1.0 - 0.25 / 0.75)


def test_comfort_score_discomfort_penalty():
    """Excess discomfort costs its share of the 0.5 weight."""
    oracle = _zero_metrics(discomfort_K_h=0.5)
    # 2 K·h beyond the oracle over 8 h = 0.25 K mean, half the 0.5 K
    # failure threshold → penalty 0.25.
    candidate = _zero_metrics(discomfort_K_h=2.5)
    assert comfort_score(candidate, oracle) == pytest.approx(0.75)


def test_comfort_score_discomfort_averages_over_at_least_four_hours():
    """A short run is averaged over four hours, so a brief event still weighs."""
    oracle = _zero_metrics(transient_duration_h=1.0)
    candidate = _zero_metrics(discomfort_K_h=1.0, transient_duration_h=1.0)
    # 1 K·h over 4 h = 0.25 K → penalty 0.5 · 0.5.
    assert comfort_score(candidate, oracle) == pytest.approx(0.75)


def test_comfort_score_less_discomfort_than_oracle_scores_one():
    oracle = _zero_metrics(discomfort_K_h=1.0)
    candidate = _zero_metrics(discomfort_K_h=0.2)
    assert comfort_score(candidate, oracle) == pytest.approx(1.0)


def test_comfort_score_clamps_to_zero():
    """Catastrophic comfort fails (discomfort + overshoot + settling) clamp at 0."""
    oracle = _zero_metrics()
    candidate = _zero_metrics(
        max_overshoot_K=10.0,
        settling_time_min=math.inf,
        settling_error_K_h=40.0,
        discomfort_K_h=40.0,
    )
    assert comfort_score(candidate, oracle) == pytest.approx(0.0)


# ---------- Actuator score ----------


def test_actuator_score_matches_oracle_returns_one():
    """Matching the oracle's travel scores 1.0."""
    oracle = _zero_metrics(total_valve_travel_percent=500.0)
    candidate = _zero_metrics(total_valve_travel_percent=500.0)
    assert actuator_score(candidate, oracle) == pytest.approx(1.0)


def test_actuator_score_reaches_zero_at_the_failure_ratio():
    """The offset cost at the failure ratio times the yardstick's scores 0."""
    oracle = _zero_metrics(total_valve_travel_percent=500.0)
    floor = ACTUATOR_FLOOR_PCT_PER_DAY
    failing = ACTUATOR_FAILURE_RATIO * (500.0 + floor) - floor
    assert actuator_score(
        _zero_metrics(total_valve_travel_percent=failing), oracle
    ) == pytest.approx(0.0, abs=1e-12)
    assert (
        actuator_score(_zero_metrics(total_valve_travel_percent=0.9 * failing), oracle)
        > 0.0
    )


def test_actuator_score_falls_with_the_logarithm_of_the_cost_ratio():
    """Each doubling of the offset cost costs the same share of the score."""
    oracle = _zero_metrics(total_valve_travel_percent=300.0)
    floor = ACTUATOR_FLOOR_PCT_PER_DAY
    step = math.log(2.0) / math.log(ACTUATOR_FAILURE_RATIO)
    for doublings in (1, 2, 3, 4):
        travel = (2.0**doublings) * (300.0 + floor) - floor
        assert actuator_score(
            _zero_metrics(total_valve_travel_percent=travel), oracle
        ) == pytest.approx(1.0 - doublings * step)


def test_actuator_score_less_travel_than_oracle_scores_one():
    """Using *less* travel than the oracle still caps at 1.0."""
    oracle = _zero_metrics(total_valve_travel_percent=500.0)
    candidate = _zero_metrics(total_valve_travel_percent=100.0)
    assert actuator_score(candidate, oracle) == pytest.approx(1.0)


def test_actuator_score_is_monotone_in_travel_and_starts():
    """A controller that wears the valve more scores lower or equal, by travel or by starts."""
    oracle = _zero_metrics(total_valve_travel_percent=100.0, motor_starts_per_day=50.0)
    by_travel = [
        actuator_score(_zero_metrics(total_valve_travel_percent=t), oracle)
        for t in (0.0, 100.0, 200.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0)
    ]
    by_starts = [
        actuator_score(
            _zero_metrics(total_valve_travel_percent=100.0, motor_starts_per_day=n),
            oracle,
        )
        for n in (0.0, 50.0, 100.0, 400.0, 1000.0, 3000.0)
    ]
    assert by_travel == sorted(by_travel, reverse=True)
    assert by_starts == sorted(by_starts, reverse=True)


def test_actuator_score_does_not_saturate_at_the_travel_of_pid_and_mpc():
    """Halving 2000 % a day is visible; the score is not 0 up to 5000 % a day."""
    oracle = _zero_metrics(total_valve_travel_percent=60.0, motor_starts_per_day=30.0)
    scores = {
        travel: actuator_score(_zero_metrics(total_valve_travel_percent=travel), oracle)
        for travel in (1000.0, 2000.0, 5000.0)
    }
    assert scores[1000.0] - scores[2000.0] > 0.15
    assert scores[5000.0] > 0.0


def test_a_motor_start_costs_its_travel():
    """A start weighs as much as MOTOR_START_COST_PCT of travel."""
    oracle = _zero_metrics(total_valve_travel_percent=100.0)
    starts = _zero_metrics(total_valve_travel_percent=100.0, motor_starts_per_day=200.0)
    travel = _zero_metrics(
        total_valve_travel_percent=100.0 + 200.0 * MOTOR_START_COST_PCT
    )
    assert actuator_cost_per_day(starts) == pytest.approx(
        100.0 + 200.0 * MOTOR_START_COST_PCT
    )
    assert actuator_score(starts, oracle) == pytest.approx(
        actuator_score(travel, oracle)
    )
    assert actuator_score(starts, oracle) < 1.0


@pytest.mark.parametrize(
    ("travel", "starts"), [(0.0, 0.0), (40.0, 30.0), (900.0, 280.0)]
)
def test_the_oracle_scores_one_against_itself(travel: float, starts: float):
    """Below the ceiling and the start cap the reference's own run scores 1.0."""
    oracle = _zero_metrics(
        total_valve_travel_percent=travel, motor_starts_per_day=starts
    )
    assert actuator_score(oracle, oracle) == 1.0


def test_the_reference_starts_count_at_most_once_per_control_tick():
    """A reference that moves at every step of its plan grants no more starts."""
    busy = _zero_metrics(total_valve_travel_percent=50.0, motor_starts_per_day=2880.0)
    capped = _zero_metrics(
        total_valve_travel_percent=50.0,
        motor_starts_per_day=MAX_REFERENCE_STARTS_PER_DAY,
    )
    assert actuator_yardstick_per_day(busy) == pytest.approx(
        actuator_yardstick_per_day(capped)
    )
    assert actuator_score(busy, busy) < 1.0


def test_actuator_score_is_continuous_as_oracle_travel_approaches_zero():
    """Oracle travel just above and just below 1 % gives the same score."""
    candidate = _zero_metrics(total_valve_travel_percent=36.0)
    below = actuator_score(candidate, _zero_metrics(total_valve_travel_percent=0.9))
    above = actuator_score(candidate, _zero_metrics(total_valve_travel_percent=1.3))
    assert below == pytest.approx(above, abs=0.01)
    assert above > 0.9


def test_actuator_score_against_an_idle_oracle_is_scored_from_the_floor():
    """An idle oracle lets a candidate spend the floor's multiples before 0."""
    idle = _zero_metrics(total_valve_travel_percent=0.0)
    floor = ACTUATOR_FLOOR_PCT_PER_DAY
    assert actuator_score(
        _zero_metrics(total_valve_travel_percent=floor), idle
    ) == pytest.approx(1.0 - math.log(2.0) / math.log(ACTUATOR_FAILURE_RATIO))
    assert actuator_score(
        _zero_metrics(total_valve_travel_percent=(ACTUATOR_FAILURE_RATIO - 1) * floor),
        idle,
    ) == pytest.approx(0.0, abs=1e-12)


def test_actuator_score_takes_travel_per_day() -> None:
    """Twice the travel over twice the time is the same travel per day."""
    oracle = _zero_metrics(total_valve_travel_percent=50.0)
    candidate = _zero_metrics(total_valve_travel_percent=300.0)
    longer = {"run_duration_h": 48.0}
    assert valve_travel_per_day(replace(candidate, **longer)) == pytest.approx(150.0)
    assert actuator_score(
        replace(candidate, total_valve_travel_percent=600.0, **longer),
        replace(oracle, total_valve_travel_percent=100.0, **longer),
    ) == pytest.approx(actuator_score(candidate, oracle))


def test_a_run_without_duration_moved_nothing() -> None:
    """A single sample spans no time and gives no travel per day."""
    assert valve_travel_per_day(_zero_metrics(run_duration_h=0.0)) == 0.0


def _days_of_service(days: int, valve_per_hour: list[float]) -> MetricValues:
    """Return the metrics of ``days`` identical days of a valve pattern."""
    step_s = 300.0
    samples = int(days * 86400 / step_s) + 1
    t_s = [i * step_s for i in range(samples)]
    valve = [valve_per_hour[int(t // 3600) % len(valve_per_hour)] for t in t_s]
    series = TimeSeries(
        t_s=t_s,
        T_room=[21.0] * samples,
        T_setpoint=[21.0] * samples,
        valve_percent=valve,
        heat_to_room_K_per_min=[0.01] * samples,
    )
    return compute_metrics(series, 0.0)


@pytest.mark.parametrize("candidate_moves", [4.0, 12.0])
def test_actuator_score_does_not_depend_on_the_run_length(
    candidate_moves: float,
) -> None:
    """The same daily valve behaviour scores the same over one day and five."""
    oracle_day = [20.0] * 6 + [40.0] * 12 + [20.0] * 6
    candidate_day = [20.0 + candidate_moves * (h % 2) for h in range(24)]
    one_day = actuator_score(
        _days_of_service(1, candidate_day), _days_of_service(1, oracle_day)
    )
    five_days = actuator_score(
        _days_of_service(5, candidate_day), _days_of_service(5, oracle_day)
    )
    assert 0.0 < five_days < 1.0
    assert five_days == pytest.approx(one_day, abs=0.01)


# ---------- Energy score ----------


def test_energy_score_matches_oracle_returns_one():
    """Matching the oracle's delivered heat scores 1.0."""
    oracle = _zero_metrics(delivered_heat_K=5.0)
    candidate = _zero_metrics(delivered_heat_K=5.0)
    assert energy_score(candidate, oracle) == pytest.approx(1.0)


def test_energy_score_fails_at_the_heat_of_a_room_held_half_a_kelvin_warm():
    """Heat beyond the oracle's fails at what holds the room 0.5 K warmer."""
    oracle = _zero_metrics(delivered_heat_K=5.0, heat_per_kelvin_K=0.3)
    failing = _zero_metrics(delivered_heat_K=5.0 + ENERGY_FAILURE_K * 0.3)
    assert energy_score(failing, oracle) == pytest.approx(0.0)
    assert energy_score(_zero_metrics(delivered_heat_K=10.0), oracle) == 0.0


def test_energy_score_leaves_underheating_to_comfort():
    """Heating less than the oracle is a missed setpoint, which comfort scores."""
    oracle = _zero_metrics(delivered_heat_K=5.0)
    for heat in (3.0, 0.0):
        candidate = _zero_metrics(delivered_heat_K=heat)
        assert energy_score(candidate, oracle) == pytest.approx(1.0)


def test_energy_score_charges_excess_heat_proportionally():
    """Each part of the failure heat costs its share, without a step."""
    oracle = _zero_metrics(delivered_heat_K=5.0, heat_per_kelvin_K=4.0)
    scores = [
        energy_score(_zero_metrics(delivered_heat_K=5.0 + excess), oracle)
        for excess in (0.0, 0.01, 0.5, 1.0, 1.5, 2.0)
    ]
    assert scores == pytest.approx([1.0, 0.995, 0.75, 0.5, 0.25, 0.0])


def test_energy_score_needs_the_rooms_loss_rate():
    """A reference measured without the room's loss rate cannot score energy."""
    oracle = _zero_metrics(delivered_heat_K=5.0, heat_per_kelvin_K=0.0)
    with pytest.raises(ValueError, match="heat_per_kelvin_K"):
        energy_score(_zero_metrics(delivered_heat_K=5.0), oracle)


def test_energy_score_ignores_the_commanded_valve_integral():
    """Energy follows the heat the plant delivered, not the valve command."""
    oracle = _zero_metrics(delivered_heat_K=5.0, integral_valve_percent_minutes=5000.0)
    candidate = _zero_metrics(
        delivered_heat_K=5.0, integral_valve_percent_minutes=10000.0
    )
    assert energy_score(candidate, oracle) == pytest.approx(1.0)


# ---------- compute_scores integration ----------


def test_compute_scores_returns_all_dimensions():
    """The aggregate function returns comfort, actuator, energy, overall."""
    oracle = _zero_metrics(total_valve_travel_percent=500.0, delivered_heat_K=5.0)
    candidate = _zero_metrics(
        max_overshoot_K=0.5, total_valve_travel_percent=750.0, delivered_heat_K=5.5
    )
    profile = PROFILES["balanced"]
    s = compute_scores(candidate, oracle, profile)
    assert 0.0 <= s.comfort <= 1.0
    assert 0.0 <= s.actuator <= 1.0
    assert 0.0 <= s.energy <= 1.0
    assert 0.0 <= s.overall <= 1.0


def test_overall_score_respects_profile_weights():
    """Same dimension scores under different profiles give different overalls."""
    oracle = _zero_metrics(total_valve_travel_percent=500.0)
    # Candidate: perfect comfort, terrible actuator
    candidate = _zero_metrics(total_valve_travel_percent=2500.0)
    score_balanced = compute_scores(candidate, oracle, PROFILES["balanced"]).overall
    score_comfort_first = compute_scores(
        candidate, oracle, PROFILES["comfort_first"]
    ).overall
    score_longevity_first = compute_scores(
        candidate, oracle, PROFILES["longevity_first"]
    ).overall
    # comfort_first should rate this candidate higher (good comfort dominates),
    # longevity_first should rate it lower (bad actuator dominates).
    assert score_comfort_first > score_balanced > score_longevity_first


def test_zero_settling_oracle_still_penalises_slow_candidates():
    """An instantly-settled oracle must not mask slow candidate settling."""
    oracle = _zero_metrics(settling_time_min=0.0)
    slow = _zero_metrics(settling_time_min=10.0, settling_error_K_h=0.01)
    instant = _zero_metrics(settling_time_min=0.0)
    assert comfort_score(slow, oracle) < comfort_score(instant, oracle)


@pytest.mark.parametrize("reference", [0.0, 0.1, 1.0])
def test_settling_is_scored_on_a_continuous_scale(reference: float) -> None:
    """Every bit of late deviation costs a little more, up to the failure."""
    oracle = _zero_metrics(settling_error_K_h=reference)
    scale = SETTLING_FAILURE_K * _SETTLING_WEIGHT_H
    penalties = [
        settling_penalty(_zero_metrics(settling_error_K_h=reference + excess), oracle)
        for excess in (0.0, 0.01, 0.1, 0.5 * scale, scale, 2.0 * scale)
    ]
    assert penalties == pytest.approx([0.0, 0.01 / scale, 0.1 / scale, 0.5, 1.0, 1.0])


def test_a_scenario_without_a_transient_scores_no_settling() -> None:
    """Discomfort and overshoot share the comfort score 2:1 there."""
    oracle = _zero_metrics(settling_time_min=0.0, settling_scored=False)
    never = _zero_metrics(settling_time_min=math.inf, settling_scored=False)
    assert comfort_score(never, oracle) == 1.0
    overshoot = _zero_metrics(max_overshoot_K=0.6, settling_scored=False)
    assert comfort_score(overshoot, oracle) == pytest.approx(1.0 - 0.6 / 3.0)
    discomfort = _zero_metrics(discomfort_K_h=0.5 * 8.0 * 0.3, settling_scored=False)
    assert comfort_score(discomfort, oracle) == pytest.approx(1.0 - 0.3 * 2.0 / 3.0)


@pytest.mark.parametrize("reference_per_day", [1500.0, 8000.0])
def test_a_busy_reference_does_not_make_valve_travel_free(
    reference_per_day: float,
) -> None:
    """Above the ceiling the yardstick is the ceiling, whatever the reference travels."""
    oracle = _zero_metrics(total_valve_travel_percent=reference_per_day)
    at_ceiling = _zero_metrics(total_valve_travel_percent=ACTUATOR_CEILING_PCT_PER_DAY)
    double = _zero_metrics(
        total_valve_travel_percent=2.0 * ACTUATOR_CEILING_PCT_PER_DAY
        + ACTUATOR_FLOOR_PCT_PER_DAY
    )
    assert actuator_score(at_ceiling, oracle) == 1.0
    assert actuator_score(double, oracle) == pytest.approx(
        1.0 - math.log(2.0) / math.log(ACTUATOR_FAILURE_RATIO)
    )


def _held_room(T_room: float, loss_rate_per_min: float) -> MetricValues:
    """Return a day of a room held at ``T_room`` at 5 °C outdoor, heated as it loses."""
    samples = 24 * 60 + 1
    series = TimeSeries(
        t_s=[60.0 * i for i in range(samples)],
        T_room=[T_room] * samples,
        T_setpoint=[21.0] * samples,
        valve_percent=[30.0] * samples,
        heat_to_room_K_per_min=[loss_rate_per_min * (T_room - 5.0)] * samples,
    )
    room = PlantParams(tau_room_min=1.0 / loss_rate_per_min, tau_wall_min=0.0)
    return compute_metrics(series, 0.0, losses=room)


@pytest.mark.parametrize("cold_K", [0.1, 0.3, 1.0, 3.0])
def test_underheating_buys_no_energy_score(cold_K: float) -> None:
    """A room held cold saves heat, but scores no more energy and less overall."""
    rate = 1.0 / 600.0
    tracking = _held_room(21.0, rate)
    cold = _held_room(21.0 - cold_K, rate)
    warm = _held_room(21.0 + 0.25, rate)
    profile = PROFILES["balanced"]

    held = compute_scores(tracking, tracking, profile)
    under = compute_scores(cold, tracking, profile)
    over = compute_scores(warm, tracking, profile)

    assert cold.delivered_heat_K < tracking.delivered_heat_K
    assert under.energy == held.energy == 1.0
    assert under.overall <= held.overall
    if cold_K > 0.2:
        assert under.comfort < held.comfort
        assert under.overall < held.overall
    # A quarter kelvin too warm for a day, against the heat that warms the
    # air half a kelvin and holds it there for the day.
    wasted = rate * 0.25 * 24 * 60
    failure = ENERGY_FAILURE_K * (1.0 + rate * 24 * 60)
    assert over.energy == pytest.approx(1.0 - wasted / failure)


@pytest.mark.parametrize(
    ("reference_settling", "beaten"),
    [(240.0, ["settling"]), (241.0, []), (math.inf, [])],
)
def test_a_run_beats_the_reference_on_settling_only_where_settling_is_scored(
    reference_settling: float, beaten: list[str]
) -> None:
    """Ahead on the settling deviation counts only where the reference settles in half the window."""
    reference = _zero_metrics(
        settling_time_min=reference_settling,
        settling_window_min=480.0,
        settling_error_K_h=1.0,
    )
    ahead = _zero_metrics(settling_window_min=480.0, settling_error_K_h=0.0)
    assert beaten_components(ahead, reference) == beaten


def test_the_reference_start_cap_matches_the_integrations_control_tick():
    """The cap on the reference's starts is one per control tick of the integration.

    The cap is a constant of its own, so a change of the tick changes no
    score until the cap follows it.
    """
    assert MAX_REFERENCE_STARTS_PER_DAY == pytest.approx(86400.0 / CONTROL_TICK_S), (
        "CONTROL_TICK_S changed: update MAX_REFERENCE_STARTS_PER_DAY and "
        "re-measure the documented scores"
    )
