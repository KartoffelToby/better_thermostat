"""The fitted rooms, their split into training and holdout rooms, and the gate's rooms."""

from __future__ import annotations

from collections import Counter

import pytest

from tests.benchmark import runner
from tests.benchmark.adapters.baselines import SteadyStateOracleAdapter
from tests.benchmark.rooms import (
    EXCLUDED,
    FIFTHS,
    FITTED_ROOMS,
    FLOW_TEMPERATURE_C,
    GATE_ROOMS,
    HOLDOUT,
    RADIATOR_GAIN,
    RADIATOR_TAU_MIN,
    SPLIT_ROOMS,
    TRAIN,
    FittedRoom,
    bound_parameters,
    rooms_of,
    t50_fifth,
)
from tests.benchmark.runner import (
    DEFAULT_ROOM_SET,
    FITTED_PLANTS,
    MEASURED_ROOMS,
    ROOM_SETS,
    flow_temperature_at,
    is_measured,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, draws_events, runs_in_every_room
from tests.benchmark.tests.test_measured_rooms import _half_response_minutes, _response

_MAX_STEADY_STATE_VALVE_PCT = 90.0


def test_every_fitted_room_is_listed_once_from_fast_to_slow() -> None:
    assert len(FITTED_ROOMS) == 56
    assert len({room.name for room in FITTED_ROOMS}) == 56
    assert len({room.home for room in FITTED_ROOMS}) == 23
    t50 = [room.t50_min for room in FITTED_ROOMS]
    assert t50 == sorted(t50)


@pytest.mark.parametrize("room", FITTED_ROOMS, ids=lambda room: room.name)
def test_a_room_answers_a_radiator_step_in_its_t50(room: FittedRoom) -> None:
    """The listed t50 follows from the listed room and wall parameters."""
    half = _half_response_minutes(_response(room.plant))
    assert half == pytest.approx(room.t50_min, rel=0.01)


def test_every_room_has_the_assumed_radiator() -> None:
    assert {
        (room.plant.tau_rad_min, room.plant.gain_heater, room.plant.T_water)
        for room in FITTED_ROOMS
    } == {(RADIATOR_TAU_MIN, RADIATOR_GAIN, FLOW_TEMPERATURE_C)}


def test_no_home_has_rooms_on_both_sides() -> None:
    train_homes = {room.home for room in rooms_of(TRAIN)}
    holdout_homes = {room.home for room in rooms_of(HOLDOUT)}
    assert not train_homes & holdout_homes


def test_each_fifth_by_t50_splits_evenly() -> None:
    """Both sides hold half the split rooms and of every fifth as near half as it allows."""
    assert len(rooms_of(TRAIN)) == len(rooms_of(HOLDOUT)) == len(SPLIT_ROOMS) // 2
    per_side = Counter((t50_fifth(room), room.room_set) for room in SPLIT_ROOMS)
    for fifth in range(FIFTHS):
        train, holdout = per_side[(fifth, TRAIN)], per_side[(fifth, HOLDOUT)]
        assert min(train, holdout) > 0
        assert abs(train - holdout) == (train + holdout) % 2


def test_an_excluded_room_has_no_fifth() -> None:
    with pytest.raises(ValueError):
        t50_fifth(rooms_of(EXCLUDED)[0])


def _worst_holding_valve(room: FittedRoom) -> float:
    """Return the widest steady-state valve any scenario needs in the room."""
    oracle = SteadyStateOracleAdapter(plant_params=room.plant)
    return max(
        oracle.steady_state_valve_percent(
            scenario.setpoint_schedule(float(t)),
            scenario.outdoor_schedule(float(t)),
            flow_temperature_at(scenario, float(t)),
        )
        for scenario in ALL_SCENARIOS.values()
        if runs_in_every_room(scenario)
        for t in range(0, scenario.duration_minutes * 60 + 1, 1800)
    )


@pytest.mark.parametrize("room", rooms_of(EXCLUDED), ids=lambda room: room.name)
def test_an_excluded_room_cannot_hold_some_scenario_or_sits_on_a_bound(
    room: FittedRoom,
) -> None:
    """A room is excluded only where its radiator saturates in some scenario or its fit ends on a bound.

    The split rooms are held to the opposite in
    ``test_scenario_feasibility.py`` and below.
    """
    assert (
        bound_parameters(room)
        or _worst_holding_valve(room) > _MAX_STEADY_STATE_VALVE_PCT
    )


@pytest.mark.parametrize("room", SPLIT_ROOMS, ids=lambda room: room.name)
def test_no_split_room_sits_on_a_bound_of_the_fit(room: FittedRoom) -> None:
    assert bound_parameters(room) == []


def test_the_rooms_on_a_bound_are_the_four_with_the_smallest_wall_coupling() -> None:
    on_bound = {room.name: bound_parameters(room) for room in FITTED_ROOMS}
    assert {name: params for name, params in on_bound.items() if params} == {
        "ideal_168_kitchen1534": ["r_room_wall"],
        "ideal_73_bathroom787": ["r_room_wall"],
        "ideal_168_bedroom1538": ["coupling_rad_room", "r_room_wall"],
        "ideal_145_bedroom1350": ["r_room_wall"],
    }


def test_the_gate_runs_one_training_room_per_fifth() -> None:
    assert all(room.room_set is TRAIN for room in GATE_ROOMS)
    assert [t50_fifth(room) for room in GATE_ROOMS] == list(range(FIFTHS))


def test_the_room_sets_name_the_split() -> None:
    assert ROOM_SETS["train"] == tuple(room.name for room in rooms_of(TRAIN))
    assert ROOM_SETS["holdout"] == tuple(room.name for room in rooms_of(HOLDOUT))
    assert ROOM_SETS["gate"] == tuple(room.name for room in GATE_ROOMS)
    assert ROOM_SETS["quintiles"] == MEASURED_ROOMS
    assert DEFAULT_ROOM_SET == "train"
    assert set(FITTED_PLANTS) == {room.name for room in SPLIT_ROOMS}
    assert all(is_measured(name) for name in FITTED_PLANTS)


def _cells(rooms: str, seeds: int) -> dict[str, set[runner._Cell]]:
    """Return the candidate and the reference cells a room set runs, all scenarios."""
    args = type(
        "Args",
        (),
        {
            "plant": [],
            "plant_sweep": False,
            "sensor_overrides": {},
            "step_s": 30.0,
            "learned_sensor": False,
            "rooms": rooms,
        },
    )()
    blocks = runner._blocks(args, list(ALL_SCENARIOS))
    assert isinstance(blocks, list)
    cells: dict[str, set[runner._Cell]] = {"candidate": set(), "reference": set()}
    for block in blocks:
        for scenario in block.scenarios:
            for seed in range(seeds):
                cells["candidate"].add(
                    runner._block_cell(block, "pid", scenario, seed, args)
                )
                for label in runner.ORACLE_RUNS.values():
                    cell = runner._block_cell(block, label, scenario, seed, args)
                    if draws_events(ALL_SCENARIOS[scenario]):
                        cells["reference"].add(cell)
    return cells


def test_the_holdout_replays_no_training_run() -> None:
    """No candidate run, and no reference run of random events, is in both room sets.

    The scenarios that pin a plant of their own run on it in both sets, so
    only their realisations keep them apart.
    """
    train, holdout = _cells("train", 3), _cells("holdout", 3)
    assert not train["candidate"] & holdout["candidate"]
    assert not train["reference"] & holdout["reference"]
    realisations = {
        rooms: {cell.realisation for cell in cells["candidate"]}
        for rooms, cells in (("train", train), ("holdout", holdout))
    }
    assert not realisations["train"] & realisations["holdout"]


def test_only_the_rooms_rank_and_each_room_runs_the_same_scenarios() -> None:
    args = type("Args", (), {"plant": [], "plant_sweep": False, "rooms": "train"})()
    blocks = runner._blocks(args, list(ALL_SCENARIOS))
    assert isinstance(blocks, list)
    rooms = [block for block in blocks if block.label != runner.OWN_PLANTS]
    (own,) = (block for block in blocks if block.label == runner.OWN_PLANTS)
    assert [block.label for block in rooms] == list(ROOM_SETS["train"])
    assert {block.scenarios for block in rooms} == {
        tuple(name for name, s in ALL_SCENARIOS.items() if runs_in_every_room(s))
    }
    assert own.plant is None
    assert set(own.scenarios) == {
        name for name, s in ALL_SCENARIOS.items() if not runs_in_every_room(s)
    }
