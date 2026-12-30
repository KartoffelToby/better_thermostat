"""The fitted rooms, their radiators, their split into training and holdout rooms, and the gate's rooms."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
import statistics

import pytest

from tests.benchmark import runner
from tests.benchmark.actuator import ActuatorProfile
from tests.benchmark.edge_cases import EdgeCase
from tests.benchmark.plant import PROFILE_MEASURED_P50, holding_state
from tests.benchmark.rooms import (
    EXCLUDED,
    FIFTHS,
    FITTED_ROOMS,
    GATE_ROOMS,
    HEADROOM_THIRDS,
    HOLDOUT,
    MAX_FULL_FLOW_SHARE,
    MEDIAN_COOL_DOWN_MIN,
    MEDIAN_FULL_FLOW_SHARE,
    SPLIT_ROOMS,
    TRAIN,
    TRAINED_BEFORE_THE_SPLIT,
    FittedRoom,
    bound_parameters,
    drawn_valves,
    full_flow_share,
    headroom,
    headroom_third,
    measured_full_flow_share,
    rooms_of,
    t50_fifth,
    valve_of,
)
from tests.benchmark.runner import (
    DEFAULT_ROOM_SET,
    FITTED_PLANTS,
    MEASURED_ROOMS,
    ROOM_HOMES,
    ROOM_SETS,
    is_measured,
)
from tests.benchmark.scenarios import ALL_SCENARIOS, draws_events, runs_in_every_room
from tests.benchmark.tests.test_measured_rooms import _half_response_minutes, _response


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


@pytest.mark.parametrize("room", FITTED_ROOMS, ids=lambda room: room.name)
def test_a_room_has_the_radiator_its_clamps_measured(room: FittedRoom) -> None:
    """Flow temperature, heater gain and time constant follow from the clamps."""
    clamps, plant = room.clamps, room.plant
    assert plant.T_water == clamps.T_supply
    share = 1.0 - clamps.spread_K / (2.0 * clamps.supply_excess_K)
    expected_share = share if share <= MAX_FULL_FLOW_SHARE else MEDIAN_FULL_FLOW_SHARE
    assert full_flow_share(clamps) == pytest.approx(expected_share)
    # At full flow the radiator settles at the measured share of the way
    # from the room to the flow, whatever the room loses.
    state, u = holding_state(
        replace(plant, tau_wall_min=0.0), 20.0, -1000.0, Q_K_per_min=0.0
    )
    assert u == 1.0
    assert (state.T_rad - state.T_room) / (plant.T_water - state.T_room) == (
        pytest.approx(full_flow_share(clamps))
    )
    expected_tau = (
        MEDIAN_COOL_DOWN_MIN if clamps.cool_down_min is None else clamps.cool_down_min
    )
    assert plant.tau_rad_min == expected_tau


def test_a_room_without_its_own_cool_downs_takes_the_median_of_those_with_them() -> (
    None
):
    own = [room.clamps.cool_down_min for room in FITTED_ROOMS]
    measured = [tau for tau in own if tau is not None]
    assert MEDIAN_COOL_DOWN_MIN == statistics.median(measured)
    assert len(measured) == 34


def test_a_room_whose_clamps_measure_no_share_takes_the_median_of_those_that_do() -> (
    None
):
    """A share above the cap, a negative spread among them, is not a measurement."""
    shares = [measured_full_flow_share(room.clamps) for room in FITTED_ROOMS]
    measured = [share for share in shares if share <= MAX_FULL_FLOW_SHARE]
    assert MEDIAN_FULL_FLOW_SHARE == statistics.median(measured)
    assert len(measured) == 46
    for room in FITTED_ROOMS:
        if room.clamps.spread_K < 0.0:
            assert full_flow_share(room.clamps) == MEDIAN_FULL_FLOW_SHARE


@pytest.mark.parametrize("room", FITTED_ROOMS, ids=lambda room: room.name)
def test_a_room_steps_stably_at_a_minute(room: FittedRoom) -> None:
    """A minute's step of the plant follows the radiator without ringing, the valve open."""
    plant = room.plant
    assert 1.0 * (1.0 + plant.gain_heater) / plant.tau_rad_min <= 1.0


def test_the_valves_are_the_seeded_draw_half_of_each() -> None:
    valves = [room.valve for room in FITTED_ROOMS]
    assert valves == drawn_valves(len(FITTED_ROOMS))
    assert Counter(valves) == {
        ActuatorProfile.EQUAL_PERCENTAGE: 28,
        ActuatorProfile.LINEAR: 28,
    }
    assert {room.valve for room in rooms_of(TRAIN)} == {
        room.valve for room in rooms_of(HOLDOUT)
    }


