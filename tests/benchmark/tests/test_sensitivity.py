"""Tests for the plant-profile override in the runner."""

from __future__ import annotations

import pytest

from tests.benchmark.adapters.oracle import IdealOracleAdapter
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


@pytest.mark.slow
def test_plant_override_changes_dynamics():
    """Two plant overrides yield measurably different valve usage.

    Uses ``integral_valve_percent_minutes`` as a proxy.
    """
    median = run_scenario(
        IdealOracleAdapter(PROFILE_MEASURED_P50),
        S01_SETPOINT_STEP_SMALL,
        plant_params=PROFILE_MEASURED_P50,
    )
    weak_radiator = run_scenario(
        IdealOracleAdapter(PROFILE_MEASURED_P70),
        S01_SETPOINT_STEP_SMALL,
        plant_params=PROFILE_MEASURED_P70,
    )
    # The p70 room's radiator is coupled more weakly to a room that loses
    # about as much, so it needs the valve open wider for longer.
    assert (
        weak_radiator.metrics.integral_valve_percent_minutes
        > median.metrics.integral_valve_percent_minutes
    ), "The p70 room should require more valve time than the median room"


def test_run_scenario_with_explicit_plant_override():
    """Passing an explicit ``plant_params`` runs without error and produces metrics."""
    result = run_scenario(
        IdealOracleAdapter(PROFILE_MEASURED_P10),
        S01_SETPOINT_STEP_SMALL,
        plant_params=PROFILE_MEASURED_P10,
    )
    assert result.scenario == S01_SETPOINT_STEP_SMALL.name
    # The oracle, which knows the plant, should not overshoot in S01.
    assert result.metrics.max_overshoot_K < 0.5
