"""A TRV that offers AUTO and no HEAT mode heats in AUTO after the quick setup."""

from __future__ import annotations

from custom_components.better_thermostat.utils.quick_setup_rules import (
    QuickRoom,
    RoomSize,
    RoomType,
    trv_settings,
)
from custom_components.better_thermostat.utils.trv_facts import TrvFacts

LIVING_ROOM = QuickRoom(room_type=RoomType.LIVING, room_size=RoomSize.AUTO)


def test_a_trv_that_heats_only_in_auto_gets_heat_auto_swapped() -> None:
    facts = TrvFacts(offers_off_mode=True, heats_only_in_auto=True)

    assert trv_settings(LIVING_ROOM, facts).heat_auto_swapped is True


def test_a_trv_with_a_heat_mode_keeps_heat_auto_swapped_off() -> None:
    facts = TrvFacts(offers_off_mode=True)

    assert trv_settings(LIVING_ROOM, facts).heat_auto_swapped is False
