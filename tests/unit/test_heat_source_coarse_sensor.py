"""One heat source switches its flag on once and off once, whatever the sensor steps do.

A room sensor that reports 0.1 K steps up to an hour apart makes the cooling
residual jump at each step, and the observer disturbance ramp between two of
them. The band between start and release of the residual is wider than one
sensor step over the cooling window, so neither moves the flag twice.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from tests.heated_room import CYCLE_SECONDS, HeatedRoom

CYCLE_MINUTES = CYCLE_SECONDS / 60.0
SAWTOOTH_PEAK_TO_PEAK_KELVIN_PER_MIN = 0.005


def _run(
    room: HeatedRoom, *, minutes: float, residual: float, disturbance: float
) -> list[bool]:
    """Move the room at its passive rate plus ``residual`` with the valve shut.

    The disturbance ramps up while the sensor stands on one tenth and falls
    back with the next step, as in a measured room.
    """
    flags: list[bool] = []
    for _ in range(round(minutes / CYCLE_MINUTES)):
        true_temperature = (
            room.room_temperature
            + (room.passive_kelvin_per_min + residual) * CYCLE_MINUTES
        )
        position = (0.05 - true_temperature) % 0.1 / 0.1
        room.cycle(
            valve_percent=0.0,
            room_temperature=true_temperature,
            disturbance_kelvin_per_min=disturbance
            + SAWTOOTH_PEAK_TO_PEAK_KELVIN_PER_MIN * (position - 0.5),
        )
        flags.append(room.tracker.heat_source_active)
    return flags


@settings(max_examples=300, deadline=None)
@given(
    start_temperature=st.floats(min_value=20.0, max_value=20.1),
    minutes_per_step=st.floats(min_value=25.0, max_value=60.0),
    residual=st.one_of(
        st.floats(min_value=0.001, max_value=0.005),
        st.floats(min_value=0.0, max_value=0.03),
    ),
    disturbance=st.floats(min_value=0.0, max_value=0.04),
    source_hours=st.floats(min_value=0.5, max_value=12.0),
)
def test_a_source_switches_the_flag_on_and_off_at_most_once(
    start_temperature: float,
    minutes_per_step: float,
    residual: float,
    disturbance: float,
    source_hours: float,
) -> None:
    """Quiet rest, one source of any strength and length, and quiet rest again."""
    room = HeatedRoom(
        room_temperature=start_temperature,
        passive_kelvin_per_min=-0.1 / minutes_per_step,
    )

    flags = _run(room, minutes=240, residual=0.0, disturbance=0.0)
    assert not any(flags)
    flags += _run(
        room, minutes=source_hours * 60.0, residual=residual, disturbance=disturbance
    )
    flags += _run(room, minutes=480, residual=0.0, disturbance=0.0)

    switched_on = sum(now and not before for before, now in zip(flags, flags[1:]))
    assert switched_on <= 1
    assert flags[-1] is False
