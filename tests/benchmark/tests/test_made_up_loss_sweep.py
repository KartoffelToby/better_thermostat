"""A door the heating makes up for, over magnitudes, seeds and TRV sensors.

The review of ticket 08 found such a door often learned as the room's usual
heating shortfall before it was found: a door of -0.008 K/min was found in 4
of 8 seeds, one of -0.03 K/min in none. Each run here is the S42 room after
its learning phase, with the door open from 8 hours to the end of the run.
The room sensor reports 0.1 K steps with noise; each seed draws its own.
"""

from __future__ import annotations

from dataclasses import replace
from functools import cache

import pytest

from ..scenarios import S42_DOOR_OPENS_S, S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import CommittedCycle, committed_cycles, entries, held_share

DOOR_KELVIN_PER_MIN = (-0.008, -0.010, -0.0125, -0.015, -0.02, -0.03)
TRV_SENSOR_RAD_FRACTIONS = (0.1, 0.25)
SEEDS = range(8)
DOOR_CLOSES_S = S42_OPEN_INTERIOR_DOOR.duration_minutes * 60.0
FOUND_WITHIN_S = 3 * 3600.0


@cache
def _door_cycles(
    door_kelvin_per_min: float, trv_sensor_rad_fraction: float, seed: int
) -> tuple[CommittedCycle, ...]:
    """Return the committed cycles of S42 with the door from 8 h on, from the door on."""
    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            extra_disturbance_schedule=lambda t: (
                door_kelvin_per_min if t >= S42_DOOR_OPENS_S else 0.0
            ),
            trv_sensor_rad_fraction=trv_sensor_rad_fraction,
        ),
        seed,
    )
    cycles = committed_cycles(scenario)
    before_door = [cycle for cycle in cycles if cycle.t_s < S42_DOOR_OPENS_S]
    assert before_door[-1].reference_learned
    assert not any(cycle.loss_found for cycle in before_door)
    return tuple(cycle for cycle in cycles if cycle.t_s >= S42_DOOR_OPENS_S)


sweep = pytest.mark.parametrize(
    ("door_kelvin_per_min", "trv_sensor_rad_fraction", "seed"),
    [
        (door, fraction, seed)
        for door in DOOR_KELVIN_PER_MIN
        for fraction in TRV_SENSOR_RAD_FRACTIONS
        for seed in SEEDS
    ],
)


@sweep
def test_the_door_is_found_once_within_three_hours(
    door_kelvin_per_min: float, trv_sensor_rad_fraction: float, seed: int
) -> None:
    """The door enters `detected` exactly once, within 3 hours of opening."""
    door = _door_cycles(door_kelvin_per_min, trv_sensor_rad_fraction, seed)

    assert entries(cycle.loss_found for cycle in door) == 1
    first_found = next(cycle.t_s for cycle in door if cycle.loss_found)
    assert first_found - S42_DOOR_OPENS_S <= FOUND_WITHIN_S


@sweep
def test_learning_is_held_while_the_found_door_is_open(
    door_kelvin_per_min: float, trv_sensor_rad_fraction: float, seed: int
) -> None:
    """From the first `detected` to the door's end, learning is held 90 % of the time."""
    door = _door_cycles(door_kelvin_per_min, trv_sensor_rad_fraction, seed)
    found = [index for index, cycle in enumerate(door) if cycle.loss_found]
    assert found

    assert held_share(door[found[0] :], until_s=DOOR_CLOSES_S) >= 0.9
