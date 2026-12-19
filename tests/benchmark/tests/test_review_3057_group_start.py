"""A TRV group starts in a state one command to every TRV holds.

A candidate sends one command to the whole group, so the state its run
starts from has to be one that command keeps. The reference starts from
the same state and commands each TRV on its own from there.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.benchmark import schedules
from tests.benchmark.multi_trv_plant import group_holding_state, shared_holding_state
from tests.benchmark.multi_trv_runner import group_in, start_group_holding
from tests.benchmark.runner import plant_named
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL, ScenarioConfig

#: A room whose radiators are steep: at -5 °C two of them hold 21 °C above
#: 22 %, where the third TRV of the heterogeneous layout opens too.
_STEEP_ROOM = "ideal_62_hall705"
_DEADBAND = 22.0


def _held_at(outdoor: float) -> ScenarioConfig:
    return replace(
        S01_SETPOINT_STEP_SMALL,
        setpoint_schedule=schedules.constant(21.0),
        outdoor_schedule=schedules.constant(outdoor),
    )


@pytest.mark.parametrize(
    ("room", "outdoor"), [(_STEEP_ROOM, -5.0), ("measured_p50", 5.0)]
)
def test_repeating_the_start_command_keeps_the_group_where_it_starts(
    room: str, outdoor: float
) -> None:
    """The command the run hands a candidate holds room and radiators when sent to every TRV."""
    group = group_in(plant_named(room), "heterogeneous")

    run, command = start_group_holding(_held_at(outdoor), group)

    assert [actuator.applied_percent for actuator in run.actuators] == [command] * 3
    T_room = run.T_room
    T_rads = list(run.plant.state.T_rads)
    for _ in range(240):
        run.apply(30.0, command, outdoor, 0.0, None, True)
    assert run.T_room == pytest.approx(T_room, abs=1e-9)
    assert run.plant.state.T_rads == pytest.approx(T_rads, abs=1e-9)


def test_a_command_below_the_deadband_starts_the_room_nearer_than_one_at_it() -> None:
    """Where the deadband TRV's opening overheats the room, the group starts just below it."""
    group = group_in(plant_named(_STEEP_ROOM), "heterogeneous")

    state, command = shared_holding_state(group, 21.0, -5.0)

    assert command < _DEADBAND
    assert command == pytest.approx(_DEADBAND)
    assert state.T_rads[1] == state.T_room
    assert state.T_rads[0] == state.T_rads[2] > state.T_room
    assert 19.0 < state.T_room < 21.0


def test_a_command_at_the_deadband_starts_the_room_nearer_than_one_below_it() -> None:
    """Where the room stays far too cold without the deadband TRV, the group starts with it open."""
    group = group_in(plant_named("measured_p50"), "heterogeneous")

    state, command = shared_holding_state(group, 21.0, 5.0)

    assert command >= _DEADBAND
    assert command == pytest.approx(_DEADBAND)
    assert min(state.T_rads) > state.T_room
    assert 21.0 < state.T_room < 23.0


@pytest.mark.parametrize("layout", ["symmetric", "asymmetric", "heterogeneous"])
def test_a_command_that_holds_the_room_is_the_groups_holding_command(
    layout: str,
) -> None:
    """Where one command holds the room, the group starts as every TRV at its holding command."""
    group = group_in(plant_named(_STEEP_ROOM), layout)
    state, commands = group_holding_state(group, 21.0, 5.0)
    assert len(set(commands)) == 1

    assert shared_holding_state(group, 21.0, 5.0) == (state, commands[0])
