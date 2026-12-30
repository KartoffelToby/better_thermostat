"""A heating shortfall read back from the store moves no faster than a learned one.

The store keeps the shortfall and its heating time, not the weight of the
openings it learned from; the tracker gives a restored shortfall the
weight its heating time implies. A learned shortfall moves at most
0.01 K/min per hour of heating, and that holds from the first heating step
the restored shortfall learns from: the restart is no way around the limit.
"""

from __future__ import annotations

import json

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.state_manager import (
    RuntimeState,
    _deserialize,
    _serialize,
)
from tests.heated_room import CYCLE_SECONDS, TARGET, HeatedRoom, Watch

MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR = 0.01
HOLDING_VALVE_PERCENT = 40.0
OBSERVER_FLOOR_KELVIN_PER_MIN = -0.05


def _restarted_room() -> HeatedRoom:
    """Return a learned room after a restart, its shortfall read back from the store.

    The room is held at its target until its watch reads `monitoring`
    again, from when on the shortfall learns.
    """
    room = HeatedRoom().learn()
    stored = json.loads(
        json.dumps(
            _serialize(RuntimeState(heating_shortfall=room.tracker.heating_shortfall))
        )
    )
    room.tracker = AnomalyEvidenceTracker()
    room.tracker.restore_heating_shortfall(_deserialize(stored).heating_shortfall)
    room.state = an.AnomalyState()
    room.run(
        2.0,
        valve_percent=lambda _: HOLDING_VALVE_PERCENT,
        room_temperature=lambda _: TARGET,
    )
    assert room.tracker.heating_reference_learned
    assert room.watches[-1] is Watch.MONITORING
    return room


def test_one_heating_step_after_a_restore_moves_the_shortfall_by_its_limit_at_most() -> (
    None
):
    """The observer reads its floor for one step; the shortfall moves by the limit.

    Without the limit that step alone would carry the restored shortfall
    further than an hour of heating may.
    """
    room = _restarted_room()
    before = room.tracker.heating_shortfall_kelvin_per_min

    room.cycle(
        valve_percent=HOLDING_VALVE_PERCENT,
        disturbance_kelvin_per_min=OBSERVER_FLOOR_KELVIN_PER_MIN,
    )
    moved = before - room.tracker.heating_shortfall_kelvin_per_min

    assert 0.0 < moved <= MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR * CYCLE_SECONDS / 3600.0
