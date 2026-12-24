"""A learned heating shortfall follows only heating steps on which heat arrives.

The shortfall is the error of the radiator model while the room heats. Under
an open valve whose radiator stays cold, the observer reads missing heat
instead. The watch reads `monitoring` there while it reads no loss, so the
watch alone does not keep missing heat out of the shortfall.
"""

from __future__ import annotations

from tests.heated_room import TARGET, HeatedRoom, Watch

VALVE_PERCENT = 40.0
MISSING_HEAT_BELOW_THE_LOSS_LIMIT = -0.004
CYCLES = 6


def _shortfalls_over_half_an_hour(*, radiator_hot: bool) -> list[float]:
    """Return the shortfall after each cycle, all of which read `monitoring`."""
    room = HeatedRoom().learn()
    room.run(
        2.0, valve_percent=lambda _: VALVE_PERCENT, room_temperature=lambda _: TARGET
    )
    before = len(room.shortfalls)
    for _ in range(CYCLES):
        watch = room.cycle(
            valve_percent=VALVE_PERCENT,
            extra_kelvin_per_min=MISSING_HEAT_BELOW_THE_LOSS_LIMIT,
            radiator_hot=radiator_hot,
        )
        assert watch is Watch.MONITORING
    return room.shortfalls[before:]


def test_missing_heat_is_not_learned_as_the_usual_shortfall() -> None:
    """From the first cycle that shows no heat on, the shortfall stands still."""
    assert len(set(_shortfalls_over_half_an_hour(radiator_hot=False))) == 1


def test_the_same_reading_next_to_a_hot_radiator_is_learned() -> None:
    """Heat arrives, so the reading is the radiator model's own error."""
    assert len(set(_shortfalls_over_half_an_hour(radiator_hot=True))) == CYCLES
