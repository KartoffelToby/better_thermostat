"""A room that warmed in the last hours is not suspected of a sustained loss.

After a warm-up the walls take up heat for hours. The MPC v2 observer models
room air and radiator only, so it reads that heat as a loss the room does not
explain. A real loss, such as an open interior door, cools a room that has
been held: its temperature is at or below its average of the last hours.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.snapshot import (
    ObserverReading,
    ThermalEvidence,
)
from tests.factories import make_snapshot


def _loss_reading(*, room_rise_kelvin: float | None):
    """Return a snapshot in which the observer reads a sustained loss."""
    return make_snapshot(
        now_monotonic=3000.0,
        temperature_slope=-0.01,
        thermal_evidence=ThermalEvidence(
            slope_residual_kelvin_per_min=-0.01,
            cooling_residual_kelvin_per_min=-0.01,
            observer=ObserverReading(
                age_seconds=30.0,
                normalised_innovation=0.0,
                disturbance_kelvin_per_min=-0.01,
                disturbance_at_bound=False,
                room_time_constant_minutes=90.0,
                disturbance_baseline_kelvin_per_min=0.0,
            ),
            room_rise_kelvin=room_rise_kelvin,
        ),
    )


def _step(snapshot, state: an.AnomalyState | None = None) -> an.AnomalyState:
    return an.step(
        state if state is not None else an.AnomalyState(),
        snapshot,
        control_mode=ControlMode.OPTIMAL,
        heating_blocked_by=None,
        contact_open=False,
        addressed_trvs=("climate.trv1",),
    )


def _watch(snapshot, state: an.AnomalyState | None = None) -> an.ParasiticLossWatch:
    return an.parasitic_loss_watch(
        state if state is not None else an.AnomalyState(),
        snapshot,
        control_mode=ControlMode.OPTIMAL,
        heating_blocked_by=None,
        contact_open=False,
        addressed_trvs=("climate.trv1",),
    )


@pytest.mark.parametrize("rise", [0.31, 1.0, 3.0])
def test_a_room_that_warmed_up_is_not_suspected(rise):
    """The loss the observer reads after a warm-up is the walls taking up heat."""
    stepped = _step(_loss_reading(room_rise_kelvin=rise))

    assert stepped.parasitic_loss == an.FaultSlot()


@pytest.mark.parametrize("rise", [None, -0.4, 0.0, 0.3])
def test_a_held_or_cooling_room_is_suspected(rise):
    """A room at or below its recent average is short of heat, as with a door."""
    stepped = _step(_loss_reading(room_rise_kelvin=rise))

    assert stepped.parasitic_loss.phase is an.FaultPhase.SUSPECT


def test_a_loss_already_found_is_kept_through_a_warm_up():
    """The guard holds off a new suspicion; evidence alone ends a finding."""
    found = an.AnomalyState(
        parasitic_loss=an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=2000.0)
    )

    stepped = _step(_loss_reading(room_rise_kelvin=2.0), found)

    assert stepped.parasitic_loss.is_visible


def test_the_user_sees_why_the_detector_holds_off():
    """A loss read after a warm-up has a state of its own, not a silent monitor."""
    snapshot = _loss_reading(room_rise_kelvin=2.0)

    assert _watch(snapshot) is an.ParasiticLossWatch.LOSS_AFTER_WARM_UP


def test_a_warmed_room_without_a_loss_is_monitored():
    """Without a loss reading there is nothing the guard holds off."""
    snapshot = _loss_reading(room_rise_kelvin=2.0)
    evidence = snapshot.thermal_evidence
    assert evidence is not None and evidence.observer is not None
    quiet = replace(
        snapshot,
        thermal_evidence=replace(
            evidence,
            observer=replace(evidence.observer, disturbance_kelvin_per_min=0.0),
        ),
    )

    assert _watch(quiet) is an.ParasiticLossWatch.MONITORING


def test_the_watch_value_is_a_published_contract():
    """The state is published as an entity state, so its value is fixed."""
    assert an.ParasiticLossWatch.LOSS_AFTER_WARM_UP.value == "loss_after_warm_up"
