"""A heat supply that stops under an open valve is no sustained loss, in a closed loop.

The radiator is hot and the room held when the supply stops, as at the start
of a boiler's night setback. For the next hour the TRV still stands above
the room, and the room's slope still spans the time it was heated, so both
read as heat that arrives. Without the rule 31 of these 36 runs report a loss.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ..plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P90,
    PlantParams,
)
from ..scenarios import S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import committed_cycles

SUPPLY_STOPS_S = 10 * 3600.0
RUN_ENDS_S = 14 * 3600.0


@pytest.mark.parametrize(
    "plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PROFILE_MEASURED_P90]
)
@pytest.mark.parametrize("trv_sensor_rad_fraction", [0.1, 0.25, 0.5])
@pytest.mark.parametrize("seed", range(4))
def test_four_hours_without_heat_give_no_loss(
    seed: int, trv_sensor_rad_fraction: float, plant: PlantParams
) -> None:
    """The room is held at 21 °C, the reference is learned, then the supply stops."""
    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            name="heat_outage_under_an_open_valve",
            plant=plant,
            duration_minutes=round(RUN_ENDS_S / 60.0),
            extra_disturbance_schedule=None,
            heat_delivery_schedule=lambda t: t < SUPPLY_STOPS_S,
            trv_sensor_rad_fraction=trv_sensor_rad_fraction,
        ),
        seed,
    )

    cycles = committed_cycles(scenario)

    before = [cycle for cycle in cycles if cycle.t_s < SUPPLY_STOPS_S]
    assert before[-1].reference_learned
    assert not any(cycle.loss_found for cycle in cycles)
