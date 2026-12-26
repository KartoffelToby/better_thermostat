"""When a TRV below its last peak still stands on a hot radiator.

In the recorded home the valve opened onto a cold boiler with the TRV 1.5 to
4.4 K above the room. While the burner cycled, a TRV that had dropped by 1 K
still stood 6 K or more above the room and had kept 60 % of its excess.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import WorldSnapshot
from tests.unit.test_loss_start_needs_heat import HELD, _room, _watches

Watch = an.ParasiticLossWatch


def _held_room_with_a_trv(excess: float, drop: float) -> list[Watch]:
    """Return the watch of a held room whose observer reads a loss.

    Both TRVs stand ``excess`` above the room and ``drop`` below their highest
    reading of the last hour.
    """

    def _at(now_monotonic: float) -> WorldSnapshot:
        return _room(
            now_monotonic, valve_percent=60.0, trv_excess=excess, trv_drop=drop, **HELD
        )

    return _watches(_at)


@pytest.mark.parametrize(
    ("excess", "drop"), [(13.0, 6.0), (13.0, 2.0), (6.5, 1.8), (6.5, 4.0)]
)
def test_a_hot_radiator_between_two_burner_starts_gives_heat(
    excess: float, drop: float
) -> None:
    """The loss is checked and found, as next to a radiator that holds its heat."""
    assert _held_room_with_a_trv(excess, drop)[-1] is Watch.DETECTED


@pytest.mark.parametrize(
    ("excess", "drop"), [(3.4, 1.0), (4.4, 1.5), (5.5, 1.5), (6.5, 5.0), (10.0, 9.0)]
)
def test_a_radiator_that_lost_its_heat_starts_no_loss(
    excess: float, drop: float
) -> None:
    """Little is left above the room, or most of what was there is gone."""
    assert set(_held_room_with_a_trv(excess, drop)) == {Watch.PAUSED}


def test_a_room_without_a_temperature_shows_no_heat() -> None:
    """Its TRVs cannot be compared with it, so the shortfall learns nothing."""
    room = _room(300.0, valve_percent=60.0, trv_excess=10.0, trv_drop=0.0, **HELD)
    unread = replace(room, room_temperature=None, room_temperature_filtered=None)

    assert not an.open_valve_without_steady_heat(room, tuple(room.trvs))
    assert an.open_valve_without_steady_heat(unread, tuple(unread.trvs))
