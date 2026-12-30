"""How far a TRV reads below its highest temperature of the last hour.

A radiator that gets no more heat stays hot for a while. Its TRV shows that
only over the steps of its own sensor, which are 0.6 K and up to 25 minutes
apart in the measured home, so the drop is read over an hour.
"""

from __future__ import annotations

from homeassistant.core import State

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import TrvReported
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.snapshot import build_snapshot
from tests.factories import make_bt, make_snapshot

TRV = "climate.trv1"


def _tracker(readings: dict[int, float | None]) -> AnomalyEvidenceTracker:
    """Return a tracker that committed ``readings`` by minute."""
    tracker = AnomalyEvidenceTracker()
    for minute, temperature in readings.items():
        tracker.commit_cycle(
            make_snapshot(
                now_monotonic=minute * 60.0,
                trvs={TRV: TrvReported(entity_id=TRV, raw_temperature=temperature)},
            ),
            an.AnomalyState(),
            addressed_trvs=(TRV,),
        )
    return tracker


def _drop(
    tracker: AnomalyEvidenceTracker, minute: int, now: float | None
) -> float | None:
    """Return the drop of a TRV that reads ``now`` at ``minute``."""
    return tracker.trv_temperature_drops(
        now_monotonic=minute * 60.0, trv_raw_temperatures={TRV: now}
    )[TRV]


def test_the_drop_is_read_from_the_highest_reading_of_the_last_hour() -> None:
    """The radiator warmed, then cooled by 1.2 K."""
    tracker = _tracker({0: 24.0, 10: 25.8, 20: 25.2})

    assert _drop(tracker, 30, 24.6) == 1.2


def test_a_reading_older_than_an_hour_no_longer_counts() -> None:
    """The radiator settled an hour ago: it stands, it does not cool."""
    tracker = _tracker({0: 28.0, 30: 24.6, 60: 24.6})

    assert _drop(tracker, 61, 24.6) == 0.0


def test_a_radiator_that_warms_has_no_drop() -> None:
    """The present reading is the highest one."""
    assert _drop(_tracker({0: 24.0}), 5, 25.0) == 0.0


def test_a_trv_without_a_reading_has_no_known_drop() -> None:
    """Nothing is read now, or nothing was read before."""
    assert _drop(_tracker({0: 24.0}), 5, None) is None
    assert _drop(_tracker({0: None}), 5, 24.0) is None


def test_a_reset_forgets_the_readings() -> None:
    """The tracker starts again without a history."""
    tracker = _tracker({0: 28.0})
    tracker.reset()

    assert _drop(tracker, 5, 24.0) is None


def test_the_snapshot_carries_the_drop_of_each_trv() -> None:
    """The kernel reads the drop from the snapshot the thermostat builds."""
    bt = make_bt(trv_ids=(TRV,))
    bt.hass.states.get.return_value = State(TRV, "heat")
    bt.clock = FakeClock(monotonic_value=300.0)
    bt.room_temperature_filtered = 20.0
    bt.temperature_slope = 0.0
    bt.cool_target_temperature = None
    bt.target_offset = 0.0
    bt.preset_mode = None
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.real_trvs[TRV].current_temperature = 21.0
    bt.anomaly_evidence = _tracker({0: 22.2})

    reported = build_snapshot(bt).trvs[TRV]

    assert reported.raw_temperature == 21.0
    assert reported.raw_temperature_drop_kelvin == 1.2
