"""A constant room gives one sustained loss at most, never a pulse.

Measured in two rooms: "Sustained heat loss" read "Detected" about 50 times
in a week, each time for about 15 minutes, each followed by "Monitoring".
Nothing in those rooms changed every 30 minutes. A detector whose start and
hold read the same evidence cannot do that on a constant input.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm import anomaly as an
from tests.factories import make_loss_room_snapshot, step_loss_watch

STEP_SECONDS = 120.0
RUN_SECONDS = 12 * 3600.0


@settings(max_examples=80, deadline=None)
@given(
    disturbance_shift_kelvin_per_min=st.floats(min_value=-0.03, max_value=0.01),
    disturbance_at_bound=st.booleans(),
    cooling_residual_kelvin_per_min=st.none()
    | st.floats(min_value=-0.03, max_value=0.01),
    normalised_innovation=st.floats(min_value=-1.0, max_value=1.0),
    room_temperature=st.floats(min_value=20.0, max_value=22.0),
    demand=st.booleans(),
    delivery=st.booleans(),
)
def test_a_constant_room_moves_the_watch_into_detected_at_most_once(
    disturbance_shift_kelvin_per_min: float,
    disturbance_at_bound: bool,
    cooling_residual_kelvin_per_min: float | None,
    normalised_innovation: float,
    room_temperature: float,
    demand: bool,
    delivery: bool,
) -> None:
    """One input held for twelve hours gives one finding at most, held to the end."""
    state = an.AnomalyState()
    watches: list[an.ParasiticLossWatch] = []
    now = 0.0
    while now < RUN_SECONDS:
        now += STEP_SECONDS
        state, watch = step_loss_watch(
            state,
            make_loss_room_snapshot(
                now_monotonic=now,
                disturbance_shift_kelvin_per_min=disturbance_shift_kelvin_per_min,
                disturbance_at_bound=disturbance_at_bound,
                cooling_residual_kelvin_per_min=cooling_residual_kelvin_per_min,
                normalised_innovation=normalised_innovation,
                room_temperature=room_temperature,
                demand=demand,
                delivery=delivery,
            ),
        )
        watches.append(watch)

    detected = an.ParasiticLossWatch.DETECTED
    entries = sum(
        1
        for before, after in zip([None, *watches], watches, strict=False)
        if after is detected and before is not detected
    )
    assert entries <= 1
    if detected in watches:
        first = watches.index(detected)
        assert all(watch is detected for watch in watches[first:])
