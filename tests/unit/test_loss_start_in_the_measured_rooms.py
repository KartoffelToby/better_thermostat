"""The sustained losses of the measured home, read through the tracker and the kernel.

Three findings in six days: two false ones at the start of the night
setback, in rooms A and C, and a plausible open door in room D. The series
here are synthetic and follow the numbers measured in those rooms. The room
sensors report 0.1 K steps, the TRVs of rooms A and D 0.6 K steps. Each room
has learned the cooling rate it had learned at home, with the time constant at
its bound of 2000 minutes.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from tests.measured_room import loss_watches, ramp

Watch = ParasiticLossWatch


@pytest.mark.parametrize("valve_opens_at", [-60, 0, 30, 60, 90])
def test_room_a_a_radiator_that_cools_down_under_an_open_valve_is_no_loss(
    valve_opens_at: int,
) -> None:
    """The TRV falls from 25.9 to 22.9 °C in 2 hours, the room from 21.5 to 21.0 °C.

    The radiator still holds the heat of the last cycle, and none arrives:
    the disturbance falls within an hour. The valve can open any time in that
    fall. The TRV stands more than 3 K above the room for the first hour.
    """
    watches = loss_watches(
        minutes=120,
        room=ramp(21.5, 21.0, 120),
        trvs=(ramp(25.9, 22.9, 120),),
        disturbance=ramp(0.002, -0.015, 60),
        valve_percent=lambda minute: 0.0 if minute < valve_opens_at else 100.0,
        target=lambda _: 21.5,
        heat_loss_rate=0.0025,
    )

    assert Watch.DETECTED not in watches.values()


def test_room_c_a_target_step_onto_cold_radiators_is_no_loss() -> None:
    """The target steps from 20 to 21 °C and the valves open onto no heat.

    Both TRVs stand flat at 19.2 and 19.9 °C, the room at 20.8 °C. The
    disturbance falls from +0.033 to -0.032 K/min in one step.
    """
    watches = loss_watches(
        minutes=180,
        room=lambda _: 20.8,
        trvs=(lambda _: 19.2, lambda _: 19.9),
        disturbance=lambda minute: 0.033 if minute <= 0 else -0.032,
        valve_percent=lambda minute: 0.0 if minute < 0 else 100.0,
        target=lambda minute: 20.0 if minute < 0 else 21.0,
        heat_loss_rate=0.0024,
    )

    assert Watch.DETECTED not in watches.values()
    assert watches[180] is Watch.PAUSED


def test_room_d_a_loss_next_to_a_radiator_that_warms_is_found() -> None:
    """The room fell from 21.7 to 20.8 °C in 2 hours, then a TRV warms from 21 to 31 °C."""
    watches = loss_watches(
        minutes=60,
        room=lambda minute: ramp(21.7, 20.8, 120)(minute + 120),
        trvs=(ramp(21.0, 31.0, 60),),
        disturbance=lambda minute: 0.005 if minute <= -120 else -0.012,
        valve_percent=lambda minute: 0.0 if minute < 0 else 100.0,
        target=lambda _: 21.0,
        heat_loss_rate=0.0013,
    )

    assert Watch.DETECTED in watches.values()
