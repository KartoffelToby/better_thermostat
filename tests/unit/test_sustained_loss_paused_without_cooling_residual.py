"""Sustained heat loss reads "Paused" while it cannot judge the room's cooling.

The detector starts and holds a loss only on the room's cooling over the last
hour less the expected one. In the first hour, and for as long as the passive
rate is unknown, that residual is missing and the detector cannot start. A
watch that reads "Monitoring" then claims a judgement it cannot make.
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm import anomaly as an
from tests.factories import make_loss_room_snapshot, step_loss_watch

STEP_SECONDS = 120.0
RUN_SECONDS = 6 * 3600.0


@settings(max_examples=60, deadline=None)
@given(
    disturbance_shift_kelvin_per_min=st.floats(min_value=-0.06, max_value=0.01),
    disturbance_at_bound=st.booleans(),
    normalised_innovation=st.floats(min_value=-1.0, max_value=1.0),
    room_temperature=st.floats(min_value=17.0, max_value=22.0),
    demand=st.booleans(),
    delivery=st.booleans(),
    without_thermal_evidence=st.booleans(),
)
def test_without_a_cooling_residual_the_watch_reads_paused_and_never_monitoring(
    disturbance_shift_kelvin_per_min: float,
    disturbance_at_bound: bool,
    normalised_innovation: float,
    room_temperature: float,
    demand: bool,
    delivery: bool,
    without_thermal_evidence: bool,
) -> None:
    """Six hours without a cooling residual give `paused` on every cycle."""
    state = an.AnomalyState()
    now = 0.0
    watches: list[an.ParasiticLossWatch] = []
    while now < RUN_SECONDS:
        now += STEP_SECONDS
        snapshot = make_loss_room_snapshot(
            now_monotonic=now,
            disturbance_shift_kelvin_per_min=disturbance_shift_kelvin_per_min,
            disturbance_at_bound=disturbance_at_bound,
            cooling_residual_kelvin_per_min=None,
            normalised_innovation=normalised_innovation,
            room_temperature=room_temperature,
            demand=demand,
            delivery=delivery,
        )
        if without_thermal_evidence:
            snapshot = replace(snapshot, thermal_evidence=None)
        state, watch = step_loss_watch(state, snapshot)
        watches.append(watch)

    assert an.ParasiticLossWatch.MONITORING not in watches
    assert set(watches) == {an.ParasiticLossWatch.PAUSED}


def test_the_probe_of_the_review_reads_paused_for_300_cycles() -> None:
    """Observer loss -0.05 K/min, room falling 0.03 K/min, no residual: `paused`."""
    state = an.AnomalyState()
    watches: list[an.ParasiticLossWatch] = []
    for cycle in range(1, 301):
        snapshot = make_loss_room_snapshot(
            now_monotonic=cycle * STEP_SECONDS,
            disturbance_shift_kelvin_per_min=-0.05,
            cooling_residual_kelvin_per_min=None,
        )
        snapshot = replace(snapshot, temperature_slope=-0.03)
        state, watch = step_loss_watch(state, snapshot)
        watches.append(watch)

    assert set(watches) == {an.ParasiticLossWatch.PAUSED}
