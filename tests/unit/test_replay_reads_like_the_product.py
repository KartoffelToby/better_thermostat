"""The replay command reads a recorded value the way the thermostat reads it.

The replay handed the learned rate to the evidence tracker as it was recorded,
while the thermostat rounded it to 0 on the way. The replay counted a room the
thermostat never saw.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from scripts import replay_source_classification
from tests.snapshot_source import SnapshotSource
from tests.unit.test_replay_source_classification import (
    CLIMATE,
    DISTURBANCE,
    climate_row,
    disturbance_series,
    write_export,
)

OUTDOOR = "sensor.outdoor_temperature"
INSULATION = "sensor.room_insulation"
TRV = "climate.trv"
ROOM_TEMPERATURE = 20.437


def _expected_by_the_replay(
    tmp_path: Path, *, rate: float, time_constant: float, outdoor: float
) -> float | None:
    """Return the passive slope the command expects of the one recorded cycle."""
    climate = climate_row(timedelta())
    climate["attributes"] = {
        "hvac_action": "idle",
        "current_temperature": ROOM_TEMPERATURE,
        "heat_loss": rate,
    }
    outdoors = climate_row(timedelta(), state=str(outdoor))
    outdoors["entity_id"] = OUTDOOR
    insulation = climate_row(timedelta(), state="good")
    insulation["entity_id"] = INSULATION
    insulation["attributes"] = {"time_constant_minutes": time_constant}
    export = write_export(
        tmp_path, disturbance_series([0.0]), [climate], [outdoors], [insulation]
    )
    expected: list[float | None] = []
    commit = AnomalyEvidenceTracker.commit_cycle

    def _spy(tracker, snapshot, anomaly_state, **readings):
        assert snapshot.thermal_evidence is not None
        expected.append(snapshot.thermal_evidence.expected_passive_slope_kelvin_per_min)
        commit(tracker, snapshot, anomaly_state, **readings)

    with patch.object(AnomalyEvidenceTracker, "commit_cycle", _spy):
        exit_code = replay_source_classification.main(
            [
                str(export),
                "--disturbance",
                DISTURBANCE,
                "--climate",
                CLIMATE,
                "--outdoor",
                OUTDOOR,
                "--insulation",
                INSULATION,
            ]
        )
    assert exit_code == 0
    return expected[0]


@pytest.mark.parametrize("rate", [0.0013, 0.0024, 0.0049])
@pytest.mark.parametrize("time_constant", [612.34, 1601.7, 2000.0])
def test_the_replay_expects_the_passive_slope_the_thermostat_expects(
    tmp_path: Path, rate: float, time_constant: float
) -> None:
    """From the same rate, time constant, room and outdoor temperature."""
    snapshot = SnapshotSource((TRV,)).snapshot(
        now_monotonic=1000.0,
        target=20.0,
        room_temperature=ROOM_TEMPERATURE,
        heat_loss_rate=rate,
        cooling_time_constant_minutes=time_constant,
        trv_temperatures={TRV: 20.0},
        valve_percent=0.0,
        outdoor_temperature=4.873,
    )
    assert snapshot.thermal_evidence is not None

    assert (
        _expected_by_the_replay(
            tmp_path, rate=rate, time_constant=time_constant, outdoor=4.873
        )
        == snapshot.thermal_evidence.expected_passive_slope_kelvin_per_min
    )
