"""Example at the flight recorder: the export carries the night setback region."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time
import json
from zoneinfo import ZoneInfo

import pytest

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackChange,
    SetbackWindow,
    SupplyEpisode,
)
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    replay,
    state_from_dict,
)
from tests.factories import make_snapshot, make_state

BERLIN = ZoneInfo("Europe/Berlin")


def _learned_region() -> NightSetbackState:
    return NightSetbackState(
        window=SetbackWindow(
            start=time(22, 40),
            end=time(1, 30),
            last_confirmed=datetime(2026, 12, 3, 0, 50, tzinfo=BERLIN),
        ),
        episodes=(
            SupplyEpisode(
                start=datetime(2026, 12, 1, 23, 0, tzinfo=BERLIN),
                end=datetime(2026, 12, 2, 1, 30, tzinfo=BERLIN),
            ),
            SupplyEpisode(
                start=datetime(2026, 12, 2, 22, 40, tzinfo=BERLIN),
                end=datetime(2026, 12, 3, 0, 50, tzinfo=BERLIN),
            ),
        ),
        active_episode_start=datetime(2026, 12, 3, 23, 5, tzinfo=BERLIN),
        explained=True,
        change=SetbackChange.LEARNED,
    )


def test_the_export_carries_the_region_and_the_reconstruction_returns_an_equal_state():
    state = make_state(anomaly_detection=True, night_setback=_learned_region())
    snapshot = make_snapshot(now=datetime(2026, 12, 3, 23, 30, tzinfo=BERLIN))
    desired, _ = decide(snapshot, state)
    recorder = FlightRecorder()
    recorder.record(snapshot, state, desired)

    exported = json.loads(json.dumps(recorder.export()))
    region = exported[0]["state"]["night_setback"]

    assert region["window"]["start"] == "22:40:00"
    assert region["window"]["end"] == "01:30:00"
    assert region["change"] == "learned"
    assert state_from_dict(exported[0]["state"]) == state
    assert replay(exported[0])[0]


def test_an_export_without_the_region_reconstructs_nothing_learned():
    state = make_state(anomaly_detection=True)
    snapshot = make_snapshot()
    desired, _ = decide(snapshot, state)
    recorder = FlightRecorder()
    recorder.record(snapshot, state, desired)
    exported = json.loads(json.dumps(recorder.export()))
    del exported[0]["state"]["night_setback"]

    assert state_from_dict(exported[0]["state"]) == replace(
        state, night_setback=NightSetbackState()
    )


def test_an_export_with_a_malformed_region_is_rejected():
    state = make_state(anomaly_detection=True)
    snapshot = make_snapshot()
    desired, _ = decide(snapshot, state)
    recorder = FlightRecorder()
    recorder.record(snapshot, state, desired)
    exported = json.loads(json.dumps(recorder.export()))
    exported[0]["state"]["night_setback"]["explained"] = "yes"

    with pytest.raises(ValueError, match="expected a bool"):
        state_from_dict(exported[0]["state"])
