"""Sustained heat loss in a closed loop with a room sensor that reports 0.1 K steps.

The detector of ticket 02 read the room's cooling from a slope over three
minutes. A 0.1 K room sensor makes that slope flip sign within the dwell, so
a loss the heating could not cover was never found, and the pause it read
from one cycle's demand and delivery flickered while the radiator heated.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.core.desired import AnomalyCode
from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)

from ..adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from ..runner import run_scenario, run_scenario_with_series
from ..scenarios import S40_BOILER_OUTAGE, S42_OPEN_INTERIOR_DOOR, ScenarioConfig

LOSS_START_SECONDS = 60 * 60.0
LOSS_MINUTES = 6 * 60


def _door(loss_kelvin_per_min: float, trv_sensor_rad_fraction: float):
    """Return S42 with ``loss_kelvin_per_min`` from minute 60 on, for 6 hours."""
    return replace(
        S42_OPEN_INTERIOR_DOOR,
        duration_minutes=60 + LOSS_MINUTES,
        extra_disturbance_schedule=lambda t: (
            loss_kelvin_per_min if t >= LOSS_START_SECONDS else 0.0
        ),
        trv_sensor_rad_fraction=trv_sensor_rad_fraction,
    )


def _entries(flags: Iterable[bool]) -> int:
    """Count the times ``flags`` turns from false to true."""
    count = 0
    before = False
    for flag in flags:
        if flag and not before:
            count += 1
        before = flag
    return count


def _watches_of_the_run(scenario: ScenarioConfig) -> list[ParasiticLossWatch | None]:
    """Run ``scenario`` and return the loss watch of each cycle after the loss starts.

    The day of holding before the run has a tracker of its own; the list
    keeps the cycles of the scored run only.
    """
    cycles: list[tuple[float, ParasiticLossWatch | None]] = []
    commit = AnomalyEvidenceTracker.commit_cycle

    def _spy(tracker, snapshot, anomaly_state, **readings):
        commit(tracker, snapshot, anomaly_state, **readings)
        if cycles and snapshot.now_monotonic < cycles[-1][0]:
            cycles.clear()
        cycles.append((snapshot.now_monotonic, tracker.parasitic_loss_watch))

    with patch.object(AnomalyEvidenceTracker, "commit_cycle", _spy):
        run_scenario(MpcV2ProductionAdapter(), scenario)
    return [watch for t, watch in cycles if t >= LOSS_START_SECONDS]


@pytest.mark.parametrize("loss_kelvin_per_min", [-0.06, -0.1])
def test_a_loss_the_heating_cannot_cover_is_found_once_in_six_hours(
    loss_kelvin_per_min: float,
) -> None:
    """The valve opens fully, the room still falls, and the loss is found once.

    The TRV reads a quarter of the radiator's excess, as in the other fault
    scenarios. At the default tenth, a fully heated radiator reads 2.9 K
    above the room: the no-heat detector then sees no heat, suspects a
    supply failure and pauses the watch, as it must.
    """
    scenario = _door(
        loss_kelvin_per_min,
        trv_sensor_rad_fraction=S40_BOILER_OUTAGE.trv_sensor_rad_fraction,
    )
    _, series = run_scenario_with_series(MpcV2ProductionAdapter(), scenario)
    assert series is not None
    found = [
        AnomalyCode.SUSTAINED_PARASITIC_LOSS.value in codes
        for t, codes in zip(series.t_s, series.anomalies, strict=True)
        if t >= LOSS_START_SECONDS
    ]
    assert _entries(found) == 1


def test_a_door_the_heating_makes_up_for_pauses_the_watch_once_at_most() -> None:
    """Six hours of normal heating against a door pause the watch once at most.

    The radiator reads less than 3 K above the room and warms slowly in some
    cycles while it heats. Ticket 02 read that as heat asked and not
    delivered and paused the watch 25 times.
    """
    scenario = _door(
        -0.015, trv_sensor_rad_fraction=S42_OPEN_INTERIOR_DOOR.trv_sensor_rad_fraction
    )
    watches = _watches_of_the_run(scenario)
    assert watches
    assert _entries(watch is ParasiticLossWatch.PAUSED for watch in watches) <= 1
