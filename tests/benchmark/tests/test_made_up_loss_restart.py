"""A found door the heating makes up for survives a restart of Home Assistant.

The store keeps the learned heating shortfall. The kernel's anomaly state
and the tracker's disturbance baseline live in RAM only, so the restarted
thermostat has to find the door again. The review of ticket 08 found the
door lost for good after a restart: the shortfall learned it as usual in
the hour the watch read `paused`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ..scenarios import S42_DOOR_OPENS_S, S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import committed_cycles

RESTART_S = 10 * 3600.0
DOOR_CLOSES_S = 16 * 3600.0
FOUND_AGAIN_WITHIN_S = 2 * 3600.0


@pytest.mark.parametrize("trv_sensor_rad_fraction", [0.1, 0.25])
@pytest.mark.parametrize("seed", range(8))
def test_a_found_door_is_found_again_after_a_restart_and_stays_found(
    seed: int, trv_sensor_rad_fraction: float
) -> None:
    """The door opens at 8 h, Home Assistant restarts at 10 h, the door closes at 16 h.

    Within 2 hours of the restart the loss is found again, and it stays
    found until the door closes.
    """
    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            duration_minutes=round(DOOR_CLOSES_S / 60.0),
            controller_restart_t_s=RESTART_S,
            trv_sensor_rad_fraction=trv_sensor_rad_fraction,
        ),
        seed,
    )

    cycles = committed_cycles(scenario)

    assert any(
        cycle.loss_found
        for cycle in cycles
        if S42_DOOR_OPENS_S <= cycle.t_s < RESTART_S
    )
    after_restart = [cycle for cycle in cycles if cycle.t_s >= RESTART_S]
    found_again = next(
        index for index, cycle in enumerate(after_restart) if cycle.loss_found
    )
    assert after_restart[found_again].t_s - RESTART_S <= FOUND_AGAIN_WITHIN_S
    assert all(cycle.loss_found for cycle in after_restart[found_again:])
