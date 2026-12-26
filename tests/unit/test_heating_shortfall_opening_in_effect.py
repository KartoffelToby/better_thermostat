"""The heating shortfall pairs a disturbance with the opening it describes.

The observer's disturbance at a step explains the room over the interval
that just ended, and over that interval the valve stood at the opening
commanded at the step before. The controller commands the next opening at
the same step. Paired with that next opening, a disturbance teaches the
shortfall the wrong valve whenever the opening changes.

The shortfall is the disturbance below the baseline per full opening, and
the baseline learns from every step. The room here reads its disturbance
against the baseline the tracker holds before each step, so the pairing is
all that decides how far the learned shortfall lands from the fed one.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from tests.factories import OBSERVER_STEP_SECONDS, record_observer_step

SHORTFALL_KELVIN_PER_MIN = -0.03
STEPS_IN_EIGHT_HOURS = round(8 * 3600.0 / OBSERVER_STEP_SECONDS)


@settings(max_examples=40, deadline=None)
@given(
    openings=st.lists(
        st.floats(min_value=10.0, max_value=100.0),
        min_size=STEPS_IN_EIGHT_HOURS,
        max_size=STEPS_IN_EIGHT_HOURS,
    )
)
def test_openings_that_change_every_five_minutes_teach_the_fed_shortfall(
    openings: list[float],
) -> None:
    """Each step commands another opening; the disturbance reads the one before.

    After 8 hours of such heating steps the learned shortfall is within
    0.003 K/min per full opening of the fed one.
    """
    tracker = AnomalyEvidenceTracker()
    in_effect = openings[0]
    for index, commanded in enumerate(openings, start=1):
        record_observer_step(
            tracker,
            now_monotonic=index * OBSERVER_STEP_SECONDS,
            disturbance_kelvin_per_min=tracker.disturbance_baseline_kelvin_per_min
            + SHORTFALL_KELVIN_PER_MIN * in_effect / 100.0,
            commanded_valve_percent=commanded,
            learning_held=False,
        )
        in_effect = commanded

    assert tracker.heating_reference_learned
    assert (
        abs(tracker.heating_shortfall_kelvin_per_min - SHORTFALL_KELVIN_PER_MIN)
        <= 0.003
    )
