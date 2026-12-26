"""A coarse room sensor does not switch the source flags.

A room sensor that reports in steps of 0.1 K makes the observer disturbance
ramp up between two steps and fall back at each step. Measured in one room:
about 0.005 K/min from bottom to top, one step every 50 minutes. That
sawtooth is sensor noise, not an event in the room, so once the flags have
settled on the room it moves none of them.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from tests.factories import OBSERVER_STEP_SECONDS, record_observer_step

SAWTOOTH_PEAK_TO_PEAK_KELVIN_PER_MIN = 0.005
SAWTOOTH_PERIOD_SECONDS = 50 * 60.0
SETTLE_SECONDS = 24 * 3600.0
WATCH_SECONDS = 24 * 3600.0


def _sawtooth(mean: float, phase_seconds: float, now_monotonic: float) -> float:
    """Return the disturbance of a sensor sawtooth around ``mean``."""
    position = ((now_monotonic + phase_seconds) % SAWTOOTH_PERIOD_SECONDS) / (
        SAWTOOTH_PERIOD_SECONDS
    )
    return mean + SAWTOOTH_PEAK_TO_PEAK_KELVIN_PER_MIN * (position - 0.5)


def _flags(tracker: AnomalyEvidenceTracker) -> tuple[str, bool]:
    """Return the three source flags as the two sensors read them."""
    return tracker.heat_source_strength.value, tracker.cool_source_active


@settings(max_examples=60, deadline=None)
@given(
    mean=st.floats(min_value=-0.05, max_value=0.05),
    phase_seconds=st.floats(min_value=0.0, max_value=SAWTOOTH_PERIOD_SECONDS),
)
def test_a_sensor_sawtooth_switches_no_settled_flag(
    mean: float, phase_seconds: float
) -> None:
    """The flags read at the end of a settled day hold through the next day."""
    tracker = AnomalyEvidenceTracker()
    now = 0.0
    while now < SETTLE_SECONDS:
        now += OBSERVER_STEP_SECONDS
        record_observer_step(
            tracker,
            now_monotonic=now,
            disturbance_kelvin_per_min=_sawtooth(mean, phase_seconds, now),
            commanded_valve_percent=0.0,
            room_follows=True,
        )
    settled = _flags(tracker)

    seen = set[tuple[str, bool]]()
    while now < SETTLE_SECONDS + WATCH_SECONDS:
        now += OBSERVER_STEP_SECONDS
        record_observer_step(
            tracker,
            now_monotonic=now,
            disturbance_kelvin_per_min=_sawtooth(mean, phase_seconds, now),
            commanded_valve_percent=0.0,
            room_follows=True,
        )
        seen.add(_flags(tracker))

    assert seen == {settled}
