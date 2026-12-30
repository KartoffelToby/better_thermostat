"""An opening whose end no contact reported may still go on.

A contact that is lost while it is open counts as closed, so the heating goes
on. The room may still be open then, so learning waits the longest recovery.
That held for the contact that began the opening, and not for a second one.
"""

from __future__ import annotations

import asyncio
from typing import Literal

from homeassistant.const import STATE_UNAVAILABLE
from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.events.contact import DOOR, WINDOW, ContactRole
from tests.unit.test_contact_recovery_events import Contacts

OPEN_DELAY = 10 * 60.0
SHORTEST_MINUTES = 15.0
LONGEST_MINUTES = 120.0

type Word = Literal["on", "off", "unavailable"]
type Report = tuple[ContactRole, Word]


async def _reported(room: Contacts, *reports: tuple[float, ContactRole, str]) -> None:
    for minute, role, word in reports:
        await room.report(role, word, at_minute=minute)


def _held_for(room: Contacts, closed_at: float, minutes: float) -> bool:
    """Return whether the hold ends ``minutes`` after ``closed_at``, within a minute."""
    return room.held_at(closed_at + minutes - 1) and not room.held_at(
        closed_at + minutes + 1
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_contact",
    [
        pytest.param(((1, DOOR, "on"), (5, DOOR, STATE_UNAVAILABLE)), id="lost_open"),
        pytest.param(
            ((1, DOOR, STATE_UNAVAILABLE), (5, DOOR, "on"), (6, DOOR, "off")),
            id="comes_back_open",
        ),
    ],
)
async def test_a_second_contact_can_make_the_length_unknown(second_contact) -> None:
    """The window is open from 0 to 10; the door may have been open for longer."""
    room = Contacts()
    await _reported(room, (0, WINDOW, "on"), *second_contact, (10, WINDOW, "off"))

    assert _held_for(room, 10, LONGEST_MINUTES)


@pytest.mark.asyncio
async def test_a_contact_lost_within_its_open_delay_may_still_be_open() -> None:
    """Nothing says that it closed, so the opening is not too short to count."""
    room = Contacts(open_delay=OPEN_DELAY)
    await _reported(room, (0, WINDOW, "on"), (2, WINDOW, STATE_UNAVAILABLE))

    assert _held_for(room, 2, LONGEST_MINUTES)


@pytest.mark.asyncio
async def test_a_door_lost_within_its_open_delay_next_to_an_open_window() -> None:
    """The window closes and is seen to; the door is not."""
    room = Contacts(open_delay=OPEN_DELAY)
    await _reported(room, (0, WINDOW, "on"))
    await room.settle(WINDOW, at_minute=10)
    await _reported(
        room, (12, DOOR, "on"), (14, DOOR, STATE_UNAVAILABLE), (30, WINDOW, "off")
    )

    assert _held_for(room, 30, LONGEST_MINUTES)


@pytest.mark.asyncio
async def test_a_contact_the_settle_worker_finds_lost_was_not_seen_to_close() -> None:
    """The worker can read the sensor before the event of its loss arrives."""
    room = Contacts(open_delay=OPEN_DELAY)
    await _reported(room, (0, WINDOW, "on"))
    room.lose(WINDOW)
    await room.settle(WINDOW, at_minute=10)

    assert _held_for(room, 10, LONGEST_MINUTES)


@pytest.mark.asyncio
@pytest.mark.parametrize("open_delay", [0.0, OPEN_DELAY])
async def test_an_attribute_update_leaves_the_length_known(open_delay: float) -> None:
    """A battery level reported from an open contact says nothing about the opening."""
    room = Contacts(open_delay=open_delay)
    await _reported(room, (0, WINDOW, "on"), (3, WINDOW, "on"))
    await room.settle(WINDOW, at_minute=10)
    await _reported(room, (20, WINDOW, "on"), (40, WINDOW, "off"))

    assert _held_for(room, 40, 40)


@pytest.mark.asyncio
async def test_an_attribute_update_within_the_open_delay_keeps_a_flap_a_flap() -> None:
    """Opened, updated and closed again within the delay: no opening."""
    room = Contacts(open_delay=OPEN_DELAY)
    await _reported(room, (0, WINDOW, "on"), (1, WINDOW, "on"), (2, WINDOW, "off"))

    assert not room.held_at(2)


def _expected_hold(reports: list[Report]) -> tuple[float | None, bool, bool]:
    """Return when the last opening ended, and whether it and all others were seen.

    The reports are a minute apart. Told from the contacts alone: the room is
    open while any contact last reported ``on``. ``None`` stands for a room
    that is open at the end or was never open.
    """
    last: dict[str, str] = {"window": "off", "door": "off"}
    ended: float | None = None
    seen = all_seen = True
    for minute, (role, word) in enumerate(reports):
        was_open = "on" in last.values()
        before, last[role.kind] = last[role.kind], word
        is_open = "on" in last.values()
        if is_open and not was_open:
            seen, ended = True, None
        if (before, word) in ((STATE_UNAVAILABLE, "on"), ("on", STATE_UNAVAILABLE)):
            seen = all_seen = False
        if was_open and not is_open:
            ended = float(minute)
    return ended, seen, all_seen


@settings(max_examples=300, deadline=None)
@given(
    reports=st.lists(
        st.tuples(
            st.sampled_from([WINDOW, DOOR]),
            st.sampled_from(["on", "off", STATE_UNAVAILABLE]),
        ),
        min_size=1,
        max_size=12,
    )
)
def test_any_end_no_contact_reported_gets_the_longest_recovery(
    reports: list[Report],
) -> None:
    """Over every order in which two contacts open, close and are lost.

    An opening all of whose changes were seen lasts minutes here, so its
    recovery is the shortest one, or the longest one when the opening before
    it had an unknown length.
    """
    room = Contacts()

    async def _play() -> None:
        for minute, (role, word) in enumerate(reports):
            await room.report(role, word, at_minute=minute)

    asyncio.run(_play())
    ended, seen, all_seen = _expected_hold(reports)
    if ended is None:
        assert room.bt.airing_holds_learning is any(
            word == "on" for word in dict(reports).values()
        )
    elif seen:
        assert room.held_at(ended + SHORTEST_MINUTES - 1)
        assert not (all_seen and room.held_at(ended + SHORTEST_MINUTES + 1))
    else:
        assert room.held_at(ended + LONGEST_MINUTES - 1)
        assert not room.held_at(ended + LONGEST_MINUTES + 1)
