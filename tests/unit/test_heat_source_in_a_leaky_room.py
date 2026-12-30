"""In a room that cools fast, a source has to turn the fall into a rise.

What a room cools at by itself is learned over whole idle hours. Hours into
a night the walls still give their heat back and the room falls at half of
that. In a tight room this is less than a sensor step; in a leaky one it is
more than a weak source, so the heat source flags ask for a share of the
passive rate next to their fixed limits. A room that stands still proves no
source either: between two steps of its sensor every slow room does, and a new
thermostat expects a fast fall of it until its idle hours taught better.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    HeatSourceStrength,
)
from tests.heated_room import CYCLE_SECONDS, HeatedRoom

CYCLE_MINUTES = CYCLE_SECONDS / 60.0
LEAKY_KELVIN_PER_MIN = -0.012


def _rest(
    room: HeatedRoom, *, hours: float, slope: float, disturbance: float
) -> list[HeatSourceStrength]:
    """Keep the valve shut while the room moves by ``slope`` K/min."""
    strengths: list[HeatSourceStrength] = []
    for _ in range(round(hours * 60.0 / CYCLE_MINUTES)):
        room.cycle(
            valve_percent=0.0,
            room_temperature=room.room_temperature + slope * CYCLE_MINUTES,
            disturbance_kelvin_per_min=disturbance,
        )
        strengths.append(room.tracker.heat_source_strength)
    return strengths


def _leaky_room() -> HeatedRoom:
    """Return a leaky room that cooled at its passive rate for four hours."""
    room = HeatedRoom(passive_kelvin_per_min=LEAKY_KELVIN_PER_MIN)
    _rest(room, hours=4.0, slope=LEAKY_KELVIN_PER_MIN, disturbance=0.0)
    assert room.tracker.heat_source_strength is HeatSourceStrength.NONE
    return room


@pytest.mark.parametrize("share", [0.8, 0.5, 0.3, 0.0])
def test_walls_that_slow_the_fall_are_no_source(share: float) -> None:
    """The room falls at a share of its learned rate, or not, and the observer reads a gain."""
    room = _leaky_room()

    strengths = _rest(
        room, hours=6.0, slope=share * LEAKY_KELVIN_PER_MIN, disturbance=0.03
    )

    assert set(strengths) == {HeatSourceStrength.NONE}


def test_a_source_that_lifts_the_room_is_found_and_ends_with_the_fall() -> None:
    """Weak while the room rises, held while it stands, gone once it falls again."""
    room = _leaky_room()

    rising = _rest(room, hours=2.0, slope=0.003, disturbance=0.03)
    assert rising[-1] is HeatSourceStrength.WEAK
    assert HeatSourceStrength.STRONG not in rising

    standing = _rest(room, hours=2.0, slope=0.0, disturbance=0.03)
    assert standing[-1] is HeatSourceStrength.WEAK

    falling = _rest(room, hours=2.0, slope=0.5 * LEAKY_KELVIN_PER_MIN, disturbance=0.03)
    assert falling[-1] is HeatSourceStrength.NONE


def test_a_strong_source_warms_the_room_as_fast_as_it_would_cool() -> None:
    """It weakens once the room rises at less than half that speed."""
    room = _leaky_room()

    warming = _rest(
        room, hours=2.0, slope=-1.1 * LEAKY_KELVIN_PER_MIN, disturbance=0.03
    )
    assert warming[-1] is HeatSourceStrength.STRONG

    assert (
        _rest(room, hours=2.0, slope=-0.7 * LEAKY_KELVIN_PER_MIN, disturbance=0.03)[-1]
        is HeatSourceStrength.STRONG
    )
    assert (
        _rest(room, hours=2.0, slope=-0.2 * LEAKY_KELVIN_PER_MIN, disturbance=0.03)[-1]
        is HeatSourceStrength.WEAK
    )