def test_a_fitted_room_runs_its_own_valve() -> None:
    plants = [room.plant for room in FITTED_ROOMS]
    assert all(plants.count(plant) == 1 for plant in plants)
    for room in FITTED_ROOMS:
        valve = valve_of(room.plant)
        assert valve is not None
        assert valve.profile is room.valve
    assert valve_of(PROFILE_MEASURED_P50) is None


def test_no_home_has_rooms_on_both_sides() -> None:
    train_homes = {room.home for room in rooms_of(TRAIN)}
    holdout_homes = {room.home for room in rooms_of(HOLDOUT)}
    assert not train_homes & holdout_homes


def test_each_fifth_by_t50_and_each_third_by_headroom_splits_evenly() -> None:
    """Both sides hold half the split rooms and of every stratum as near half as it allows."""
    assert len(rooms_of(TRAIN)) == len(rooms_of(HOLDOUT)) == len(SPLIT_ROOMS) // 2
    for stratum, count in ((t50_fifth, FIFTHS), (headroom_third, HEADROOM_THIRDS)):
        per_side = Counter((stratum(room), room.room_set) for room in SPLIT_ROOMS)
        for index in range(count):
            train, holdout = per_side[(index, TRAIN)], per_side[(index, HOLDOUT)]
            assert min(train, holdout) > 0
            assert abs(train - holdout) == (train + holdout) % 2


def test_rooms_whose_radiator_cannot_hold_the_cold_are_on_both_sides() -> None:
    """The hard rooms, a radiator short of the coldest steady state, are on both sides."""
    short = Counter(room.room_set for room in SPLIT_ROOMS if headroom(room) < 1.0)
    assert short[TRAIN] >= 3
    assert short[HOLDOUT] >= 3


def test_the_headroom_is_the_full_flow_heat_over_the_loss() -> None:
    """At its headroom the radiator holds the room exactly with the valve open."""
    for room in SPLIT_ROOMS:
        plant = room.plant
        outdoor = 21.0 - (21.0 + 5.0) * headroom(room)
        _state, u = holding_state(plant, 21.0, outdoor)
        assert u == pytest.approx(1.0, abs=1e-9)


def test_an_excluded_room_has_no_fifth() -> None:
    with pytest.raises(ValueError):
        t50_fifth(rooms_of(EXCLUDED)[0])


@pytest.mark.parametrize("room", FITTED_ROOMS, ids=lambda room: room.name)
def test_a_room_is_excluded_exactly_when_its_fit_sits_on_a_bound(
    room: FittedRoom,
) -> None:
    assert (room.room_set is EXCLUDED) == bool(bound_parameters(room))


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
    trained_homes = {ROOM_HOMES[name] for name in TRAINED_BEFORE_THE_SPLIT}
    assert ROOM_SETS["holdout-clean"] == tuple(
        name for name in ROOM_SETS["holdout"] if ROOM_HOMES[name] not in trained_homes
    )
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
            "multi_trv": True,
            "edge_case": EdgeCase(),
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
    args = type(
        "Args",
        (),
        {"plant": [], "plant_sweep": False, "rooms": "train", "multi_trv": False},
    )()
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


def test_each_multi_trv_layout_runs_the_rooms_and_their_scenarios() -> None:
    """--multi-trv runs every room of the set once per layout, on the room scenarios."""
    args = type(
        "Args",
        (),
        {"plant": [], "plant_sweep": False, "rooms": "holdout", "multi_trv": True},
    )()
    blocks = runner._blocks(args, list(ALL_SCENARIOS))
    assert isinstance(blocks, list)
    in_rooms = tuple(name for name, s in ALL_SCENARIOS.items() if runs_in_every_room(s))
    for layout in runner.MULTI_TRV_LAYOUTS:
        grouped = [block for block in blocks if block.layout == layout]
        assert [block.plant for block in grouped] == list(ROOM_SETS["holdout"])
        assert {block.scenarios for block in grouped} == {in_rooms}
        assert len({block.label for block in grouped}) == len(grouped)


def test_the_rooms_an_earlier_split_trained_on_are_holdout_rooms_now() -> None:
    """The holdout rooms an earlier split trained on are named; the clean set leaves out their homes."""
    holdout = {room.name for room in rooms_of(HOLDOUT)}
    assert TRAINED_BEFORE_THE_SPLIT <= holdout
    assert len(TRAINED_BEFORE_THE_SPLIT) == 9
    assert len(ROOM_SETS["holdout-clean"]) == 15
    clean_homes = {ROOM_HOMES[name] for name in ROOM_SETS["holdout-clean"]}
    assert clean_homes.isdisjoint(ROOM_HOMES[name] for name in TRAINED_BEFORE_THE_SPLIT)
    assert (
        runner.REALISATION_BASE["holdout-clean"] == runner.REALISATION_BASE["holdout"]
    )
