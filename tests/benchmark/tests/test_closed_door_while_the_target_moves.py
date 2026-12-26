"""A door that closed can stay found while the target keeps moving, and no longer.

A found loss freezes the disturbance of MPC v2, so the observer keeps reading
the door after it closed. What ends the finding is the room: it stands above
its target. A target change makes the slope of the room unknown for an hour,
and an unknown slope is no news about a found loss. With a change every 45
minutes the slope is never known, and a room that is below every second target
then keeps the finding alive.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ..plant import PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PlantParams
from ..scenarios import S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import committed_cycles, entries

HOUR_S = 3600.0
TARGET = 21.0
DOOR_KELVIN_PER_MIN = -0.02
DOOR_OPENS_S = 10 * HOUR_S
DOOR_CLOSES_S = 16 * HOUR_S
TARGET_RESTS_S = 22 * HOUR_S
TARGET_CHANGES_EVERY_S = 45 * 60.0
CONTROL_CYCLE_S = 300.0


@pytest.mark.parametrize("plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50])
@pytest.mark.parametrize("raised_by", [0.3, 1.0])
@pytest.mark.parametrize("seed", range(4))
def test_the_finding_ends_at_the_latest_when_the_target_rests(
    seed: int, raised_by: float, plant: PlantParams
) -> None:
    """The target rises and falls back every 45 minutes for six hours after the door closed."""

    def _target(t: float) -> float:
        if not DOOR_CLOSES_S <= t < TARGET_RESTS_S:
            return TARGET
        raised = int((t - DOOR_CLOSES_S) // TARGET_CHANGES_EVERY_S) % 2 == 0
        return TARGET + raised_by if raised else TARGET

    cycles = committed_cycles(
        realised(
            replace(
                S42_OPEN_INTERIOR_DOOR,
                name="target_moves_after_the_door_closed",
                plant=plant,
                duration_minutes=26 * 60,
                setpoint_schedule=_target,
                extra_disturbance_schedule=lambda t: (
                    DOOR_KELVIN_PER_MIN if DOOR_OPENS_S <= t < DOOR_CLOSES_S else 0.0
                ),
                trv_sensor_rad_fraction=0.25,
            ),
            seed,
        )
    )

    assert entries(cycle.loss_found for cycle in cycles) == 1
    last_found_s = max(cycle.t_s for cycle in cycles if cycle.loss_found)
    assert DOOR_CLOSES_S < last_found_s <= TARGET_RESTS_S + CONTROL_CYCLE_S
