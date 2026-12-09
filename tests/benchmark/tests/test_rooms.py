"""The fitted rooms, their split into training and holdout rooms, and the gate's rooms."""

from __future__ import annotations

from collections import Counter

import pytest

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
from tests.benchmark.scenarios import ALL_SCENARIOS, runs_in_every_room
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
    """Both sides hold half the split rooms and half of every fifth."""
    assert len(rooms_of(TRAIN)) == len(rooms_of(HOLDOUT)) == len(SPLIT_ROOMS) // 2
    per_side = Counter((t50_fifth(room), room.room_set) for room in SPLIT_ROOMS)
    for fifth in range(FIFTHS):
        assert per_side[(fifth, TRAIN)] == per_side[(fifth, HOLDOUT)] > 0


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
def test_an_excluded_room_cannot_hold_some_scenario(room: FittedRoom) -> None:
    """A room is excluded only where its radiator saturates in some scenario.

    The split rooms are held to the opposite in
    ``test_scenario_feasibility.py``.
    """
    assert _worst_holding_valve(room) > _MAX_STEADY_STATE_VALVE_PCT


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
