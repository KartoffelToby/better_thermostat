"""Every scenario runs on its own clock and starts from a held room.

A scenario lasts the same in every room, so a schedule meets each room at
the same time of day. It starts from a room held at its first setpoint, so
no warm-up of a slow room is scored, and each controller from where it
holds that room. A scenario that scores settling lasts long enough for the
oracle to settle in every room.
"""

from __future__ import annotations

from dataclasses import replace
import math
from typing import override

import pytest

from tests.benchmark import runner, schedules
from tests.benchmark.adapters.base import BenchmarkContext, BenchmarkOutput
from tests.benchmark.adapters.baselines import LinearPAdapter
from tests.benchmark.adapters.oracle import IdealOracleAdapter
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.metrics import TimeSeries
from tests.benchmark.runner import (
    FITTED_PLANTS,
    HOLDING_DAY_S,
    MEASURED_ROOMS,
    _drive_adapter,
    held_room_temperature,
    plant_named,
    run_reference,
    run_scenario,
    start_holding,
    starts_holding,
)
from tests.benchmark.scenarios import (
    ALL_SCENARIOS,
    ScenarioConfig,
    runs_in_every_room,
    scores_settling,
)
from tests.benchmark.scoring import reference_settling_is_scored

_RUNS = [
    (name, room)
    for name, scenario in sorted(ALL_SCENARIOS.items())
    for room in (MEASURED_ROOMS if runs_in_every_room(scenario) else (None,))
]

_HOUR_S = 3600.0

#: The scenarios that score settling: their scored phase opens with a
#: move of the setpoint away from where the room has been held.
_SETTLING = {
    "S01_setpoint_step_small",
    "S02_setpoint_step_large",
    "S03_frost_to_comfort",
    "S04_setpoint_drop",
    "S05_slow_radiator",
    "S06_setpoint_during_heating",
    "S13_cold_start",
    "S14_nightly_setback",
    "S16_vacation",
    "S20_valve_deadband",
    "S23_boiler_limited",
    "S25_demand_response",
    "S27_pipe_fill_after_idle",
    "S28_indirect_trv_tado",
    "S30_frost_drift_recovery",
    "S33_ufh_asymmetric",
    "S35_sample_jitter",
}

#: Settling scenarios whose next setpoint change closes the settling
#: window at a time of day, whatever the room: settling there is censored
#: where the room is slow.
_SCHEDULED = {
    "S06_setpoint_during_heating",
    "S14_nightly_setback",
    "S25_demand_response",
}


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


def test_the_scenarios_that_score_settling_open_with_a_setpoint_move() -> None:
    assert {
        name for name, scenario in ALL_SCENARIOS.items() if scores_settling(scenario)
    } == _SETTLING


#: The split rooms with the least headroom, where the reference settles
#: late or never in every settling scenario at 5 °C outdoor.
_NEVER_HOLD = (
    "ideal_139_kitchen1315",
    "ideal_145_bedroom1346",
    "ideal_225_bathroom2080",
    "ideal_225_hall2079",
)

#: The split rooms the reference settles late or never in where the
#: scenario holds 21 °C at -2 °C or colder.
_SHORT_OF_THE_COLD = (
    *_NEVER_HOLD,
    "ideal_169_hall1550",
    "ideal_208_bedroom1936",
    "ideal_212_kitchen1973",
    "ideal_228_hall2105",
)

