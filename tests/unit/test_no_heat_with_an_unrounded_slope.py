"""A heating outage is one outage, however the room creeps while it lasts.

The kernel read the room's slope on a grid of 0.01 K/min, so a slope of
+0.004 was 0 and the room counted as stalled. Read as it is, the filter of the
room temperature leaves a tiny positive slope behind every upward step of the
sensor. In the recorded home a limit of 0 then split 6 outages into 8.
"""

from __future__ import annotations

from collections.abc import Callable
import math

import pytest

from custom_components.better_thermostat.core.desired import AnomalyCode
from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from tests.snapshot_source import SnapshotSource

TRV = "climate.trv"
ROOM_TEMPERATURE = 19.0
FILTER_MINUTES = 15.0


def _outage_found(hours: float, slope: Callable[[int], float]) -> list[bool]:
    """Return per minute whether an outage is found in a cold room with cold TRVs.

    The TRV is asked for heat, 2 K above the room, and reads the room's own
    temperature. ``slope`` is the room's slope in K/min at a minute.
    """
    thermostat = SnapshotSource((TRV,))
    state = an.AnomalyState()
    found: list[bool] = []
    for minute in range(round(hours * 60)):
        state = an.step(
            state,
            thermostat.snapshot(
                now_monotonic=1000.0 + minute * 60.0,
                target=ROOM_TEMPERATURE + 2.0,
                room_temperature=ROOM_TEMPERATURE,
                trv_temperatures={TRV: ROOM_TEMPERATURE},
                valve_percent=100.0,
                heat_loss_rate=0.0024,
                temperature_slope=slope(minute),
                outdoor_temperature=5.0,
            ),
            control_mode=ControlMode.OPTIMAL,
            heating_blocked_by=None,
            contact_open=False,
            addressed_trvs=(TRV,),
        )
        found.append(AnomalyCode.NO_HEAT_DELIVERY in an.visible_codes(state)[0])
    return found


def _after_a_step(minute: int, step_at: int) -> float:
    """Return the slope a filter shows after the sensor stepped up by 0.1 K."""
    if minute < step_at:
        return 0.0
    return 0.1 / FILTER_MINUTES * math.exp(-(minute - step_at) / FILTER_MINUTES)


def test_a_step_of_the_sensor_does_not_end_an_outage_that_was_found() -> None:
    """The outage is found within 80 minutes, and the step at 2 hours changes nothing."""
    found = _outage_found(4.0, lambda minute: _after_a_step(minute, step_at=120))

    assert found.index(True) <= 80
    assert all(found[80:])


def test_a_step_of_the_sensor_delays_the_finding_by_less_than_an_hour() -> None:
    """The slope the step leaves behind fades, and the outage is found after it."""
    found = _outage_found(4.0, lambda minute: _after_a_step(minute, step_at=30))

    undisturbed = _outage_found(4.0, lambda _: 0.0).index(True)

    assert found.index(True) <= undisturbed + 60


@pytest.mark.parametrize("slope", [0.0001, 0.001])
def test_a_room_that_creeps_up_next_to_cold_radiators_gets_no_heat(
    slope: float,
) -> None:
    """A thousandth of a kelvin a minute is no heating."""
    assert _outage_found(2.0, lambda _: slope)[-1]


@pytest.mark.parametrize("slope", [0.002, 0.005])
def test_a_room_that_warms_gets_heat_whatever_its_trvs_read(slope: float) -> None:
    """A TRV can read a hot radiator as cold; the warming room proves the heat."""
    assert not any(_outage_found(2.0, lambda _: slope))
