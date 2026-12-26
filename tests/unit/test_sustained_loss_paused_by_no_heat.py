"""Sustained heat loss waits while the no-heat detector questions the heat supply.

A room whose radiators get no heat cools for that reason alone. The
detector does not judge the room then: it follows the room-level no-heat
anomaly through its suspicion, its finding and its recovery.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from tests.factories import LOSS_ROOM_TARGET, make_loss_room_snapshot, step_loss_watch

NOW = 9000.0
LOSS = {
    "disturbance_shift_kelvin_per_min": -0.01,
    "cooling_residual_kelvin_per_min": -0.01,
    "room_temperature": LOSS_ROOM_TARGET - 0.6,
}
NO_HEAT_SLOTS = {
    "suspected": an.FaultSlot(phase=an.FaultPhase.SUSPECT, since=NOW - 300.0),
    "active": an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=NOW - 3000.0),
    "recovering": an.FaultSlot(
        phase=an.FaultPhase.RECOVERING, since=NOW - 120.0, active_since=NOW - 3000.0
    ),
}
LOSS_SLOTS = {
    "monitored": an.FaultSlot(),
    "suspected": an.FaultSlot(phase=an.FaultPhase.SUSPECT, since=NOW - 300.0),
    "found": an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=NOW - 3600.0),
}


def _no_heat_snapshot(no_heat: str):
    """Return a snapshot that keeps the no-heat slot in its named phase.

    Demand without delivery holds a suspected or found fault. Delivery
    keeps a found fault recovering.
    """
    return make_loss_room_snapshot(
        now_monotonic=NOW, demand=True, delivery=no_heat == "recovering", **LOSS
    )


@pytest.mark.parametrize("no_heat", sorted(NO_HEAT_SLOTS))
@pytest.mark.parametrize("loss", sorted(LOSS_SLOTS))
def test_the_watch_pauses_and_the_loss_ends_while_the_heat_supply_is_in_question(
    no_heat: str, loss: str
) -> None:
    """The watch reads paused, and a suspected or found loss is dropped."""
    state = an.AnomalyState(
        parasitic_loss=LOSS_SLOTS[loss], no_heat_delivery=NO_HEAT_SLOTS[no_heat]
    )
    stepped, watch = step_loss_watch(state, _no_heat_snapshot(no_heat))

    assert stepped.no_heat_delivery.phase is NO_HEAT_SLOTS[no_heat].phase
    assert stepped.parasitic_loss == an.FaultSlot()
    assert watch is an.ParasiticLossWatch.PAUSED


def test_the_same_room_is_read_once_its_heat_supply_is_not_in_question() -> None:
    """With the no-heat slot clear and heat delivered, the loss is checked."""
    snapshot = make_loss_room_snapshot(
        now_monotonic=NOW, demand=True, delivery=True, **LOSS
    )
    stepped, watch = step_loss_watch(an.AnomalyState(), snapshot)

    assert stepped.no_heat_delivery.phase is an.FaultPhase.CLEAR
    assert watch is an.ParasiticLossWatch.CHECKING