#: Per settling scenario, from a sweep of all 52 split rooms with the
#: reference, the best of its four runs (``runner.run_reference``): the
#: room it settles slowest in among those where settling is scored, and
#: the rooms where it is not, because the reference settles later than
#: half the settling window or never (``scoring.reference_settling_is_scored``),
#: as scoring decides it. The sweep takes half an hour; the tests run the
#: slowest rooms beside the named ones and the unscored rooms of the short
#: scenarios.
_SPLIT_ROOM_SETTLING: dict[str, tuple[str, tuple[str, ...]]] = {
    "S01_setpoint_step_small": ("ideal_228_hall2105", _NEVER_HOLD),
    "S02_setpoint_step_large": (
        "ideal_212_kitchen1973",
        (*_NEVER_HOLD, "ideal_208_bedroom1936", "ideal_228_hall2105"),
    ),
    "S03_frost_to_comfort": ("ideal_136_kitchen1294", _SHORT_OF_THE_COLD),
    "S04_setpoint_drop": ("ideal_208_utility1939", ()),
    "S13_cold_start": ("ideal_208_bedroom1936", _NEVER_HOLD),
    "S16_vacation": (
        "ideal_136_kitchen1294",
        (*_SHORT_OF_THE_COLD, "ideal_63_livingroom721"),
    ),
    "S20_valve_deadband": (
        "ideal_208_bedroom1937",
        (
            *_NEVER_HOLD,
            "ideal_208_bedroom1936",
            "ideal_212_kitchen1973",
            "ideal_225_kitchen2086",
            "ideal_228_hall2105",
            "ideal_63_bedroom725",
        ),
    ),
    "S28_indirect_trv_tado": ("ideal_228_hall2105", _NEVER_HOLD),
    "S30_frost_drift_recovery": (
        "ideal_136_kitchen1294",
        (*_SHORT_OF_THE_COLD, "ideal_63_livingroom721"),
    ),
    "S35_sample_jitter": ("ideal_228_hall2105", _NEVER_HOLD),
}

#: The short settling scenarios whose unscored rooms the tests run.
_SHORT_SETTLING = ("S01_setpoint_step_small", "S20_valve_deadband", "S35_sample_jitter")


def test_settling_is_scored_in_three_rooms_of_four() -> None:
    """No settling scenario leaves settling unscored in more than a quarter of the rooms."""
    assert set(_SPLIT_ROOM_SETTLING) == {
        name
        for name in _SETTLING - _SCHEDULED
        if runs_in_every_room(ALL_SCENARIOS[name])
    }
    split = set(FITTED_PLANTS)
    for slowest, unscored in _SPLIT_ROOM_SETTLING.values():
        assert slowest in split
        assert set(unscored) <= split
        assert slowest not in unscored
        assert 4 * len(unscored) <= len(split)


@pytest.mark.slow
@pytest.mark.parametrize(
    ("name", "room"),
    [
        (name, room)
        for name in _SHORT_SETTLING
        for room in _SPLIT_ROOM_SETTLING[name][1]
    ],
)
def test_a_room_the_reference_settles_late_in_scores_no_settling(
    name: str, room: str
) -> None:
    """Scoring leaves settling out where the reference settles late, as the sweep found."""
    reference = run_reference(ALL_SCENARIOS[name], plant_params=plant_named(room))
    assert not reference_settling_is_scored(reference)


@pytest.mark.slow
@pytest.mark.parametrize(
    ("name", "room"),
    [(name, room) for name, room in _RUNS if name in _SETTLING - _SCHEDULED]
    + sorted((name, rooms[0]) for name, rooms in _SPLIT_ROOM_SETTLING.items()),
)
def test_a_settling_scenario_outlasts_the_oracle_settling(
    name: str, room: str | None
) -> None:
    """The settling window is at least twice the reference's settling time."""
    scenario = ALL_SCENARIOS[name]
    plant = _plant(scenario, room)
    metrics = run_reference(scenario, plant_params=None if room is None else plant)
    assert not math.isinf(metrics.settling_time_min), f"{name} never settles"
    assert metrics.settling_window_min >= 2.0 * metrics.settling_time_min


