"""A small door that closed does not stay found because of the smaller hold limit.

A found loss freezes the disturbance, so in the room that cools slowest a door
of -0.01 K/min that was open for six hours keeps a shift between 0.004 and 0.007
K/min for long. Held down to 0.004 K/min next to steady radiators, 4 of these 16
runs stayed found for 18.5 to 20 hours after the door had closed instead of 4
to 5. The other runs stay found that long with either limit: the shift itself
stays above 0.007 K/min in them.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ..plant import PROFILE_MEASURED_P90
from ..scenarios import S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import committed_cycles

HOUR_S = 3600.0
DOOR_OPENS_S = 10 * HOUR_S
DOOR_CLOSES_S = 16 * HOUR_S
DOOR_KELVIN_PER_MIN = -0.01
ROUNDING_HOURS = 0.05


@pytest.mark.parametrize(
    ("trv_sensor_rad_fraction", "seed", "hours_with_one_limit"),
    [
        (fraction, seed, hours)
        for fraction, last_found in (
            (0.1, (4.1, 18.6, 20.0, 3.8, 18.5, 5.3, 20.0, 18.5)),
            (0.5, (18.4, 20.0, 5.0, 13.6, 18.5, 20.0, 18.5, 4.2)),
        )
        for seed, hours in enumerate(last_found, start=3)
    ],
)
def test_it_stays_found_no_longer_than_with_one_limit_for_start_and_hold(
    trv_sensor_rad_fraction: float, seed: int, hours_with_one_limit: float
) -> None:
    """``hours_with_one_limit`` was measured with a hold at 0.007 K/min."""
    cycles = committed_cycles(
        realised(
            replace(
                S42_OPEN_INTERIOR_DOOR,
                name="rel",
                plant=PROFILE_MEASURED_P90,
                duration_minutes=36 * 60,
                extra_disturbance_schedule=lambda t: (
                    DOOR_KELVIN_PER_MIN if DOOR_OPENS_S <= t < DOOR_CLOSES_S else 0.0
                ),
                trv_sensor_rad_fraction=trv_sensor_rad_fraction,
            ),
            seed,
        )
    )

    last_found_s = max(cycle.t_s for cycle in cycles if cycle.loss_found)
    assert (
        last_found_s - DOOR_CLOSES_S
    ) / HOUR_S <= hours_with_one_limit + ROUNDING_HOURS
