"""The room-level settings the quick setup derives from the room type."""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.quick_setup_rules import (
    QuickRoom,
    QuickRoomSettings,
    RoomSize,
    RoomType,
    room_settings,
)

BATHROOM_DELAYS = (60, 60, 150, 90)
OTHER_ROOM_DELAYS = (120, 180, 150, 90)


def _delays(settings: QuickRoomSettings) -> tuple[int, int, int, int]:
    return (
        settings.window_open_delay_seconds,
        settings.window_close_delay_seconds,
        settings.door_open_delay_seconds,
        settings.door_close_delay_seconds,
    )


def _room(room_type: RoomType, *, outdoor: bool = False) -> QuickRoom:
    return QuickRoom(
        room_type=room_type, room_size=RoomSize.AUTO, has_outdoor_source=outdoor
    )


def test_a_room_without_an_outdoor_source_defaults_to_none():
    assert QuickRoom(RoomType.LIVING, RoomSize.AUTO).has_outdoor_source is False


def test_a_bathroom_gets_a_tight_tolerance_and_short_window_delays():
    settings = room_settings(_room(RoomType.BATHROOM))

    assert settings.tolerance == 0.1
    assert _delays(settings) == BATHROOM_DELAYS


@pytest.mark.parametrize(
    "room_type", [kind for kind in RoomType if kind is not RoomType.BATHROOM]
)
def test_every_other_room_gets_the_wider_tolerance_and_longer_window_delays(
    room_type: RoomType,
):
    settings = room_settings(_room(room_type))

    assert settings.tolerance == 0.3
    assert _delays(settings) == OTHER_ROOM_DELAYS


@pytest.mark.parametrize("room_size", list(RoomSize))
def test_the_room_size_does_not_change_the_room_settings(room_size: RoomSize):
    room = QuickRoom(RoomType.LIVING, room_size, has_outdoor_source=True)

    assert room_settings(room) == room_settings(_room(RoomType.LIVING, outdoor=True))


@pytest.mark.parametrize(
    ("room_type", "summer_cutoff"),
    [
        (RoomType.BATHROOM, 17),
        (RoomType.LIVING, 16),
        (RoomType.BEDROOM, 16),
        (RoomType.KITCHEN, 16),
        (RoomType.OTHER, 16),
    ],
)
def test_an_outdoor_source_sets_the_summer_cutoff(
    room_type: RoomType, summer_cutoff: int
):
    assert (
        room_settings(_room(room_type, outdoor=True)).off_temperature == summer_cutoff
    )


@pytest.mark.parametrize("room_type", list(RoomType))
def test_without_an_outdoor_source_there_is_no_summer_cutoff(room_type: RoomType):
    assert room_settings(_room(room_type)).off_temperature is None
