"""A suspected outage survives the slope that would not end a found one.

The filter of the room temperature leaves a slope of up to 0.007 K/min behind
one 0.1 K step of the sensor. A suspicion that ended at 0.0015 K/min started its
dwell of up to 80 minutes again after each step, and 11 of 96 outages of six
hours were never found.
"""

from __future__ import annotations

import pytest

from tests.unit.test_no_heat_with_an_unrounded_slope import _outage_found


@pytest.mark.parametrize("slope", [0.002, 0.004, 0.005])
def test_a_creeping_room_does_not_restart_the_dwell(slope: float) -> None:
    """The room stalls first, and creeps for ten minutes in every half hour."""
    stalled = _outage_found(3.0, lambda _: 0.0).index(True)

    found = _outage_found(3.0, lambda minute: slope if minute % 30 >= 20 else 0.0)

    assert found.index(True) == stalled


@pytest.mark.parametrize("slope", [0.0051, 0.02])
def test_a_room_that_warms_ends_the_suspicion(slope: float) -> None:
    """The room rises faster than a found outage would bear."""
    assert not any(
        _outage_found(3.0, lambda minute: slope if minute % 30 >= 20 else 0.0)
    )
