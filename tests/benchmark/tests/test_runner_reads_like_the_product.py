"""The runner's snapshots are the snapshots the thermostat would have built.

The closed-loop tests of the detection are worth what their inputs are worth.
The runner once handed the tracker a learned rate the thermostat rounded to 0,
so every one of them passed while the product read another room. The runner
cannot import ``build_snapshot``: the key of a cached run would then cover every
controller. Here each cycle of a run is built a second time by the product.
"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.core.snapshot import WorldSnapshot
from custom_components.better_thermostat.utils import room_evidence
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from tests.snapshot_source import SnapshotSource

from .. import runner
from ..adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from ..scenarios import S15_DAILY_CYCLE

KERNEL_FIELDS = (
    "now_monotonic",
    "heat_target_temperature",
    "room_temperature",
    "room_temperature_filtered",
    "temperature_slope",
    "outdoor_temperature",
)
# The runner leaves these out: no rule of the anomaly region reads them, or, the
# opening, it holds them finer than the thermostat reports them.
NOT_READ = frozenset(
    {
        "min_temp",
        "max_temp",
        "valve_max_opening",
        "min_local_calibration",
        "max_local_calibration",
        "valve_percent",
    }
)
VALVE_PERCENT_GRID = 0.01


def _readings(snapshot: WorldSnapshot) -> dict[str, float]:
    """Return the values the anomaly region reads of ``snapshot``, by their name.

    A value that is unknown has no entry.
    """
    evidence = snapshot.thermal_evidence
    assert evidence is not None
    observer = evidence.observer
    parts: dict[str, dict[str, Any]] = {
        "room": {field: getattr(snapshot, field) for field in KERNEL_FIELDS},
        "trv": asdict(snapshot.trvs[runner.BENCH_TRV]),
        "evidence": asdict(replace(evidence, observer=None)),
        "observer": (
            {}
            if observer is None
            else asdict(replace(observer, heating_reference=None))
        ),
        "reference": (
            asdict(observer.heating_reference)
            if observer is not None and observer.heating_reference is not None
            else {}
        ),
    }
    return {
        f"{part} {name}": float(value)
        for part, values in parts.items()
        for name, value in values.items()
        if isinstance(value, bool | int | float) and name not in NOT_READ
    }


def test_each_cycle_of_a_run_is_the_products_own_snapshot() -> None:
    """A day with a setback, a warm-up and a learned rate, cycle by cycle."""
    thermostat = SnapshotSource((runner.BENCH_TRV,))
    readings: dict[str, Any] = {}
    slopes: set[float | None] = set()
    commit = AnomalyEvidenceTracker.commit_cycle

    def _read(tracker, **values):
        readings.update(values)
        return room_evidence.read_room_evidence(tracker, **values)

    def _commit(tracker, snapshot, anomaly_state, **decided):
        thermostat.anomaly_evidence = tracker
        trv = snapshot.trvs[runner.BENCH_TRV]
        product = thermostat.snapshot(
            now_monotonic=readings["now_monotonic"],
            target=snapshot.heat_target_temperature,
            room_temperature=readings["room_temperature"],
            room_temperature_filtered=readings["room_temperature_filtered"],
            temperature_slope=readings["temperature_slope"],
            heat_loss_rate=readings["heat_loss_rate"],
            cooling_time_constant_minutes=readings["cooling_time_constant_minutes"],
            outdoor_temperature=readings["outdoor_temperature"],
            trv_temperatures=readings["trv_raw_temperatures"],
            valve_percent=trv.valve_percent,
        )
        assert _readings(snapshot) == pytest.approx(
            _readings(product), rel=1e-9, abs=1e-12
        )
        assert product.trvs[runner.BENCH_TRV].valve_percent == pytest.approx(
            trv.valve_percent, abs=VALVE_PERCENT_GRID
        )
        slopes.add(snapshot.temperature_slope)
        commit(tracker, snapshot, anomaly_state, **decided)

    with (
        patch.object(runner, "read_room_evidence", _read),
        patch.object(AnomalyEvidenceTracker, "commit_cycle", _commit),
    ):
        runner.run_scenario(
            MpcV2ProductionAdapter(), replace(S15_DAILY_CYCLE, anomaly_detection=True)
        )

    assert readings["heat_loss_rate"] != 0.01
    assert any(slope is not None and 0.0 < abs(slope) < 0.005 for slope in slopes)
