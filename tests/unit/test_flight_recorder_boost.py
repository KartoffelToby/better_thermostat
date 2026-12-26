"""The flight recorder carries a running boost through an export and a replay."""

from datetime import UTC, datetime
import json

import pytest

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.boost import RunningBoost
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    replay,
    state_from_dict,
)
from custom_components.better_thermostat.core.snapshot import Preset
from tests.factories import make_snapshot, make_state


def _exported(boost):
    recorder = FlightRecorder()
    snapshot, state = make_snapshot(), make_state(boost=boost)
    desired, _ = decide(snapshot, state)
    recorder.record(snapshot, state, desired)
    (entry,) = json.loads(json.dumps(recorder.export()))
    return entry, state


@pytest.mark.parametrize(
    "boost",
    [
        None,
        RunningBoost(
            started_at=datetime(2026, 1, 2, 8, 0, tzinfo=UTC),
            preset_before=Preset.ECO,
            was_below_target=True,
        ),
    ],
    ids=["no_boost", "boost"],
)
def test_the_boost_region_survives_the_export(boost):
    """A maintainer reading the download sees the boost the room was in."""
    entry, state = _exported(boost)

    assert state_from_dict(entry["state"]).boost == state.boost
    matches, _ = replay(entry)
    assert matches


def test_an_export_from_before_the_region_carries_no_boost():
    """A download of an earlier version still replays."""
    entry, _ = _exported(None)
    del entry["state"]["boost"]

    assert state_from_dict(entry["state"]).boost is None


def test_a_boost_without_a_start_is_refused():
    """A boost has a start by construction, so an export without one is broken."""
    entry, _ = _exported(None)
    entry["state"]["boost"] = {"started_at": None, "preset_before": "eco"}

    with pytest.raises(ValueError, match="started_at"):
        state_from_dict(entry["state"])
