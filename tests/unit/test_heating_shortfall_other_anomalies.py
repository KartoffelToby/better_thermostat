"""The heating shortfall does not learn while another anomaly is in question.

A radiator that delivers no heat, a room that loses heat fast and a TRV
whose valve misbehaves all move the observer's disturbance for a reason
the radiator model does not carry. While the no-heat, the rapid loss or a
TRV slot is out of `clear`, the shortfall learns nothing, before and after
it is learned. A suspected anomaly holds no learning yet, so the slot is
all that stops it.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from tests.heated_room import TARGET, TRVS, HeatedRoom, Watch

SUSPECT = an.FaultSlot(phase=an.FaultPhase.SUSPECT, since=0.0)
OTHER_ANOMALIES = {
    "no_heat_delivery": an.AnomalyState(no_heat_delivery=SUSPECT),
    "rapid_loss": an.AnomalyState(rapid_loss=SUSPECT),
    "trv_no_heat_delivery": an.AnomalyState(
        trvs={TRVS[0]: an.TrvFaultState(no_heat_delivery=SUSPECT)}
    ),
    "trv_valve_stuck_open": an.AnomalyState(
        trvs={TRVS[0]: an.TrvFaultState(valve_stuck_open=SUSPECT)}
    ),
}
HOLDING_VALVE_PERCENT = 40.0
SMALL_LOSS_KELVIN_PER_MIN = -0.004


def _learned_room() -> HeatedRoom:
    """Return a room past its learning phase whose watch reads `monitoring`."""
    room = HeatedRoom().learn()
    room.run(
        2.0,
        valve_percent=lambda _: HOLDING_VALVE_PERCENT,
        room_temperature=lambda _: TARGET,
    )
    assert room.watches[-1] is Watch.MONITORING
    return room


def _learning_room() -> HeatedRoom:
    """Return a room in the first hour of its learning phase."""
    room = HeatedRoom()
    room.run(
        1.0,
        valve_percent=lambda _: HOLDING_VALVE_PERCENT,
        room_temperature=lambda _: TARGET,
    )
    assert not room.tracker.heating_reference_learned
    return room


def _shortfall_moves(room: HeatedRoom, anomaly_state: an.AnomalyState | None) -> bool:
    """Hold the room for an hour with a small loss; return whether the shortfall moved.

    The loss stays below the threshold, so it starts no sustained loss of
    its own. The first cycle commits ``anomaly_state``; the cycles after it
    read it.
    """
    room.cycle(
        valve_percent=HOLDING_VALVE_PERCENT,
        extra_kelvin_per_min=SMALL_LOSS_KELVIN_PER_MIN,
        anomaly_state=anomaly_state,
    )
    before = room.tracker.heating_shortfall_kelvin_per_min
    for _ in range(12):
        room.cycle(
            valve_percent=HOLDING_VALVE_PERCENT,
            extra_kelvin_per_min=SMALL_LOSS_KELVIN_PER_MIN,
            anomaly_state=anomaly_state,
        )
    return room.tracker.heating_shortfall_kelvin_per_min != before


@pytest.mark.parametrize("room", [_learning_room, _learned_room])
def test_without_another_anomaly_the_shortfall_learns(room) -> None:
    """The small loss moves the shortfall in a room with every slot `clear`."""
    assert _shortfall_moves(room(), None)


@pytest.mark.parametrize("room", [_learning_room, _learned_room])
@pytest.mark.parametrize("anomaly", sorted(OTHER_ANOMALIES))
def test_while_another_anomaly_is_in_question_the_shortfall_holds(
    room, anomaly: str
) -> None:
    """The same small loss teaches nothing while the slot is out of `clear`."""
    assert not _shortfall_moves(room(), OTHER_ANOMALIES[anomaly])
