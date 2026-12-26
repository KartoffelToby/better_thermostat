"""A found loss the heating made up for ends once the room stands above its target.

A found loss holds learning, and MPC v2 then holds its disturbance: after
the door closes, the observer still reads the loss. The heating that made
up for the door now gives the room more than it loses, and the room rises
above its target. A room above its target is no loss the heating makes up
for, so the found loss recovers, over the 90 minutes of the cooling window.
"""

from __future__ import annotations

from tests.heated_room import TARGET, HeatedRoom, Watch, entries

DOOR_KELVIN_PER_MIN = -0.015
DOOR_VALVE_PERCENT = 70.0
CYCLES_IN_THREE_HOURS = 36


def _room_with_a_found_door() -> tuple[HeatedRoom, float]:
    """Return a learned room whose door was found, and the disturbance read then."""
    room = HeatedRoom().learn()
    room.run(2.0, valve_percent=lambda _: 40.0, room_temperature=lambda _: TARGET)
    room.run(
        3.0,
        valve_percent=lambda _: DOOR_VALVE_PERCENT,
        room_temperature=lambda _: TARGET,
        extra_kelvin_per_min=lambda _: DOOR_KELVIN_PER_MIN,
    )
    assert room.watches[-1] is Watch.DETECTED
    return room, room.disturbance(DOOR_KELVIN_PER_MIN)


def _held_reading(
    room: HeatedRoom, held: float, room_temperature: float
) -> list[Watch]:
    """Run 3 hours in which the observer holds ``held`` and the room stands still."""
    return [
        room.cycle(
            valve_percent=DOOR_VALVE_PERCENT,
            room_temperature=room_temperature,
            disturbance_kelvin_per_min=held,
        )
        for _ in range(CYCLES_IN_THREE_HOURS)
    ]


def test_the_door_closes_and_the_room_rises_above_its_target() -> None:
    """The room reads one sensor step above its target; the loss clears once.

    It stays found for the 90 minutes of the cooling window and is back on
    `monitoring` within 2 hours.
    """
    room, held = _room_with_a_found_door()

    watches = _held_reading(room, held, TARGET + 0.1)

    assert watches[: 90 // 5 - 1] == [Watch.DETECTED] * (90 // 5 - 1)
    assert watches[120 // 5 - 1] is Watch.MONITORING
    assert entries(watches, Watch.MONITORING) == 1
    assert Watch.DETECTED not in watches[120 // 5 - 1 :]


def test_a_room_held_at_its_target_with_the_loss_read_stays_found() -> None:
    """The same reading with the room at its target is an open door: it stays found."""
    room, held = _room_with_a_found_door()

    watches = _held_reading(room, held, TARGET)

    assert set(watches) == {Watch.DETECTED}
