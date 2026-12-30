"""MPC v2 answers a setting with the opening that holds the room by itself."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    MpcV2PlantPreset,
    MpcV2State,
    compute_mpc_v2,
    make_plant_prior,
)

PARAMS = MpcV2Params(plant=make_plant_prior(MpcV2PlantPreset.AUTO))
CYCLE_S = 300.0


def _input(room: float, target: float, **overrides) -> MpcV2Input:
    return replace(
        MpcV2Input(
            key="uid:climate.trv:t20.0",
            target_temperature=target,
            room_temperature=room,
            trv_temperature=room + 2.0,
            outdoor_temperature=2.0,
        ),
        **overrides,
    )


def _held_room(
    room: float, target: float, cycles: int = 12
) -> tuple[MpcV2State, float]:
    """Return the state of a controller that has run for an hour, and the time."""
    state = MpcV2State()
    for cycle in range(cycles):
        out, state = compute_mpc_v2(
            _input(room, target), PARAMS, state, now=1000.0 + cycle * CYCLE_S
        )
        assert out is not None
    return state, 1000.0 + cycles * CYCLE_S


def _room_after(state: MpcV2State, opening: float, hours: float) -> list[float]:
    """Return the modelled room under a constant opening, every half hour."""
    controller = state.controller
    assert controller is not None
    x = np.array(controller.kalman.x_hat[:2], dtype=float)
    rooms = []
    for _ in range(int(hours * 2)):
        x = controller.plant_fine.propagate(
            x,
            opening / 100.0,
            2.0,
            dt_s=1800.0,
            disturbance_rate=controller.dob.planning_rate,
        )
        rooms.append(float(x[0]))
    return rooms


def test_a_warm_room_gets_a_nearly_closed_valve_in_one_step():
    """The rate limit of a plan would leave the valve half open for an hour."""
    state, now = _held_room(19.0, 22.0)
    assert state.last_percent == 100

    out, _ = compute_mpc_v2(
        _input(21.0, 18.0, plans_to_rest=True), PARAMS, state, now=now
    )

    assert out is not None
    assert out.valve_percent <= 10


def test_the_answer_does_not_wait_for_the_next_plan():
    """A setting is made between two plans as well."""
    state, now = _held_room(20.0, 20.0)
    before = state.last_percent
    assert before is not None

    out, _ = compute_mpc_v2(
        _input(20.0, 21.5, plans_to_rest=True), PARAMS, state, now=now - 200.0
    )

    assert out is not None
    assert out.valve_percent > before


@pytest.mark.parametrize(("room", "target"), [(19.0, 20.0), (20.0, 20.0), (20.5, 21.0)])
def test_the_room_neither_runs_away_nor_stays_cold(room, target):
    """Held for hours, the opening ends up near the target."""
    state, now = _held_room(room, target)

    out, state = compute_mpc_v2(
        _input(room, target, plans_to_rest=True), PARAMS, state, now=now
    )

    assert out is not None
    rooms = _room_after(state, out.valve_percent, 3.0)
    assert max(rooms) <= target + 1.0
    assert abs(rooms[-1] - target) <= 1.0


def test_the_cap_of_the_valve_holds():
    """The user's maximum opening limits the answer."""
    state, now = _held_room(17.0, 21.0)

    out, _ = compute_mpc_v2(
        _input(17.0, 21.0, plans_to_rest=True, max_opening_percent=30.0),
        PARAMS,
        state,
        now=now,
    )

    assert out is not None
    assert out.valve_percent == 30


def test_a_resting_valve_is_repeated_and_the_room_observed():
    """Plans fall due and are not made; the estimate of the room moves on."""
    state, now = _held_room(20.0, 20.0)
    assert state.controller is not None
    estimate = float(state.controller.kalman.x_hat[0])

    for cycle in range(24):
        out, state = compute_mpc_v2(
            _input(19.2, 20.0, resting_valve_percent=12.0),
            PARAMS,
            state,
            now=now + cycle * CYCLE_S,
        )
        assert out is not None
        assert out.valve_percent == 12

    assert state.controller is not None
    assert float(state.controller.kalman.x_hat[0]) < estimate - 0.5


def test_the_plan_is_made_on_the_first_cycle_after_the_rest():
    """Nothing has to be waited for when the night is over."""
    state, now = _held_room(20.0, 20.0)
    for cycle in range(24):
        _, state = compute_mpc_v2(
            _input(19.0, 20.0, resting_valve_percent=5.0),
            PARAMS,
            state,
            now=now + cycle * CYCLE_S,
        )

    out, _ = compute_mpc_v2(_input(19.0, 20.0), PARAMS, state, now=now + 24 * CYCLE_S)

    assert out is not None
    assert out.valve_percent > 5


def test_the_course_of_the_room_is_the_one_it_propagates():
    """The shortcut over many steps gives what the steps one by one give."""
    state, _ = _held_room(19.0, 20.0)
    assert state.controller is not None
    plant = state.controller.plant_fine
    x = np.array([19.0, 30.0])

    course = plant.room_course(
        x, 0.4, 2.0, step_s=900.0, steps=8, disturbance_rate=0.001
    )

    stepped = []
    for _ in range(8):
        x = plant.propagate(x, 0.4, 2.0, dt_s=900.0, disturbance_rate=0.001)
        stepped.append(float(x[0]))
    assert course == pytest.approx(stepped)
