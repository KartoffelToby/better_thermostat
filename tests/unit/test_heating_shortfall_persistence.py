"""The learned heating shortfall survives a restart.

The tracker needs 6 hours of heating steps before it judges a loss the
heating makes up for, so a restart must not send it back to learning. The
store keeps the shortfall and the heating time it learned from. A stored
entry is data from disk: one that is missing or cannot be read loads as a
shortfall still learning.
"""

from __future__ import annotations

import json
import math
from unittest.mock import MagicMock

import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatingShortfall,
)
from custom_components.better_thermostat.utils.state_manager import (
    RuntimeState,
    _deserialize,
    _serialize,
)
from tests.factories import (
    OBSERVER_STEP_SECONDS,
    ThermostatStandIn,
    record_observer_step,
)

LEARNED = HeatingShortfall(kelvin_per_min=-0.03, heating_seconds=25_200.0)


def _stored(shortfall: object) -> dict[str, object]:
    """Return a stored payload whose heating shortfall entry is ``shortfall``."""
    raw = json.loads(json.dumps(_serialize(RuntimeState())))
    raw["heating_shortfall"] = shortfall
    return raw


def _learned_tracker() -> AnomalyEvidenceTracker:
    """Return a tracker after 7 hours of heating steps at 60 %."""
    tracker = AnomalyEvidenceTracker()
    for index in range(1, 7 * 12 + 1):
        record_observer_step(
            tracker,
            now_monotonic=index * OBSERVER_STEP_SECONDS,
            disturbance_kelvin_per_min=tracker.disturbance_baseline_kelvin_per_min
            - 0.018,
            commanded_valve_percent=60.0,
            learning_held=False,
        )
    return tracker


def test_the_shortfall_and_its_heating_time_survive_the_round_trip() -> None:
    """What the store writes is what it reads back."""
    poisoned: list[str] = []

    restored = _deserialize(
        json.loads(json.dumps(_serialize(RuntimeState(heating_shortfall=LEARNED)))),
        poisoned=poisoned,
    )

    assert restored.heating_shortfall == LEARNED
    assert poisoned == []


def test_a_store_written_before_the_shortfall_existed_loads_as_learning() -> None:
    """An older store carries no entry, and loads without a complaint."""
    raw = _stored(None)
    del raw["heating_shortfall"]
    poisoned: list[str] = []

    restored = _deserialize(raw, poisoned=poisoned)

    assert restored.heating_shortfall == HeatingShortfall()
    assert poisoned == []


@pytest.mark.parametrize(
    "entry",
    [
        None,
        "learned",
        [],
        {"kelvin_per_min": -0.03},
        {"heating_seconds": 25_200.0},
        {"kelvin_per_min": "-0.03", "heating_seconds": 25_200.0},
        {"kelvin_per_min": True, "heating_seconds": 25_200.0},
        {"kelvin_per_min": math.nan, "heating_seconds": 25_200.0},
        {"kelvin_per_min": -0.03, "heating_seconds": math.inf},
        {"kelvin_per_min": -0.03, "heating_seconds": -1.0},
        {"kelvin_per_min": -0.5, "heating_seconds": 25_200.0},
    ],
    ids=[
        "null",
        "text",
        "list",
        "no heating time",
        "no shortfall",
        "shortfall as text",
        "shortfall as bool",
        "shortfall not a number",
        "infinite heating time",
        "negative heating time",
        "shortfall past the observer bound",
    ],
)
def test_a_malformed_entry_loads_as_learning_and_is_named(entry: object) -> None:
    """The next save replaces it; until then the shortfall learns again."""
    poisoned: list[str] = []

    restored = _deserialize(_stored(entry), poisoned=poisoned)

    assert restored.heating_shortfall == HeatingShortfall()
    assert poisoned == ["heating_shortfall"]


def test_a_restored_tracker_judges_with_the_stored_shortfall_at_once() -> None:
    """The tracker hands its shortfall out and takes it back after a restart."""
    stored = _learned_tracker().heating_shortfall
    restarted = AnomalyEvidenceTracker()

    restarted.restore_heating_shortfall(stored)

    assert restarted.heating_reference_learned
    assert restarted.heating_shortfall == stored
    assert stored.kelvin_per_min == pytest.approx(-0.03)


def test_a_restored_shortfall_still_short_of_six_hours_keeps_learning() -> None:
    """A shortfall saved in its learning phase is not learned after the restart."""
    restarted = AnomalyEvidenceTracker()

    restarted.restore_heating_shortfall(
        HeatingShortfall(kelvin_per_min=-0.03, heating_seconds=3_600.0)
    )

    assert not restarted.heating_reference_learned


def test_a_save_records_the_trackers_shortfall() -> None:
    """The thermostat hands the shortfall to the store before each save."""
    bt = ThermostatStandIn()
    bt.state_mgr = MagicMock()
    bt.heating_power = None
    bt.heat_loss_rate = None
    bt.cooling_time_constant_minutes = None
    bt.room_temperature_ema = None
    bt.temperature_slope = None
    bt._room_temperature_ema_monotonic = None
    bt.anomaly_evidence = _learned_tracker()

    BetterThermostat._record_runtime_to_state(bt)

    bt.state_mgr.record_heating_shortfall.assert_called_once_with(
        bt.anomaly_evidence.heating_shortfall
    )


def test_a_restart_hands_the_stored_shortfall_to_the_tracker() -> None:
    """Once the store is loaded, the tracker judges with the stored shortfall."""
    bt = ThermostatStandIn()
    bt.state_loaded = True
    bt.state_mgr = MagicMock()
    bt.state_mgr.heating_shortfall = LEARNED

    BetterThermostat._restore_heating_shortfall(bt)

    assert bt.anomaly_evidence.heating_reference_learned
    assert bt.anomaly_evidence.heating_shortfall == LEARNED
