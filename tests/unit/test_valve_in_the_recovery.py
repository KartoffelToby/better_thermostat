"""What the recovery after an airing does to the valve of each controller.

PID and MPC v2 go on correcting themselves, so their valves move as they would
without the recovery. MPC Predictive plans with the gain it learned. That gain
is held, and its forced closure, which only samples the heat loss, does not
run. Its valve can therefore differ until the recovery has ended.
"""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactRecovery,
)
from custom_components.better_thermostat.utils.calibration import mpc as mpc_module
from tests.unit.test_airing_holds_the_learners import (
    ENTITY_ID,
    TARGET,
    Room,
    _just_aired,
    _mpc_room,
    _mpc_v2_room,
    _pid_room,
    _warming,
)

CYCLES = 12


def _openings(
    build: Callable[[ContactRecovery], Room], recovery: ContactRecovery
) -> list[float | None]:
    """Return the valve opening of each cycle of an hour in a room that warms."""
    room = build(recovery)
    room.run(CYCLES, _warming)
    return room.openings


@pytest.mark.parametrize("build", [_pid_room, _mpc_v2_room], ids=["pid", "mpc_v2"])
def test_pid_and_mpc_v2_keep_their_valve(build: Callable[[ContactRecovery], Room]):
    """The heating of the room goes on as it would without the airing."""
    openings = _openings(build, _just_aired())

    assert len(set(openings)) > 1
    assert openings == _openings(build, ContactRecovery())


def test_mpc_predictive_plans_with_the_gain_it_had_before_the_airing():
    """It starts from the same opening, and the held gain then plans another one."""
    held = _openings(lambda recovery: _mpc_room(recovery)[0], _just_aired())
    learning = _openings(lambda recovery: _mpc_room(recovery)[0], ContactRecovery())

    assert held[0] == learning[0]
    assert held != learning


def test_mpc_predictive_forces_no_closure_in_the_recovery():
    """At its target a room without an airing gets the valve shut to sample its loss."""

    def _closure_runs(recovery: ContactRecovery) -> bool:
        room, state = _mpc_room(recovery)
        with (
            patch.object(mpc_module, "time", side_effect=room.bt.clock.monotonic),
            patch.object(mpc_module.random, "random", return_value=0.0),
        ):
            room.bt.room_temperature = TARGET
            room.dispatch(room.bt, ENTITY_ID)
        return state.is_calibration_active

    assert _closure_runs(ContactRecovery())
    assert not _closure_runs(_just_aired())
