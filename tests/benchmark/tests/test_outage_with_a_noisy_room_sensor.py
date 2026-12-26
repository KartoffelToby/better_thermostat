"""An outage in a cold room is found whatever the noise of the room sensor, in a closed loop.

The dwell of the no-heat detector is up to 80 minutes long, and a noisy sensor
steps up now and then even in a room that falls. While a suspicion ended at a
slope of 0.0015 K/min, each such step started the dwell again: 1 of 48 outages
of six hours was missed at 0.02 K of noise and 9 of 48 at 0.04 K.

Each group of twelve runs is held to what the detector gave that had one limit
of 0.005 K/min for all of it: 0 and 1 of 48 missed, and medians of 85.5 and 90
minutes over the groups of each noise. A suspicion starts later than it did
there, so a run can lose a control cycle.
"""

from __future__ import annotations

from dataclasses import replace
from statistics import median

import pytest

from ..plant import PROFILE_MEASURED_P50, PROFILE_MEASURED_P90, PlantParams
from ..scenarios import S42_OPEN_INTERIOR_DOOR, realised
from ..sensor import SensorParams
from .committed_cycles import committed_cycles

HOUR_S = 3600.0
OUTAGE_STARTS_S = 10 * HOUR_S
OUTAGE_MINUTES = 6 * 60
CONTROL_CYCLE_MINUTES = 5
USUAL_NOISE = SensorParams(
    sample_interval_s=60.0,
    noise_std_K=0.02,
    thermal_lag_s=90.0,
    resolution_K=0.1,
    report_threshold_K=0.1,
)
TWICE_THE_NOISE = replace(USUAL_NOISE, noise_std_K=0.04, report_threshold_K=0.0)


def _found_after_minutes(
    plant: PlantParams, outdoor_temperature: float, sensor: SensorParams, seed: int
) -> float | None:
    """Return when an outage in a room 1.5 K below its target is found, if it is."""
    scenario = realised(
        replace(
            S42_OPEN_INTERIOR_DOOR,
            name="nh",
            plant=plant,
            duration_minutes=round(OUTAGE_STARTS_S / 60.0) + OUTAGE_MINUTES,
            extra_disturbance_schedule=None,
            outdoor_schedule=lambda _: outdoor_temperature,
            setpoint_schedule=lambda t: (
                19.5 if 6 * HOUR_S <= t < OUTAGE_STARTS_S else 21.0
            ),
            heat_delivery_schedule=lambda t: t < OUTAGE_STARTS_S,
            trv_sensor_rad_fraction=0.25,
            sensor_params=sensor,
        ),
        seed,
    )
    return next(
        (
            (cycle.t_s - OUTAGE_STARTS_S) / 60.0
            for cycle in committed_cycles(scenario)
            if cycle.t_s >= OUTAGE_STARTS_S and cycle.no_heat_found
        ),
        None,
    )


@pytest.mark.parametrize(
    ("sensor", "plant", "outdoor_temperature", "missed_before", "median_before"),
    [
        (USUAL_NOISE, PROFILE_MEASURED_P50, 2.0, 0, 81.0),
        (USUAL_NOISE, PROFILE_MEASURED_P50, 8.0, 0, 83.5),
        (USUAL_NOISE, PROFILE_MEASURED_P90, 2.0, 0, 81.25),
        (USUAL_NOISE, PROFILE_MEASURED_P90, 8.0, 0, 90.0),
        (TWICE_THE_NOISE, PROFILE_MEASURED_P50, 2.0, 0, 83.5),
        (TWICE_THE_NOISE, PROFILE_MEASURED_P50, 8.0, 1, 109.5),
        (TWICE_THE_NOISE, PROFILE_MEASURED_P90, 2.0, 0, 85.75),
        (TWICE_THE_NOISE, PROFILE_MEASURED_P90, 8.0, 0, 139.5),
    ],
)
def test_noise_neither_hides_nor_delays_an_outage(
    sensor: SensorParams,
    plant: PlantParams,
    outdoor_temperature: float,
    missed_before: int,
    median_before: float,
) -> None:
    """Twelve draws of the noise per room, sensor and outdoor temperature."""
    found = [
        _found_after_minutes(plant, outdoor_temperature, sensor, seed)
        for seed in range(12)
    ]

    assert found.count(None) <= missed_before
    assert (
        median(OUTAGE_MINUTES if minutes is None else minutes for minutes in found)
        <= median_before + CONTROL_CYCLE_MINUTES
    )
