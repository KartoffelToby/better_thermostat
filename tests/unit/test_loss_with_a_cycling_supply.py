"""A burner that cycles hides no open door.

A boiler that runs above the demand heats the flow in short bursts, so a TRV on
a hot radiator climbs for some minutes and falls for the rest of the cycle. A
rule that read each fall of 1 K as a radiator that has cooled down started the
detector's dwell again in every cycle, and a door of -0.02 K/min was never
found. In room A a hot TRV stood that far below its last peak in 7 of 32
hours of heating.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import ParasiticLossWatch
from tests.heated_room import entries
from tests.measured_room import Series, loss_watches, ramp

Watch = ParasiticLossWatch

TARGET = 21.0
DOOR_KELVIN_PER_MIN = -0.02
RUN_MINUTES = 6 * 60


def _burner(low: float, high: float, *, period: int, up: int, phase: int) -> Series:
    """Return a TRV that climbs for ``up`` minutes of each ``period`` and then falls."""

    def temperature(minute: float) -> float:
        into = (minute + phase) % period
        if into < up:
            return low + (high - low) * into / up
        return high - (high - low) * (into - up) / (period - up)

    return temperature


def _door(trv: Series, *, trv_step: float) -> list[Watch]:
    """Return the watch of each cycle after a door opened at minute 0.

    The room dips by 0.2 K in 20 minutes, and the heating then makes up for
    the door. The observer takes 30 minutes to read it.
    """
    return list(
        loss_watches(
            minutes=RUN_MINUTES,
            room=ramp(TARGET, TARGET - 0.2, 20),
            trvs=(trv,),
            disturbance=ramp(0.0, DOOR_KELVIN_PER_MIN, 30),
            valve_percent=lambda _: 60.0,
            target=lambda _: TARGET,
            trv_step=trv_step,
        ).values()
    )


SUPPLIES = [
    pytest.param(34.0, 40.0, 30, 5, id="34_to_40_in_30_minutes"),
    pytest.param(34.0, 40.0, 60, 5, id="34_to_40_in_60_minutes"),
    pytest.param(34.0, 40.0, 90, 5, id="34_to_40_in_90_minutes"),
    pytest.param(34.0, 36.0, 20, 5, id="34_to_36_in_20_minutes"),
]


@pytest.mark.parametrize("trv_step", [0.1, 0.6])
@pytest.mark.parametrize("share_of_the_cycle", [0.0, 0.25, 0.5, 0.75])
@pytest.mark.parametrize(("low", "high", "period", "up"), SUPPLIES)
def test_a_door_is_found_once_whatever_the_burner_does(
    low: float,
    high: float,
    period: int,
    up: int,
    share_of_the_cycle: float,
    trv_step: float,
) -> None:
    """At most an hour later than with a steady supply, and it stays found."""
    steady = _door(lambda _: (low + high) / 2.0, trv_step=trv_step)
    burner = _burner(
        low, high, period=period, up=up, phase=int(share_of_the_cycle * period)
    )

    cycling = _door(burner, trv_step=trv_step)

    assert entries(cycling, Watch.DETECTED) == 1
    assert cycling.index(Watch.DETECTED) <= steady.index(Watch.DETECTED) + 60 // 5
    assert cycling[-1] is Watch.DETECTED
