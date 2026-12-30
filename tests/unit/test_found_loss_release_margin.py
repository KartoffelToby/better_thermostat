"""A found loss does not end because the valve opened further between two burner starts.

A found loss holds learning, and MPC v2 then holds its disturbance. The heating
reference it is read against still moves with the valve opening. While the
burner pauses, the valve opens further, which took a found door below the loss
threshold without any news from the room. The door was then found a second time.

Next to radiators that hold their heat the smaller limit has no such reason. It
only kept a small door found for hours after it had closed.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    WorldSnapshot,
)
from tests.factories import make_loss_room_snapshot, step_loss_watch

CYCLE_SECONDS = 300.0
FROZEN_DISTURBANCE = -0.0173
BURNER_PAUSE_KELVIN = 2.0
FOUND = an.AnomalyState(
    parasitic_loss=an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=0.0)
)

Watch = an.ParasiticLossWatch


def _held_room(now_monotonic: float, *, shift: float, trv_drop: float) -> WorldSnapshot:
    """Return a room held below its target whose disturbance stands ``shift`` off.

    Its TRVs stand 5 K above it and ``trv_drop`` below their highest reading of
    the last hour.
    """
    snapshot = make_loss_room_snapshot(
        now_monotonic=now_monotonic,
        disturbance_shift_kelvin_per_min=FROZEN_DISTURBANCE,
        cooling_residual_kelvin_per_min=0.002,
        delivery=True,
    )
    evidence = snapshot.thermal_evidence
    assert evidence is not None
    assert evidence.observer is not None
    reference = HeatingReference(
        disturbance_kelvin_per_min=FROZEN_DISTURBANCE - shift,
        heating_shortfall_kelvin_per_min=0.0,
        commanded_valve_percent=90.0,
        learned=True,
    )
    return replace(
        snapshot,
        trvs={
            entity_id: replace(trv, raw_temperature_drop_kelvin=trv_drop)
            for entity_id, trv in snapshot.trvs.items()
        },
        thermal_evidence=replace(
            evidence,
            cooling_window_slope_kelvin_per_min=0.0,
            observer=replace(evidence.observer, heating_reference=reference),
        ),
    )


def _phases(
    state: an.AnomalyState, shift: float, *, trv_drop: float = BURNER_PAUSE_KELVIN
) -> list[an.FaultPhase]:
    phases: list[an.FaultPhase] = []
    for index in range(1, 37):
        state, _ = step_loss_watch(
            state, _held_room(index * CYCLE_SECONDS, shift=shift, trv_drop=trv_drop)
        )
        phases.append(state.parasitic_loss.phase)
    return phases


@pytest.mark.parametrize("shift", [-0.0069, -0.0059, -0.0045])
def test_a_found_loss_holds_while_its_shift_shrinks(shift: float) -> None:
    """The same shift would not start a loss, and it does not end one either."""
    assert set(_phases(FOUND, shift)) == {an.FaultPhase.ACTIVE}
    assert set(_phases(an.AnomalyState(), shift)) == {an.FaultPhase.CLEAR}


def test_a_found_loss_ends_when_the_room_reads_as_usual() -> None:
    """Nothing is left of the shift, so the loss recovers and clears."""
    phases = _phases(FOUND, -0.002)

    assert phases[0] is an.FaultPhase.RECOVERING
    assert phases[-1] is an.FaultPhase.CLEAR


@pytest.mark.parametrize("trv_drop", [0.0, 0.9])
@pytest.mark.parametrize("shift", [-0.0069, -0.0059, -0.0045])
def test_a_found_loss_ends_at_the_loss_threshold_next_to_steady_radiators(
    shift: float, trv_drop: float
) -> None:
    """The shift is too small for a loss, and no burner pause explains it."""
    phases = _phases(FOUND, shift, trv_drop=trv_drop)

    assert phases[0] is an.FaultPhase.RECOVERING
    assert phases[-1] is an.FaultPhase.CLEAR


def test_a_found_loss_above_the_threshold_holds_next_to_steady_radiators() -> None:
    """The observer still reads the loss."""
    assert set(_phases(FOUND, -0.008, trv_drop=0.0)) == {an.FaultPhase.ACTIVE}
