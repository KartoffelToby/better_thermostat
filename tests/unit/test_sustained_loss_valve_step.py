"""A radiator that starts to heat does not pause the sustained-loss watch.

A TRV whose valve opens fully reads its radiator warming for some minutes and
then, mounted where it is, often less than 3 K above the room. Ticket 02
paused the watch on every cycle in which a TRV demanded heat and read none:
in six hours of normal heating the watch entered "Paused" 25 times. The room
that warms shows the heat arrives.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import (
    ObserverReading,
    ThermalEvidence,
    TrvReported,
)
from tests.factories import make_snapshot, step_loss_watch

TARGET = 21.5
CYCLE_SECONDS = 60.0
STEP_AT_SECONDS = 30 * 60.0
RUN_SECONDS = 3 * 3600.0
TRV_RISE_SECONDS = 10 * 60.0
TRVS = ("climate.trv1", "climate.trv2")


@settings(max_examples=150, deadline=None)
@given(
    deficit_kelvin=st.floats(min_value=0.0, max_value=2.0),
    passive_kelvin_per_min=st.floats(min_value=-0.02, max_value=-0.001),
    trv_rise_kelvin=st.floats(min_value=0.5, max_value=10.0),
    room_lag_minutes=st.floats(min_value=1.0, max_value=9.0),
    room_warming_kelvin_per_min=st.floats(min_value=0.002, max_value=0.05),
    disturbance_shift_kelvin_per_min=st.floats(min_value=-0.03, max_value=0.01),
    cooling_residual_kelvin_per_min=st.floats(min_value=-0.03, max_value=0.01),
)
def test_a_valve_step_onto_a_warming_radiator_never_pauses_the_watch(
    deficit_kelvin: float,
    passive_kelvin_per_min: float,
    trv_rise_kelvin: float,
    room_lag_minutes: float,
    room_warming_kelvin_per_min: float,
    disturbance_shift_kelvin_per_min: float,
    cooling_residual_kelvin_per_min: float,
) -> None:
    """The watch stays out of ``paused`` and enters ``detected`` once at most."""
    evidence = ThermalEvidence(
        cooling_residual_kelvin_per_min=cooling_residual_kelvin_per_min,
        observer=ObserverReading(
            age_seconds=30.0,
            normalised_innovation=0.0,
            disturbance_kelvin_per_min=disturbance_shift_kelvin_per_min,
            disturbance_at_bound=False,
            room_time_constant_minutes=600.0,
            disturbance_baseline_kelvin_per_min=0.0,
        ),
    )
    room = TARGET - deficit_kelvin
    state = an.AnomalyState()
    watches: list[an.ParasiticLossWatch] = []
    now = 0.0
    while now < RUN_SECONDS:
        now += CYCLE_SECONDS
        since_step = now - STEP_AT_SECONDS
        heating = since_step >= 0.0
        room_slope = (
            room_warming_kelvin_per_min
            if since_step >= room_lag_minutes * 60.0
            else passive_kelvin_per_min
        )
        room += room_slope
        trv_rising = 0.0 <= since_step < TRV_RISE_SECONDS
        trv_excess = (
            trv_rise_kelvin
            * min(max(since_step, 0.0), TRV_RISE_SECONDS)
            / (TRV_RISE_SECONDS)
        )
        state, watch = step_loss_watch(
            state,
            make_snapshot(
                now_monotonic=now,
                heat_target_temperature=TARGET,
                room_temperature=room,
                temperature_slope=room_slope,
                trvs={
                    entity_id: TrvReported(
                        entity_id=entity_id,
                        valve_percent=100.0 if heating else 0.0,
                        raw_temperature=room + trv_excess,
                        raw_temperature_slope_kelvin_per_min=(
                            trv_rise_kelvin / (TRV_RISE_SECONDS / 60.0)
                            if trv_rising
                            else 0.0
                        ),
                    )
                    for entity_id in TRVS
                },
                thermal_evidence=evidence,
            ),
        )
        watches.append(watch)

    assert an.ParasiticLossWatch.PAUSED not in watches
    detected = an.ParasiticLossWatch.DETECTED
    entries = sum(
        1
        for before, after in zip([None, *watches], watches, strict=False)
        if after is detected and before is not detected
    )
    assert entries <= 1
