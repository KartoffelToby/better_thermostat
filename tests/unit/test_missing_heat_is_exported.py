"""The export of the kernel carries every slot of the anomaly region.

A slot the recorder leaves out is silently clear after a replay, and a
diagnostics download then cannot show why the sustained loss watch paused.
"""

from __future__ import annotations

from dataclasses import fields
import json

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    state_from_dict,
)
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from tests.factories import make_snapshot, make_state

PAUSED_BY_MISSING_HEAT = AnomalyState(
    missing_heat=FaultSlot(phase=FaultPhase.RECOVERING, since=900.0, active_since=400.0)
)


def _exported_state(anomaly: AnomalyState):
    """Return the kernel state with ``anomaly`` as the flight recorder exports it."""
    recorder = FlightRecorder()
    snapshot, state = make_snapshot(), make_state(anomaly=anomaly)
    recorder.record(snapshot, state, decide(snapshot, state)[0])
    return json.loads(json.dumps(recorder.export()))[0]["state"]


def test_the_slot_survives_the_export() -> None:
    """The region read back equals the one recorded."""
    exported = _exported_state(PAUSED_BY_MISSING_HEAT)

    assert state_from_dict(exported).anomaly == PAUSED_BY_MISSING_HEAT


def test_the_export_leaves_no_field_of_the_region_out() -> None:
    """A field added to the region has to be added to its export."""
    exported = _exported_state(AnomalyState())["anomaly"]

    assert set(exported) == {field.name for field in fields(AnomalyState)}


def test_an_export_from_before_the_slot_reads_as_clear() -> None:
    """An older recording knows nothing of missing heat."""
    exported = _exported_state(PAUSED_BY_MISSING_HEAT)
    del exported["anomaly"]["missing_heat"]

    assert state_from_dict(exported).anomaly == AnomalyState()


def test_the_diagnostics_show_the_slot() -> None:
    """The anomaly section of a diagnostics download names it next to the faults."""
    tracker = AnomalyEvidenceTracker()
    tracker.commit_cycle(
        make_snapshot(),
        PAUSED_BY_MISSING_HEAT,
        addressed_trvs=(),
        anomaly_detection=True,
    )

    assert tracker.export()["slots"]["missing_heat"] == {
        "phase": "recovering",
        "since": 900.0,
        "active_since": 400.0,
    }
