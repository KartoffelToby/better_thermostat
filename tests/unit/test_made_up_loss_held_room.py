"""A loss the heating makes up for in a room that is held, but not to the hundredth.

A held room is not still. Its true temperature wanders, and a sensor that
reports whole tenths turns a wander across a tenths boundary into one step
up and one step down. A door that opens lets the room dip before the valve
has opened far enough to hold it again. The review of ticket 08 found that
one step down counted as "not held" and brought `detected` back each time,
and that a dip let the heating shortfall learn the door as usual before it
was found.
"""

from __future__ import annotations

import math

from hypothesis import given, settings, strategies as st

from tests.heated_room import TARGET, HeatedRoom, Watch, entries

DOOR_KELVIN_PER_MIN = -0.015
TENTHS_BOUNDARY = 20.45
HOLDING_VALVE_PERCENT = 30.0


def _learned_room() -> HeatedRoom:
    """Return a room past its learning phase, held at its target."""
    room = HeatedRoom().learn()
    room.run(
        2.0,
        valve_percent=lambda _: HOLDING_VALVE_PERCENT,
        room_temperature=lambda _: TARGET,
    )
    assert room.watches[-1] is Watch.MONITORING
    return room


@settings(max_examples=25, deadline=None)
@given(
    amplitude_kelvin=st.floats(min_value=0.02, max_value=0.09),
    period_minutes=st.floats(min_value=30.0, max_value=240.0),
    phase=st.floats(min_value=0.0, max_value=2.0 * math.pi),
    valve_percent=st.floats(min_value=40.0, max_value=90.0),
)
def test_a_held_room_wandering_across_a_tenths_boundary_enters_detected_once(
    amplitude_kelvin: float, period_minutes: float, phase: float, valve_percent: float
) -> None:
    """The heating makes up for the loss for 8 hours; the sensor flips by one step.

    The true temperature wanders around 20.45 °C, so the sensor reads 20.4
    and 20.5 in turn, whatever the wander's amplitude, period and phase.
    """
    room = _learned_room()

    watches = room.run(
        8.0,
        valve_percent=lambda _: valve_percent,
        room_temperature=lambda minutes: (
            TENTHS_BOUNDARY
            + amplitude_kelvin
            * math.sin(2.0 * math.pi * minutes / period_minutes + phase)
        ),
        extra_kelvin_per_min=lambda _: DOOR_KELVIN_PER_MIN,
    )

    assert entries(watches, Watch.DETECTED) == 1


def _dip_room_temperature(minutes: float) -> float:
    """Return a room that falls 0.3 K in 90 minutes and takes 90 more to recover."""
    if minutes <= 90.0:
        return TARGET - 0.3 * minutes / 90.0
    if minutes <= 180.0:
        return TARGET - 0.3 + 0.3 * (minutes - 90.0) / 90.0
    return TARGET


def _dip_valve_percent(minutes: float) -> float:
    """Return a valve that opens from the holding opening to 80 % within the dip."""
    if minutes <= 90.0:
        return HOLDING_VALVE_PERCENT + (80.0 - HOLDING_VALVE_PERCENT) * minutes / 90.0
    if minutes <= 180.0:
        return 80.0
    return 60.0


def test_a_door_that_lets_the_room_dip_is_found_once_and_not_learned_as_usual() -> None:
    """The door opens, the room dips by 0.3 K, and the heating holds it again.

    The observer reads the door as it builds up over 30 minutes. The loss
    is found once, it is still found 8 hours later, and the heating
    shortfall has not taken the door in.
    """
    room = _learned_room()
    before = room.tracker.heating_shortfall_kelvin_per_min

    watches = room.run(
        8.0,
        valve_percent=_dip_valve_percent,
        room_temperature=_dip_room_temperature,
        extra_kelvin_per_min=lambda minutes: (
            DOOR_KELVIN_PER_MIN * min(1.0, minutes / 30.0)
        ),
    )

    assert entries(watches, Watch.DETECTED) == 1
    assert watches[-1] is Watch.DETECTED
    assert abs(room.tracker.heating_shortfall_kelvin_per_min - before) <= 0.005
