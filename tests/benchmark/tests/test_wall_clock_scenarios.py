"""Every scenario runs on its own clock and starts from a held room.

A scenario lasts the same in every room, so a schedule meets each room at
the same time of day. It starts from the steady state that holds its first
setpoint, so no warm-up of a slow room is scored. A scenario that is about
settling lasts long enough for the oracle to settle in every room.
"""

from __future__ import annotations

from dataclasses import replace
import math

import pytest

from tests.benchmark import runner, schedules
from tests.benchmark.adapters.baselines import LinearPAdapter
from tests.benchmark.adapters.oracle import IdealOracleAdapter
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.metrics import TimeSeries
from tests.benchmark.runner import (
    HOLDING_DAY_S,
    MEASURED_ROOMS,
    _drive_adapter,
    held_room_temperature,
    plant_named,
    run_scenario,
    start_holding,
    starts_holding,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, ScenarioConfig, runs_in_every_room

_RUNS = [
    (name, room)
    for name, scenario in sorted(ALL_SCENARIOS.items())
    for room in (MEASURED_ROOMS if runs_in_every_room(scenario) else (None,))
]

_HOUR_S = 3600.0

#: Scenarios whose length is that of a schedule or a weather record: the
#: run covers the schedule, and settling there is censored at the run's end.
_SCHEDULED = {
    "S14_nightly_setback",
    "S15_daily_cycle",
    "S25_demand_response",
    "S36_user_override",
    "S37_winter_week_humid_continental",
    "S38_winter_week_semi_arid",
    "S39_heat_pump_heating_curve",
    "S40_heat_pump_hot_water",
}

#: The scenario in which the oracle never settles by design: it holds the
#: room where the biased sensor reads the setpoint.
_NO_SETTLING_REFERENCE = {"S17_sensor_bias"}


def _plant(scenario: ScenarioConfig, room: str | None):
    return scenario.plant if room is None else plant_named(room)


def _frozen(scenario: ScenarioConfig) -> ScenarioConfig:
    """Return ``scenario`` with every input held at its value at the start."""

    def _hold(schedule):
        return None if schedule is None else schedules.constant(schedule(0.0))

    return replace(
        scenario,
        setpoint_schedule=schedules.constant(scenario.setpoint_schedule(0.0)),
        outdoor_schedule=schedules.constant(scenario.outdoor_schedule(0.0)),
        solar_intensity_schedule=_hold(scenario.solar_intensity_schedule),
        controller_solar_schedule=_hold(scenario.controller_solar_schedule),
        flow_temperature_schedule=_hold(scenario.flow_temperature_schedule),
        window_open_schedule=None,
        heat_delivery_schedule=None,
        sensor_params=None,
    )


def _first_hour_drift(adapter, scenario: ScenarioConfig, room: str | None) -> float:
    plant = _plant(scenario, room)
    held = _frozen(replace(scenario, plant=plant))
    facade, holding_valve_percent = start_holding(held, plant)
    series = _drive_adapter(
        adapter,
        facade,
        held,
        30.0,
        _HOUR_S,
        handle_controller_restart=False,
        nominal_flow_temperature=plant.T_water,
        holding_valve_percent=holding_valve_percent,
    )
    start = held_room_temperature(held)
    return max(abs(T - start) for T in series.T_room)


@pytest.mark.parametrize(("name", "room"), _RUNS)
def test_no_scenario_duration_depends_on_the_room(
    name: str, room: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[float] = []

    def _record(adapter, facade, scenario, step_s, duration_s, **kwargs):
        seen.append(duration_s)
        return TimeSeries(
            t_s=[0.0, duration_s],
            T_room=[20.0, 20.0],
            T_setpoint=[20.0, 20.0],
            valve_percent=[0.0, 0.0],
            heat_to_room_K_per_min=[0.0, 0.0],
        )

    monkeypatch.setattr(runner, "_drive_adapter", _record)
    scenario = ALL_SCENARIOS[name]
    plant = _plant(scenario, room)
    run_scenario(
        LinearPAdapter(), scenario, plant_params=None if room is None else plant
    )
    # A held start first holds the room for a day, the same in every room.
    assert seen[-1] == scenario.duration_minutes * 60.0
    assert seen[:-1] == ([HOLDING_DAY_S - 30.0] if starts_holding(scenario) else [])


def test_the_oracle_needs_no_day_of_holding(monkeypatch: pytest.MonkeyPatch) -> None:
    """The oracle reads the plant itself, so it starts on the scenario's clock."""
    seen: list[float] = []

    def _record(adapter, facade, scenario, step_s, duration_s, **kwargs):
        seen.append(duration_s)
        return TimeSeries(
            t_s=[0.0, duration_s],
            T_room=[20.0, 20.0],
            T_setpoint=[20.0, 20.0],
            valve_percent=[0.0, 0.0],
            heat_to_room_K_per_min=[0.0, 0.0],
        )

    monkeypatch.setattr(runner, "_drive_adapter", _record)
    scenario = ALL_SCENARIOS["S07_outdoor_step_cold"]
    run_scenario(IdealOracleAdapter(plant_params=scenario.plant), scenario)
    assert seen == [scenario.duration_minutes * 60.0]


@pytest.mark.parametrize(
    ("name", "room"),
    [(name, room) for name, room in _RUNS if starts_holding(ALL_SCENARIOS[name])],
)
def test_the_oracle_holds_the_start_of_every_scenario(
    name: str, room: str | None
) -> None:
    """Left alone, the oracle keeps the starting room within 0.05 K for an hour."""
    scenario = ALL_SCENARIOS[name]
    oracle = IdealOracleAdapter(plant_params=_plant(scenario, room))
    assert _first_hour_drift(oracle, scenario, room) < 0.05


@pytest.mark.parametrize("room", MEASURED_ROOMS)
def test_a_pid_handed_the_holding_valve_starts_without_a_bump(room: str) -> None:
    """The PID starts with the holding valve in its integral and keeps the room."""
    scenario = ALL_SCENARIOS["S07_outdoor_step_cold"]
    assert _first_hour_drift(PidAdapter(), scenario, room) < 0.05


def test_a_cold_start_starts_the_room_held_below_its_setpoint() -> None:
    scenario = ALL_SCENARIOS["S13_cold_start"]
    assert not starts_holding(scenario)
    assert held_room_temperature(scenario) == 15.0
    assert scenario.setpoint_schedule(0.0) == 20.0


def test_every_other_scenario_starts_at_its_first_setpoint() -> None:
    cold = {name for name, s in ALL_SCENARIOS.items() if not starts_holding(s)}
    assert cold == {"S13_cold_start"}


#: Per settling scenario, the split room in which the run without
#: foresight settles slowest, from a sweep of all 40 split rooms. The
#: sweep takes minutes; the test runs these rooms beside the named ones.
_SLOWEST_SPLIT_ROOM = {
    "S01_setpoint_step_small": "ideal_208_bedroom1937",
    "S02_setpoint_step_large": "ideal_227_bedroom2100",
    "S03_frost_to_comfort": "ideal_227_bedroom2100",
    "S04_setpoint_drop": "ideal_208_utility1939",
    "S06_setpoint_during_heating": "ideal_105_bedroom1114",
    "S09_window_open_short": "ideal_145_bedroom1350",
    "S10_window_open_long": "ideal_145_bedroom1350",
    "S13_cold_start": "ideal_227_bedroom2100",
    "S16_vacation": "ideal_227_bedroom2100",
    "S20_valve_deadband": "ideal_208_bedroom1937",
    "S28_indirect_trv_tado": "ideal_105_bedroom1115",
    "S30_frost_drift_recovery": "ideal_227_bedroom2100",
    "S35_sample_jitter": "ideal_208_bedroom1937",
}


@pytest.mark.parametrize(
    ("name", "room"),
    [
        (name, room)
        for name, room in _RUNS
        if name not in _SCHEDULED | _NO_SETTLING_REFERENCE
    ]
    + sorted(_SLOWEST_SPLIT_ROOM.items()),
)
def test_a_settling_scenario_outlasts_the_oracle_settling(
    name: str, room: str | None
) -> None:
    """The scored phase is at least twice the oracle's settling time."""
    scenario = ALL_SCENARIOS[name]
    plant = _plant(scenario, room)
    metrics = run_scenario(
        IdealOracleAdapter(plant_params=plant),
        scenario,
        plant_params=None if room is None else plant,
    ).metrics
    assert not math.isinf(metrics.settling_time_min), f"{name} never settles"
    assert metrics.transient_duration_h * 60.0 >= 2.0 * metrics.settling_time_min
