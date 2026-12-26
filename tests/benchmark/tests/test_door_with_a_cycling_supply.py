"""An open door is found once while the heat supply comes in bursts, in a closed loop.

The supply stops for the second half of each cycle, as a burner above the
demand does. The radiator loses its heat over an hour, as the recorded ones do:
the bench's own radiators cool to half in ten minutes, which no recorded one
did. Its TRV reads half of the radiator's excess and swings by several kelvin.
"""

from __future__ import annotations

from dataclasses import replace
from functools import cache

import pytest

from ..scenarios import S42_DOOR_OPENS_S, S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import CommittedCycle, committed_cycles, entries

DOOR_KELVIN_PER_MIN = -0.02
RADIATOR_TIME_CONSTANT_MIN = 60.0
TRV_SENSOR_RAD_FRACTION = 0.5
LATER_THAN_WITH_A_STEADY_SUPPLY_S = 3600.0


@cache
def _door_cycles(
    period_min: int | None, seed: int, door_kelvin_per_min: float = DOOR_KELVIN_PER_MIN
) -> tuple[CommittedCycle, ...]:
    """Return the committed cycles from the door on, with a supply on half the time.

    Without a ``period_min`` the supply is steady.
    """
    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            plant=replace(
                S42_OPEN_INTERIOR_DOOR.plant, tau_rad_min=RADIATOR_TIME_CONSTANT_MIN
            ),
            extra_disturbance_schedule=lambda t: (
                door_kelvin_per_min if t >= S42_DOOR_OPENS_S else 0.0
            ),
            trv_sensor_rad_fraction=TRV_SENSOR_RAD_FRACTION,
            heat_delivery_schedule=(
                None
                if period_min is None
                else lambda t: t / 60.0 % period_min < period_min / 2
            ),
        ),
        seed,
    )
    cycles = committed_cycles(scenario)
    assert not any(cycle.loss_found for cycle in cycles if cycle.t_s < S42_DOOR_OPENS_S)
    return tuple(cycle for cycle in cycles if cycle.t_s >= S42_DOOR_OPENS_S)


def _found_at(cycles: tuple[CommittedCycle, ...]) -> float:
    return next(cycle.t_s for cycle in cycles if cycle.loss_found)


@pytest.mark.parametrize("period_min", [20, 30, 60, 90])
@pytest.mark.parametrize("seed", range(6))
def test_the_door_is_found_once_and_stays_found(seed: int, period_min: int) -> None:
    """At most an hour later than with a steady supply."""
    cycling = _door_cycles(period_min, seed)
    steady = _door_cycles(None, seed)

    assert entries(cycle.loss_found for cycle in cycling) == 1
    assert cycling[-1].loss_found
    assert _found_at(cycling) <= _found_at(steady) + LATER_THAN_WITH_A_STEADY_SUPPLY_S


@pytest.mark.parametrize("period_min", [20, 30, 60, 90])
@pytest.mark.parametrize("seed", range(3))
def test_the_cycling_supply_alone_is_no_loss(seed: int, period_min: int) -> None:
    """The same room with its door shut."""
    cycles = _door_cycles(period_min, seed, 0.0)

    assert not any(cycle.loss_found for cycle in cycles)
