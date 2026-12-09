"""The plants a scenario pins keep the median measured room and their intent.

Each pinned plant takes its room and wall from ``PROFILE_MEASURED_P50`` and
assumes only its emitter or heat source. These tests hold each one to the
emitter it stands for and to the steady state its comment promises, so a
plant cannot fall back to the plain panel radiator unnoticed.
"""

from __future__ import annotations

import pytest

from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.plant import (
    PROFILE_BOILER_LIMITED,
    PROFILE_COLD_CLIMATE,
    PROFILE_HEAT_PUMP_CURVE,
    PROFILE_MEASURED_P50,
    PROFILE_PIPE_DELAY,
    PROFILE_UNDERFLOOR,
    PlantParams,
)
from tests.benchmark.runner import (
    MEASURED_ROOMS,
    PLANT_PROFILES,
    _plant_time_scale,
    run_duration_s,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, runs_in_every_room

_PINNED = {
    "underfloor": PROFILE_UNDERFLOOR,
    "cold_climate": PROFILE_COLD_CLIMATE,
    "boiler_limited": PROFILE_BOILER_LIMITED,
    "heat_pump_curve": PROFILE_HEAT_PUMP_CURVE,
    "pipe_delay": PROFILE_PIPE_DELAY,
}

_WEATHER_WEEKS = (
    "S37_winter_week_humid_continental",
    "S38_winter_week_semi_arid",
    "S39_heat_pump_heating_curve",
    "S40_heat_pump_hot_water",
)


def _valve_to_hold(
    plant: PlantParams,
    setpoint: float,
    outdoor: float,
    flow_temperature: float | None = None,
) -> float:
    return IdealOracleAdapter(plant_params=plant).steady_state_valve_percent(
        setpoint, outdoor, flow_temperature
    )


@pytest.mark.parametrize("name", sorted(_PINNED))
def test_a_pinned_plant_keeps_the_median_room_and_wall(name: str) -> None:
    plant = _PINNED[name]
    assert plant.tau_room_min == PROFILE_MEASURED_P50.tau_room_min
    assert plant.tau_wall_min == PROFILE_MEASURED_P50.tau_wall_min
    assert plant.r_room_wall == PROFILE_MEASURED_P50.r_room_wall


def test_underfloor_keeps_its_slow_low_temperature_emitter() -> None:
    assert PROFILE_UNDERFLOOR.tau_rad_min == 60.0
    assert PROFILE_UNDERFLOOR.gain_heater == 2.5
    assert PROFILE_UNDERFLOOR.T_water == 45.0
    assert PROFILE_UNDERFLOOR.coupling_rad_room == pytest.approx(
        0.8 * PROFILE_MEASURED_P50.coupling_rad_room
    )
    assert PLANT_PROFILES["underfloor"] is PROFILE_UNDERFLOOR


def test_the_cold_climate_radiator_is_sized_for_minus_15() -> None:
    """About 41 % valve holds 21 °C at -15 °C, where the median room needs 86 %."""
    assert _valve_to_hold(PROFILE_COLD_CLIMATE, 21.0, -15.0) == pytest.approx(
        41.0, abs=2.0
    )
    assert _valve_to_hold(PROFILE_MEASURED_P50, 21.0, -15.0) == pytest.approx(
        86.0, abs=2.0
    )


def test_the_heat_pump_radiator_is_sized_for_low_flow() -> None:
    """40 °C flow holds 21 °C at -10 °C with the valve about 36 % open."""
    assert _valve_to_hold(PROFILE_HEAT_PUMP_CURVE, 21.0, -10.0, 40.0) == pytest.approx(
        36.0, abs=2.0
    )


def test_the_boiler_limited_supply_runs_at_42() -> None:
    assert PROFILE_BOILER_LIMITED.T_water == 42.0
    assert PROFILE_BOILER_LIMITED.coupling_rad_room == (
        PROFILE_MEASURED_P50.coupling_rad_room
    )


def test_the_pipe_delay_plant_delays_the_valve_by_two_minutes() -> None:
    assert PROFILE_PIPE_DELAY.valve_command_delay_s == 120.0


@pytest.mark.parametrize("name", _WEATHER_WEEKS)
def test_a_weather_week_is_scored_over_its_seven_days(name: str) -> None:
    """The run ends with the weather record, however slow the plant."""
    scenario = ALL_SCENARIOS[name]
    assert _plant_time_scale(scenario.plant) > 1.0
    for plant in (scenario.plant, *(PLANT_PROFILES[r] for r in MEASURED_ROOMS)):
        assert run_duration_s(scenario, plant) == 7 * 24 * 3600


def test_a_settling_scenario_stretches_in_a_slower_room() -> None:
    scenario = ALL_SCENARIOS["S01_setpoint_step_small"]
    assert runs_in_every_room(scenario)
    nominal_s = scenario.duration_minutes * 60.0
    for room in MEASURED_ROOMS:
        plant = PLANT_PROFILES[room]
        assert run_duration_s(scenario, plant) == pytest.approx(
            nominal_s * _plant_time_scale(plant)
        )
