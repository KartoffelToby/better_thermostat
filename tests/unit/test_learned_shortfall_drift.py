"""How fast, and when, a learned heating shortfall follows the room.

Once learned, the heating shortfall is the reference a loss the heating
makes up for is read against. A door that opens first lets the room fall
slowly, too slowly for either signature, and the review of ticket 08 found
the shortfall taking the door in within the hour. A restart left the found
loss to be learned away in the hour the watch reads `paused`. So a learned
shortfall follows the room slowly, at most 0.01 K/min per hour of heating,
and only while the watch reads `monitoring`.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from tests.heated_room import CYCLE_SECONDS, TARGET, HeatedRoom, Watch

MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR = 0.01
HOLDING_VALVE_PERCENT = 40.0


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


@settings(max_examples=40, deadline=None)
@given(
    cycles=st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=100.0),
            st.floats(min_value=-0.05, max_value=0.05),
            st.floats(min_value=-0.3, max_value=0.3),
        ),
        min_size=1,
        max_size=60,
    )
)
def test_a_learned_shortfall_moves_at_most_its_drift_per_hour_of_heating(
    cycles: list[tuple[float, float, float]],
) -> None:
    """Whatever the openings, disturbances and room, one heating step moves it little.

    A step whose opening in effect is 0 % is no heating step, and a step
    after a cycle whose watch read anything but `monitoring` teaches
    nothing: neither moves it at all.
    """
    room = _learned_room()
    step_limit = MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR * CYCLE_SECONDS / 3600.0

    for valve_percent, disturbance, room_offset in cycles:
        heating = room.valve_percent > 0.0
        monitoring = room.watches[-1] is Watch.MONITORING
        before = room.tracker.heating_shortfall_kelvin_per_min
        room.cycle(
            valve_percent=valve_percent,
            room_temperature=TARGET + room_offset,
            disturbance_kelvin_per_min=disturbance,
        )
        moved = abs(room.tracker.heating_shortfall_kelvin_per_min - before)

        assert moved <= (step_limit + 1e-12 if heating and monitoring else 0.0)


def test_in_the_hour_after_a_restart_the_shortfall_does_not_move() -> None:
    """The watch reads `paused` until the room's cooling is known again.

    The door that was found before the restart is still open: the observer
    reads it on top of the usual shortfall.
    """
    room = _learned_room()
    room.restart()
    restored = room.tracker.heating_shortfall_kelvin_per_min

    watches = room.run(
        1.0,
        valve_percent=lambda _: 70.0,
        room_temperature=lambda _: TARGET,
        extra_kelvin_per_min=lambda _: -0.015,
    )

    assert set(watches) == {Watch.PAUSED}
    assert room.tracker.heating_shortfall_kelvin_per_min == restored


def test_a_loss_the_watch_reads_after_a_warm_up_is_not_learned() -> None:
    """The room has just warmed up by 0.6 K, so the loss starts no finding.

    The room was held 0.6 K below its target for 6 hours and then reaches
    it, its valve open wider, while a door opens. Once the watch reads
    `loss_after_warm_up` instead of `monitoring`, the shortfall holds for as
    long as it does.
    """
    room = _learned_room()
    room.run(
        6.0,
        valve_percent=lambda _: HOLDING_VALVE_PERCENT,
        room_temperature=lambda _: TARGET - 0.6,
    )
    start = len(room.watches)

    room.run(
        2.0,
        valve_percent=lambda _: 70.0,
        room_temperature=lambda _: TARGET,
        extra_kelvin_per_min=lambda _: -0.015,
    )
    read_after_warm_up = [
        index
        for index in range(start + 1, len(room.watches))
        if room.watches[index - 1] is Watch.LOSS_AFTER_WARM_UP
    ]

    assert len(read_after_warm_up) * CYCLE_SECONDS >= 3600.0
    assert all(
        room.shortfalls[index] == room.shortfalls[index - 1]
        for index in read_after_warm_up
    )
