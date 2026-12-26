"""A radiator that loses its heat teaches no heating shortfall.

Between two burner starts a hot radiator gives off heat, so a loss can be
judged next to it. It gives off less than its valve opening promises, though.
A shortfall learned from the falling half of each burner cycle stood six times
too deep, and a door that opened later was taken for the room's usual reading.
"""

from __future__ import annotations

import pytest

from tests.heated_room import TARGET, HeatedRoom, Watch

VALVE_PERCENT = 40.0
PEAK_EXCESS_KELVIN = 16.0
CYCLES = 5


def _shortfalls_after_a_peak(*, drop_per_cycle_kelvin: float) -> list[float]:
    """Return the shortfall of each cycle after the radiators peaked.

    The observer reads a little less heat than usual, as it does while the
    radiators cool, and the watch reads `monitoring` throughout.
    """
    room = HeatedRoom().learn()
    room.run(
        2.0, valve_percent=lambda _: VALVE_PERCENT, room_temperature=lambda _: TARGET
    )
    room.cycle(valve_percent=VALVE_PERCENT, radiator_excess_kelvin=PEAK_EXCESS_KELVIN)
    before = len(room.shortfalls)
    for index in range(1, CYCLES + 1):
        watch = room.cycle(
            valve_percent=VALVE_PERCENT,
            extra_kelvin_per_min=-0.004,
            radiator_excess_kelvin=PEAK_EXCESS_KELVIN - index * drop_per_cycle_kelvin,
        )
        assert watch is Watch.MONITORING
    return room.shortfalls[before:]


def test_the_falling_half_of_a_burner_cycle_teaches_nothing() -> None:
    """The radiator falls by 1.2 K a cycle and stays 10 K above the room."""
    first, *later = _shortfalls_after_a_peak(drop_per_cycle_kelvin=1.2)

    assert later == [first] * len(later)


@pytest.mark.parametrize("drop", [0.0, 0.1])
def test_a_radiator_that_holds_its_heat_teaches_it(drop: float) -> None:
    """The same readings next to a steady radiator move the shortfall each cycle."""
    assert len(set(_shortfalls_after_a_peak(drop_per_cycle_kelvin=drop))) == CYCLES
