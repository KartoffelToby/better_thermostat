"""A found door clears once it closes, and no sooner than the cooling window allows.

The room's cooling is read over a window of up to 90 minutes, so the
evidence cannot say a loss is gone faster than that window: a found loss
that cleared 15 minutes after its evidence paused was found a second time
once the window read it again (the sweep run of a -0.03 K/min door, TRV
fraction 0.25, seed 1). A found loss recovers over 90 minutes, so
`detected` and the hold on learning last at least that long after a door
closes.

A found loss holds learning, and MPC v2 then holds its disturbance: the
observer keeps reading the door after it closed. The heating that made up
for the door then lifts the room above its target, and a room above its
target is no loss the heating makes up for. Without that rule a found door
stayed found for hours after it closed.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ..scenarios import S42_DOOR_OPENS_S, S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import committed_cycles, entries

DOOR_KELVIN_PER_MIN = (-0.008, -0.010, -0.0125, -0.015, -0.02, -0.03)
COOLING_WINDOW_SPAN_S = 90 * 60.0
DOOR_CLOSES_S = 11 * 3600.0
RUN_ENDS_S = 15 * 3600.0


@pytest.mark.parametrize("door_kelvin_per_min", DOOR_KELVIN_PER_MIN)
@pytest.mark.parametrize("trv_sensor_rad_fraction", [0.1, 0.25])
@pytest.mark.parametrize("seed", range(4))
def test_a_found_door_clears_no_sooner_than_the_cooling_window_after_it_closed(
    seed: int, trv_sensor_rad_fraction: float, door_kelvin_per_min: float
) -> None:
    """The door opens at 8 h and closes at 11 h; the run ends at 15 h.

    The loss is found once. It is still found 90 minutes after the door
    closed, and it has cleared before the run ends.
    """
    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            duration_minutes=round(RUN_ENDS_S / 60.0),
            extra_disturbance_schedule=lambda t: (
                door_kelvin_per_min if S42_DOOR_OPENS_S <= t < DOOR_CLOSES_S else 0.0
            ),
            trv_sensor_rad_fraction=trv_sensor_rad_fraction,
        ),
        seed,
    )

    cycles = committed_cycles(scenario)
    found = [cycle.t_s for cycle in cycles if cycle.loss_found]

    assert entries(cycle.loss_found for cycle in cycles) == 1
    assert found[-1] >= DOOR_CLOSES_S + COOLING_WINDOW_SPAN_S
    assert not cycles[-1].loss_found
