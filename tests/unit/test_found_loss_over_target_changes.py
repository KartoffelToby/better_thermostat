"""A target change is no news about a loss that was found.

A room held at its old target says nothing about the new one, so its slope is
unknown for an hour after each change. A found loss recovers over 90 minutes
without evidence. Two changes 40 minutes apart kept the slope unknown for 100
minutes: the loss ended, and the same door was found a second time.
"""

from __future__ import annotations

import math

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from tests.heated_room import entries
from tests.measured_room import loss_watches, ramp

Watch = ParasiticLossWatch

TARGET = 21.0
DOOR_KELVIN_PER_MIN = -0.015


def _door(
    *, changes: tuple[tuple[int, float], ...], usual_again_at: float = math.inf
) -> list[Watch]:
    """Return the watch of each cycle of six hours after a door opened at minute 0.

    ``changes`` names a minute and the target from then on. The heating holds
    the room 0.2 K below 21 °C whatever the target, next to steady radiators.
    From ``usual_again_at`` on the observer reads the usual disturbance.
    """

    def _target(minute: float) -> float:
        return next(
            (target for since, target in reversed(changes) if minute >= since), TARGET
        )

    return list(
        loss_watches(
            minutes=6 * 60,
            room=ramp(TARGET, TARGET - 0.2, 20),
            trvs=(lambda _: 36.0,),
            disturbance=lambda minute: (
                ramp(0.0, DOOR_KELVIN_PER_MIN, 30)(minute)
                if minute < usual_again_at
                else 0.0
            ),
            valve_percent=lambda _: 60.0,
            target=_target,
        ).values()
    )


@pytest.mark.parametrize("second_target", [21.0, 22.0])
@pytest.mark.parametrize("first_change", [120, 150, 200])
def test_two_target_changes_leave_a_found_door_found(
    first_change: int, second_target: float
) -> None:
    """The user raises the target, and changes it again 40 minutes later."""
    watches = _door(changes=((first_change, 21.5), (first_change + 40, second_target)))

    assert watches.index(Watch.DETECTED) * 5 < first_change
    assert entries(watches, Watch.DETECTED) == 1
    assert watches[-1] is Watch.DETECTED


def test_a_target_that_moves_every_half_hour_leaves_a_found_door_found() -> None:
    """The slope is unknown for four hours, and the observer reads the door throughout."""
    changes = tuple(
        (minute, TARGET + (0.5 if index % 2 == 0 else 0.0))
        for index, minute in enumerate(range(120, 360, 30))
    )
    watches = _door(changes=changes)

    assert entries(watches, Watch.DETECTED) == 1
    assert watches[-1] is Watch.DETECTED


def test_a_usual_disturbance_ends_the_finding_whatever_the_target_does() -> None:
    """An observer that reads no loss any more is news, with or without a slope.

    MPC v2 holds its disturbance while a loss is found, so in a heated room a
    door that closes does not bring this news. What ends the finding there is
    the closed-loop run in ``test_closed_door_while_the_target_moves.py``.
    """
    watches = _door(changes=((180, 21.5), (220, 21.0)), usual_again_at=170.0)

    assert entries(watches, Watch.DETECTED) == 1
    assert Watch.DETECTED in watches[250 // 5 :]
    assert Watch.DETECTED not in watches[275 // 5 :]
