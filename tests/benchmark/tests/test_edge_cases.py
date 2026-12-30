"""Edge cases a run lays over every room: dead time, radiator size, valve curve."""

from __future__ import annotations

import contextlib
from dataclasses import replace
import io
from typing import Any

import pytest

from tests.benchmark import runner
from tests.benchmark.actuator import Actuator, ActuatorParams, ActuatorProfile
from tests.benchmark.edge_cases import EdgeCase
from tests.benchmark.plant import PROFILE_MEASURED_P50, PROFILE_PIPE_DELAY
from tests.benchmark.rooms import FITTED_ROOMS, TRAIN
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL


def test_the_default_edge_case_changes_nothing() -> None:
    edge_case = EdgeCase()

    assert edge_case.is_neutral
    assert edge_case.plant(PROFILE_MEASURED_P50) is PROFILE_MEASURED_P50
    assert edge_case.scenario(S01_SETPOINT_STEP_SMALL) is S01_SETPOINT_STEP_SMALL
    assert edge_case.describe() == "none"


def test_the_dead_time_adds_to_the_plants_own_delay() -> None:
    plant = EdgeCase(dead_time_s=300.0).plant(PROFILE_PIPE_DELAY)

    assert plant.valve_command_delay_s == 420.0
    assert plant.coupling_rad_room == PROFILE_PIPE_DELAY.coupling_rad_room


def test_the_radiator_scale_multiplies_the_radiators_output_alone() -> None:
    plant = EdgeCase(radiator_scale=0.5).plant(PROFILE_MEASURED_P50)

    assert plant == replace(
        PROFILE_MEASURED_P50,
        coupling_rad_room=0.5 * PROFILE_MEASURED_P50.coupling_rad_room,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"dead_time_s": -1.0},
        {"dead_time_s": float("nan")},
        {"radiator_scale": 0.0},
        {"radiator_scale": float("inf")},
    ],
)
def test_an_edge_case_rejects_an_impossible_plant(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="EdgeCase"):
        EdgeCase(**fields)


def test_the_quick_opening_valve_keeps_the_scenarios_valve_limits() -> None:
    valve = ActuatorParams(
        profile=ActuatorProfile.EQUAL_PERCENTAGE,
        deadband_percent=5.0,
        hysteresis_percent=2.0,
        quantize_percent=1.0,
    )
    scenario = replace(S01_SETPOINT_STEP_SMALL, actuator_params=valve)

    quick = EdgeCase(quick_opening_valve=True).scenario(scenario).actuator_params

    assert quick == replace(valve, profile=ActuatorProfile.QUICK_OPENING)


def test_the_quick_opening_valve_replaces_a_scenario_without_a_valve() -> None:
    scenario = replace(S01_SETPOINT_STEP_SMALL, actuator_params=None)

    quick = EdgeCase(quick_opening_valve=True).scenario(scenario).actuator_params

    assert quick == ActuatorParams(profile=ActuatorProfile.QUICK_OPENING)


def test_a_quick_opening_valve_passes_most_of_its_flow_in_the_first_fifth() -> None:
    valve = Actuator(ActuatorParams(profile=ActuatorProfile.QUICK_OPENING))

    assert valve.flow_for(20.0) == pytest.approx(1.0 - 0.8**4)
    assert valve.flow_for(0.0) == 0.0
    assert valve.flow_for(100.0) == 1.0


@pytest.mark.parametrize("exponent", [4.0, 1e20])
@pytest.mark.parametrize("flow", [0.0, 0.1, 0.59, 0.9, 1.0])
def test_the_quick_opening_command_gives_the_flow_asked_for(
    flow: float, exponent: float
) -> None:
    valve = Actuator(
        ActuatorParams(
            profile=ActuatorProfile.QUICK_OPENING, quick_opening_exponent=exponent
        )
    )

    assert valve.flow_for(valve.command_for_flow(flow)) == pytest.approx(flow)


def test_a_quick_opening_exponent_below_one_is_rejected() -> None:
    with pytest.raises(ValueError, match="quick_opening_exponent"):
        ActuatorParams(quick_opening_exponent=0.5)


def _cell(room: str, edge_case: EdgeCase) -> runner._Cell:
    return runner._Cell(
        controller="pid",
        scenario="S01_setpoint_step_small",
        plant=room,
        realisation=0,
        overlay=False,
        sensor_overrides=(),
        step_s=30.0,
        learned_sensor=False,
        edge_case=edge_case,
    )


@pytest.mark.parametrize(
    "valve", [ActuatorProfile.EQUAL_PERCENTAGE, ActuatorProfile.LINEAR]
)
def test_a_room_under_a_plant_edge_case_keeps_its_own_valve(
    valve: ActuatorProfile,
) -> None:
    """The room's valve is found by its plant, before the edge case changes it."""
    room = next(r for r in FITTED_ROOMS if r.room_set is TRAIN and r.valve is valve)

    scenario, plant, override = runner._cell_setup(
        _cell(room.name, EdgeCase(dead_time_s=120.0, radiator_scale=2.0))
    )

    assert scenario.actuator_params is not None
    assert scenario.actuator_params.profile is valve
    assert plant is override
    assert plant.valve_command_delay_s == 120.0
    assert plant.coupling_rad_room == 2.0 * room.plant.coupling_rad_room


def test_the_quick_opening_valve_replaces_the_rooms_own() -> None:
    room = next(
        r
        for r in FITTED_ROOMS
        if r.room_set is TRAIN and r.valve is ActuatorProfile.EQUAL_PERCENTAGE
    )

    scenario, plant, _ = runner._cell_setup(
        _cell(room.name, EdgeCase(quick_opening_valve=True))
    )

    assert scenario.actuator_params is not None
    assert scenario.actuator_params.profile is ActuatorProfile.QUICK_OPENING
    assert plant == room.plant


def test_a_cell_without_an_edge_case_runs_the_room_as_fitted() -> None:
    room = next(r for r in FITTED_ROOMS if r.room_set is TRAIN)

    scenario, plant, override = runner._cell_setup(_cell(room.name, EdgeCase()))

    assert plant == override == room.plant
    assert scenario.actuator_params == S01_SETPOINT_STEP_SMALL.actuator_params


def _main(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = runner.main([*argv, "--rooms", "gate", "--jobs", "1", "--no-cache"])
    return rc, out.getvalue()


@pytest.mark.parametrize("extra", [["--dead-time-s", "-5"], ["--radiator-scale", "0"]])
def test_the_cli_rejects_an_impossible_edge_case(extra: list[str]) -> None:
    rc, out = _main(["--controller", "linear_p", *extra])

    assert rc == 2
    assert "--dead-time-s" in out


def test_the_cli_rejects_a_dead_time_on_a_trv_group() -> None:
    rc, out = _main(["--controller", "linear_p", "--multi-trv", "--dead-time-s", "60"])

    assert rc == 2
    assert "--dead-time-s cannot be combined with --multi-trv" in out


@pytest.mark.slow
def test_a_run_under_an_edge_case_names_it() -> None:
    rc, out = _main(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S01_setpoint_step_small",
            "--dead-time-s",
            "300",
            "--quick-opening-valve",
        ]
    )

    assert rc == 0
    assert (
        "[edge case on every plant: valve dead time 300 s, quick-opening valve]" in out
    )