def test_a_held_scenario_starts_a_whole_number_of_days_into_the_controller_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The day of holding keeps the controller's time of day on the scenario's."""
    assert HOLDING_DAY_S > 0.0
    assert HOLDING_DAY_S % 86400.0 == 0.0
    told: list[float] = []

    class _Recording(LinearPAdapter):
        @override
        def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
            told.append(ctx.t)
            return super().step(ctx)

    scenario = replace(ALL_SCENARIOS["S07_outdoor_step_cold"], duration_minutes=10)
    run_scenario(_Recording(), scenario)
    # The holding day's steps, then the scenario's from the day's end on.
    assert told[0] == 0.0
    scenario_start = told.index(HOLDING_DAY_S)
    assert told[scenario_start - 1] == HOLDING_DAY_S - 30.0
    assert told[-1] == HOLDING_DAY_S + scenario.duration_minutes * 60.0


#: When a household schedule moves the setpoint or the weather, in seconds
#: of the scenario: S15's setback at 02:00 and its return at 11:00, the
#: middle of S22's diurnal swing, the evening of S14.
_WALL_CLOCK_TIMES = {
    "S15_daily_cycle": (2 * _HOUR_S, 11 * _HOUR_S, 22 * _HOUR_S),
    "S22_diurnal_outdoor": (6 * _HOUR_S, 18 * _HOUR_S),
    "S14_nightly_setback": (10 * _HOUR_S, 11 * _HOUR_S),
}


@pytest.mark.parametrize("name", sorted(_WALL_CLOCK_TIMES))
def test_a_schedule_meets_the_fastest_and_the_slowest_room_at_the_same_time(
    name: str,
) -> None:
    """The setpoint and the weather a controller sees follow the clock, not the room."""
    scenario = ALL_SCENARIOS[name]
    seen: dict[str, dict[float, tuple[float, float]]] = {}
    for room in (MEASURED_ROOMS[0], MEASURED_ROOMS[-1]):
        inputs: dict[float, tuple[float, float]] = {}

        class _Recording(LinearPAdapter):
            @override
            def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
                inputs[ctx.t - HOLDING_DAY_S] = (
                    ctx.target_temperature,
                    ctx.outdoor_temperature,
                )
                return super().step(ctx)

        run_scenario(_Recording(), scenario, plant_params=plant_named(room))
        seen[room] = {t: inputs[t] for t in _WALL_CLOCK_TIMES[name]}
    fast, slow = seen.values()
    assert fast == slow
    assert fast == {
        t: (scenario.setpoint_schedule(t), scenario.outdoor_schedule(t))
        for t in _WALL_CLOCK_TIMES[name]
    }


@pytest.mark.parametrize("room", [MEASURED_ROOMS[0], MEASURED_ROOMS[-1]])
def test_every_run_starts_from_the_held_room_and_records_where_its_day_left_it(
    room: str,
) -> None:
    """A P controller's day leaves the room below the setpoint; the run starts on it.

    Candidates and the reference start from one room, so the reference
    bounds them all; how far a controller's own equilibrium lies off the
    setpoint is recorded, not handed into the run.
    """
    scenario = ALL_SCENARIOS["S07_outdoor_step_cold"]
    plant = plant_named(room)
    held_offset = runner._hold_the_day_before(
        LinearPAdapter(), scenario, plant, 30.0, learned_sensor=False
    )
    first_room: list[float] = []

    class _Recording(LinearPAdapter):
        @override
        def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
            if ctx.t >= HOLDING_DAY_S and not first_room:
                first_room.append(ctx.raw_room_temperature)
            return super().step(ctx)

    metrics = run_scenario(_Recording(), scenario, plant_params=plant).metrics
    assert metrics.held_offset_K == pytest.approx(held_offset, abs=1e-12)
    assert metrics.held_offset_K < -0.05
    # The day left the room cooler, and the scored run starts at the held room.
    assert first_room == [held_room_temperature(scenario)]
    reference = run_scenario(
        IdealOracleAdapter(plant_params=plant), scenario, plant_params=plant
    ).metrics
    assert reference.held_offset_K == 0.0


#: Controllers with integral action: their day of holding ends near the
#: setpoint, so the reset to the held room hands them nothing.
_INTEGRATING = ("pid", "mpc_v2")


@pytest.mark.parametrize("room", [MEASURED_ROOMS[0], MEASURED_ROOMS[-1]])
@pytest.mark.parametrize("name", _INTEGRATING)
def test_an_integrating_controller_ends_its_day_near_the_setpoint(
    name: str, room: str
) -> None:
    held_away = runner._hold_the_day_before(
        runner.ADAPTER_FACTORIES[name](),
        ALL_SCENARIOS["S07_outdoor_step_cold"],
        plant_named(room),
        30.0,
        learned_sensor=False,
    )
    assert abs(held_away) < 0.1


@pytest.mark.parametrize("name", ["S17_sensor_bias", "S18_sensor_drift"])
def test_a_sensor_fault_starts_with_the_scenario(name: str) -> None:
    """The day of holding keeps the sensor's noise but none of its faults."""
    scenario = ALL_SCENARIOS[name]
    sensor = scenario.sensor_params
    assert sensor is not None
    held = runner._held_inputs(scenario).sensor_params
    assert held is not None
    assert (held.bias_K, held.drift_K_per_h) == (0.0, 0.0)
    assert held.noise_std_K == sensor.noise_std_K
    assert held.resolution_K == sensor.resolution_K
