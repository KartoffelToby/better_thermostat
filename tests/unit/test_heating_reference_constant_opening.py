"""The heating reference of a room heated at one opening only.

A room that always heats at the same opening teaches the shortfall the
disturbance at that opening alone. The reference must meet the room there,
and at every other opening it reads from the same shortfall it must stay
inside the bound the observer keeps its own disturbance in.

The room reads its disturbance against the baseline the tracker holds
before each step, as the shortfall is defined; a room whose disturbance is
fixed instead pulls the baseline along while it heats (finding 6 of the
review of ticket 08).
"""

from __future__ import annotations

from hypothesis import assume, given, settings, strategies as st

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.dob import (
    DobParams,
)
from tests.factories import OBSERVER_STEP_SECONDS, record_observer_step

BOUND_KELVIN_PER_MIN = DobParams().max_abs_K_per_min
REST_STEPS = round(24 * 3600.0 / OBSERVER_STEP_SECONDS)
HEATING_STEPS = round(6 * 3600.0 / OBSERVER_STEP_SECONDS) + 2


def _reference(tracker: AnomalyEvidenceTracker, now: float) -> float:
    """Return the heating reference the tracker publishes now."""
    evidence, _ = tracker.observe_snapshot(
        now_monotonic=now,
        room_temperature=20.0,
        room_temperature_filtered=20.0,
        outdoor_temperature=5.0,
        temperature_slope_kelvin_per_min=0.0,
        heat_loss_rate_kelvin_per_min=0.025,
        cooling_time_constant_minutes=None,
        trv_raw_temperatures={},
    )
    assert evidence.observer is not None
    assert evidence.observer.heating_reference is not None
    assert evidence.observer.heating_reference.learned
    return evidence.observer.heating_reference.disturbance_kelvin_per_min


@settings(max_examples=60, deadline=None)
@given(
    valve_percent=st.floats(min_value=5.0, max_value=100.0),
    rest_kelvin_per_min=st.floats(min_value=-0.03, max_value=0.03),
    shortfall_kelvin_per_min=st.floats(min_value=-0.05, max_value=0.05),
)
def test_six_hours_at_one_opening_meet_the_room_there_and_stay_inside_the_bound(
    valve_percent: float, rest_kelvin_per_min: float, shortfall_kelvin_per_min: float
) -> None:
    """A day at rest, then 6 hours of heating at ``valve_percent``.

    The reference is within 0.003 K/min of the fed disturbance at that
    opening, and inside the observer's bound at every opening from 1 % to
    100 %. The baseline follows the heating steps by half the shortfall in
    6 hours, so the draws keep the fed disturbance inside the bound too.
    """
    assume(
        abs(rest_kelvin_per_min)
        + 1.6 * abs(shortfall_kelvin_per_min * valve_percent / 100.0)
        <= 0.9 * BOUND_KELVIN_PER_MIN
    )
    tracker = AnomalyEvidenceTracker()
    now = 0.0
    for _ in range(REST_STEPS):
        now += OBSERVER_STEP_SECONDS
        record_observer_step(
            tracker,
            now_monotonic=now,
            disturbance_kelvin_per_min=rest_kelvin_per_min,
            commanded_valve_percent=0.0,
            learning_held=False,
        )
    fed = 0.0
    for _ in range(HEATING_STEPS):
        now += OBSERVER_STEP_SECONDS
        fed = (
            tracker.disturbance_baseline_kelvin_per_min
            + shortfall_kelvin_per_min * valve_percent / 100.0
        )
        record_observer_step(
            tracker,
            now_monotonic=now,
            disturbance_kelvin_per_min=fed,
            commanded_valve_percent=valve_percent,
            learning_held=False,
        )

    assert abs(_reference(tracker, now + 1.0) - fed) <= 0.003
    for probe_percent in range(1, 101):
        for commanded in (float(probe_percent), 0.0):
            now += OBSERVER_STEP_SECONDS
            record_observer_step(
                tracker,
                now_monotonic=now,
                disturbance_kelvin_per_min=fed,
                commanded_valve_percent=commanded,
            )
        assert abs(_reference(tracker, now + 1.0)) <= BOUND_KELVIN_PER_MIN
