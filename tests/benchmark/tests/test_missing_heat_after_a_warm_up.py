"""A warm-up ends the pause for missing heat next to a TRV that cannot show heat.

A rising target opens the valve onto a cold radiator, and the no-heat detector
suspects the supply for a moment. That suspicion opened the pause, and only a
TRV that warms or stands above the room could end it. A wall thermostat reads
the room, and some TRVs read less than the room: with them the watch read
`paused` until the valve shut, and an open door was never found.

The same rise is still in the cooling window when the supply stops soon after
the warm-up. It is no sign of heat then.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch

from .. import runner
from ..plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P90,
    PROFILE_UNDERFLOOR,
    PlantParams,
)
from ..scenarios import S42_OPEN_INTERIOR_DOOR, realised
from .committed_cycles import CommittedCycle, committed_cycles, entries

HOUR_S = 3600.0
TARGET = 21.0
SET_BACK_S = 8 * HOUR_S
WARM_UP_S = 14 * HOUR_S
DOOR_OPENS_S = WARM_UP_S + 8 * HOUR_S
DOOR_KELVIN_PER_MIN = -0.02


def _run(
    plant: PlantParams,
    seed: int,
    *,
    hours: int,
    target: Callable[[float], float],
    door: Callable[[float], float] | None = None,
    supply: Callable[[float], bool] | None = None,
    trv_sensor_rad_fraction: float = 0.0,
    trv_offset: float = 0.0,
) -> list[CommittedCycle]:
    """Return the committed cycles of a room whose TRV reads ``trv_offset`` too much."""
    reading = runner.trv_sensor_reading

    def _offset_reading(*args: float, **resolution: float) -> float:
        return reading(*args, **resolution) + trv_offset

    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            name="missing_heat_after_a_warm_up",
            plant=plant,
            duration_minutes=hours * 60,
            setpoint_schedule=target,
            extra_disturbance_schedule=door,
            heat_delivery_schedule=supply,
            trv_sensor_rad_fraction=trv_sensor_rad_fraction,
        ),
        seed,
    )
    with patch.object(runner, "trv_sensor_reading", _offset_reading):
        return committed_cycles(scenario)


def _paused(cycles: list[CommittedCycle]) -> list[CommittedCycle]:
    return [cycle for cycle in cycles if cycle.watch is ParasiticLossWatch.PAUSED]


@pytest.mark.parametrize("plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50])
@pytest.mark.parametrize("trv_offset", [0.0, -3.0])
@pytest.mark.parametrize("seed", range(8))
def test_a_door_hours_after_a_warm_up_is_found(
    seed: int, trv_offset: float, plant: PlantParams
) -> None:
    """The target rises from 19.5 to 21 °C, and a door opens eight hours later.

    The pause has ended before the room reaches its target, and the door is
    found within an hour.
    """
    cycles = _run(
        plant,
        seed,
        hours=24,
        target=lambda t: 19.5 if SET_BACK_S <= t < WARM_UP_S else TARGET,
        door=lambda t: DOOR_KELVIN_PER_MIN if t >= DOOR_OPENS_S else 0.0,
        trv_offset=trv_offset,
    )
    warm_up = [cycle for cycle in cycles if WARM_UP_S <= cycle.t_s < DOOR_OPENS_S]
    at_target_s = next(
        cycle.t_s
        for cycle in warm_up
        if cycle.room_temperature is not None and cycle.room_temperature >= TARGET
    )

    assert all(cycle.t_s < at_target_s for cycle in _paused(warm_up))
    assert not any(cycle.loss_found for cycle in warm_up)
    found_s = next(
        cycle.t_s for cycle in cycles if cycle.t_s >= DOOR_OPENS_S and cycle.loss_found
    )
    assert found_s <= DOOR_OPENS_S + HOUR_S


@pytest.mark.parametrize("trv_offset", [0.0, -3.0])
@pytest.mark.parametrize("seed", range(4))
def test_slow_floor_heating_ends_the_pause_of_its_warm_up(
    seed: int, trv_offset: float
) -> None:
    """The room rises by 0.7 K at no more than 0.005 K/min."""
    cycles = _run(
        PROFILE_UNDERFLOOR,
        seed,
        hours=20,
        target=lambda t: 20.3 if SET_BACK_S <= t < WARM_UP_S else TARGET,
        trv_offset=trv_offset,
    )
    two_hours_later = [cycle for cycle in cycles if cycle.t_s >= WARM_UP_S + 2 * HOUR_S]

    assert not _paused(two_hours_later)


@pytest.mark.parametrize(
    "plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PROFILE_MEASURED_P90]
)
@pytest.mark.parametrize("trv_sensor_rad_fraction", [0.1, 0.25, 0.5])
@pytest.mark.parametrize("warm_up_minutes", [30, 60])
@pytest.mark.parametrize("seed", range(4))
def test_an_outage_soon_after_a_warm_up_pauses_once_and_is_no_loss(
    seed: int, warm_up_minutes: int, trv_sensor_rad_fraction: float, plant: PlantParams
) -> None:
    """The supply stops while the cooling window still holds the rise."""
    supply_stops_s = 10 * HOUR_S
    supply_returns_s = 16 * HOUR_S
    warm_up_s = supply_stops_s - warm_up_minutes * 60.0
    cycles = _run(
        plant,
        seed,
        hours=18,
        target=lambda t: 19.5 if 4 * HOUR_S <= t < warm_up_s else TARGET,
        supply=lambda t: not supply_stops_s <= t < supply_returns_s,
        trv_sensor_rad_fraction=trv_sensor_rad_fraction,
    )
    outage = [
        cycle for cycle in cycles if supply_stops_s <= cycle.t_s < supply_returns_s
    ]

    assert not any(cycle.loss_found for cycle in cycles)
    assert entries(cycle.watch is ParasiticLossWatch.PAUSED for cycle in outage) == 1
    assert outage[-1].watch is ParasiticLossWatch.PAUSED
