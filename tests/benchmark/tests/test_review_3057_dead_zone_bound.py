"""The dead zone's upper bound belongs to the threshold profile."""

from __future__ import annotations

import pytest

from tests.benchmark.actuator import Actuator, ActuatorParams, ActuatorProfile


@pytest.mark.parametrize(
    ("profile", "flow_at_half"),
    [
        (ActuatorProfile.LINEAR, 0.5),
        (ActuatorProfile.QUADRATIC, 0.25),
        (ActuatorProfile.EQUAL_PERCENTAGE, 0.125),
    ],
)
def test_a_profile_that_reads_no_dead_zone_takes_one_of_100_percent(
    profile: ActuatorProfile, flow_at_half: float
) -> None:
    """Only the threshold profile reads the dead zone, so only it bounds it below 100 %."""
    params = ActuatorParams(profile=profile, dead_zone_percent=100.0)

    assert Actuator(params).flow_for(50.0) == pytest.approx(flow_at_half)
