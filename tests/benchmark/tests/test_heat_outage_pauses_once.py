"""An outage reads as one pause and never as a loss, in a closed loop.

Ticket 11's runs draw the seeds 0 to 3. Over the seeds 0 to 23 the same runs
gave 9 false losses in 216, all of them in the tight room, and up to 6 pauses in
one outage. The seeds here are the ones that failed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch

from ..plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P90,
    PlantParams,
)
from ..scenarios import S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import committed_cycles, entries

HOUR_S = 3600.0
SUPPLY_STOPS_S = 10 * HOUR_S

rooms = pytest.mark.parametrize(
    "plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PROFILE_MEASURED_P90]
)
trvs = pytest.mark.parametrize("trv_sensor_rad_fraction", [0.1, 0.25, 0.5])
draws = pytest.mark.parametrize("seed", [7, 10, 12, 14])


def _assert_one_pause_and_no_loss(
    plant: PlantParams,
    trv_sensor_rad_fraction: float,
    seed: int,
    *,
    hours: int,
    target: Callable[[float], float] = lambda _: 21.0,
) -> None:
    """Run an outage of ``hours`` and read the watch from its start to its end."""
    supply_returns_s = SUPPLY_STOPS_S + hours * HOUR_S
    cycles = committed_cycles(
        realised(
            replace(
                S42_OPEN_INTERIOR_DOOR,
                name="heat_outage_that_pauses_once",
                plant=plant,
                duration_minutes=round(supply_returns_s / 60.0) + 120,
                setpoint_schedule=target,
                extra_disturbance_schedule=None,
                heat_delivery_schedule=lambda t: (
                    not SUPPLY_STOPS_S <= t < supply_returns_s
                ),
                trv_sensor_rad_fraction=trv_sensor_rad_fraction,
            ),
            seed,
        )
    )
    outage = [
        cycle for cycle in cycles if SUPPLY_STOPS_S <= cycle.t_s < supply_returns_s
    ]

    assert outage[0].reference_learned
    assert not any(cycle.loss_found for cycle in cycles)
    assert entries(cycle.watch is ParasiticLossWatch.PAUSED for cycle in outage) == 1
    assert outage[-1].watch is ParasiticLossWatch.PAUSED


@rooms
@trvs
@draws
def test_a_supply_that_stops_under_an_open_valve(
    seed: int, trv_sensor_rad_fraction: float, plant: PlantParams
) -> None:
    """The radiator is hot and the room held at 21 °C when the supply stops."""
    _assert_one_pause_and_no_loss(plant, trv_sensor_rad_fraction, seed, hours=4)


@rooms
@trvs
@draws
def test_a_valve_that_opens_onto_a_cold_radiator(
    seed: int, trv_sensor_rad_fraction: float, plant: PlantParams
) -> None:
    """The target goes back from 20 to 21 °C an hour into the outage."""
    _assert_one_pause_and_no_loss(
        plant,
        trv_sensor_rad_fraction,
        seed,
        hours=6,
        target=lambda t: 20.0 if 8 * HOUR_S <= t < 11 * HOUR_S else 21.0,
    )
