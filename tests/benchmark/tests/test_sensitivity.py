"""Tests for plant-profile override and stabilisation phase in the runner."""

from __future__ import annotations

from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P70,
)
from tests.benchmark.runner import MEASURED_ROOMS, PLANT_PROFILES, run_scenario
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL


def test_plant_profiles_registry_holds_the_rooms():
    """The CLI plant registry holds the measured rooms and underfloor heating."""
    assert set(PLANT_PROFILES) == {*MEASURED_ROOMS, "underfloor"}


def test_plant_override_changes_dynamics():
    """Two plant overrides yield measurably different valve usage.

    Uses ``integral_valve_percent_minutes`` as a proxy.
    """
    median = run_scenario(
        IdealOracleAdapter(PROFILE_MEASURED_P50),
        S01_SETPOINT_STEP_SMALL,
        plant_params=PROFILE_MEASURED_P50,
        stabilisation_min=30.0,
    )
    weak_radiator = run_scenario(
        IdealOracleAdapter(PROFILE_MEASURED_P70),
        S01_SETPOINT_STEP_SMALL,
        plant_params=PROFILE_MEASURED_P70,
        stabilisation_min=30.0,
    )
    # The p70 room's radiator is coupled more weakly to a room that loses
    # about as much, so it needs the valve open wider for longer.
    assert (
        weak_radiator.metrics.integral_valve_percent_minutes
        > median.metrics.integral_valve_percent_minutes
    ), "The p70 room should require more valve time than the median room"


def test_stabilisation_reduces_initial_undershoot():
    """Stabilisation > 0 reduces the post-step undershoot vs cold-start.

    Cold-start uses ``stabilisation_min == 0``.
    """
    cold = run_scenario(
        IdealOracleAdapter(), S01_SETPOINT_STEP_SMALL, stabilisation_min=0.0
    )
    warm = run_scenario(
        IdealOracleAdapter(), S01_SETPOINT_STEP_SMALL, stabilisation_min=60.0
    )
    assert warm.metrics.max_undershoot_K < cold.metrics.max_undershoot_K + 1e-9
    # And ideally strictly less; allow ties due to discretisation.


def test_run_scenario_with_explicit_plant_override():
    """Passing an explicit ``plant_params`` runs without error and produces metrics."""
    result = run_scenario(
        IdealOracleAdapter(PROFILE_MEASURED_P10),
        S01_SETPOINT_STEP_SMALL,
        plant_params=PROFILE_MEASURED_P10,
        stabilisation_min=30.0,
    )
    assert result.scenario == S01_SETPOINT_STEP_SMALL.name
    # IdealOracle on a well-matched plant should not exhibit overshoot in S01.
    assert result.metrics.max_overshoot_K < 0.5
