"""The least opening of a quantised threshold valve passes water."""

from __future__ import annotations

import pytest

from tests.benchmark.actuator import (
    Actuator,
    ActuatorParams,
    ActuatorProfile,
    least_opening,
)

_STEP = 5.0
_DEAD_ZONE = 20.0


@pytest.mark.parametrize(
    ("deadband", "command"),
    [(10.0, 25.0), (20.0, 25.0), (30.0, 30.0)],
    ids=["deadband-below", "deadband-on", "deadband-above"],
)
def test_a_quantised_threshold_valve_first_opens_past_its_dead_zone(
    deadband: float, command: float
) -> None:
    """Its least opening is the first position at or above the deadband and above the dead zone."""
    actuator = Actuator(
        ActuatorParams(
            profile=ActuatorProfile.THRESHOLD,
            dead_zone_percent=_DEAD_ZONE,
            deadband_percent=deadband,
            quantize_percent=_STEP,
        )
    )

    least, flow = least_opening(actuator)

    assert least == pytest.approx(command)
    assert flow == pytest.approx((command - _DEAD_ZONE) / (100.0 - _DEAD_ZONE))
    assert actuator.flow_for(least) == flow
    assert actuator.flow_for(least - _STEP) == 0.0
