"""A day of ordinary heating leaves the sustained loss watch alone, in a closed loop.

Every heating start opens the valve onto a cold radiator. A watch that paused
for each of them changed 7 to 12 times in a day without any loss. The rooms
heat, set back and warm up again on a daily schedule; nothing is wrong in
them. The first day teaches the heating reference, the second one is read.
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
from ..scenarios import S15_DAILY_CYCLE, realised
from .committed_cycles import committed_cycles

DAY_S = 24 * 3600.0


def _daily(schedule: Callable[[float], float]) -> Callable[[float], float]:
    """Return ``schedule`` repeated every day."""
    return lambda t: schedule(t % DAY_S)


@pytest.mark.parametrize(
    "plant", [PROFILE_MEASURED_P10, PROFILE_MEASURED_P50, PROFILE_MEASURED_P90]
)
@pytest.mark.parametrize("trv_sensor_rad_fraction", [0.1, 0.25, 0.5])
def test_a_day_without_a_loss_shows_no_pause_for_missing_heat(
    trv_sensor_rad_fraction: float, plant: PlantParams
) -> None:
    """A pause of the no-heat detector, which has a question of its own, is left out."""
    scenario = realised(
        replace(
            S15_DAILY_CYCLE,
            name="two_quiet_days",
            plant=plant,
            duration_minutes=2 * 24 * 60,
            setpoint_schedule=_daily(S15_DAILY_CYCLE.setpoint_schedule),
            outdoor_schedule=_daily(S15_DAILY_CYCLE.outdoor_schedule),
            anomaly_detection=True,
            trv_sensor_rad_fraction=trv_sensor_rad_fraction,
        ),
        0,
    )

    cycles = committed_cycles(scenario)

    second_day = [cycle for cycle in cycles if cycle.t_s >= DAY_S]
    assert second_day[0].reference_learned
    assert not any(cycle.loss_found for cycle in cycles)
    assert not any(
        cycle.watch is ParasiticLossWatch.PAUSED and not cycle.no_heat_in_question
        for cycle in second_day
    )
