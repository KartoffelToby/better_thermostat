"""The room recovers from an open contact for as long as the contact was open.

The recovery lasts at least 15 and at most 120 minutes, and openings that
follow each other within a recovery add up.
"""

from __future__ import annotations

from hypothesis import given, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactReading,
    ContactRecovery,
    recovery_after_restart,
    step,
)

MINUTE = 60.0
SHORTEST = 15 * MINUTE
LONGEST = 120 * MINUTE

OPEN = ContactReading(reported_open=True, confirmed_open=True)
OPENING = ContactReading(reported_open=True, confirmed_open=False)
CLOSING = ContactReading(reported_open=False, confirmed_open=True)
CLOSED = ContactReading(reported_open=False, confirmed_open=False)


def _aired(minutes: float, *, start: float = 0.0) -> ContactRecovery:
    """Return the recovery of a room aired for ``minutes`` from ``start`` on."""
    recovery = step(ContactRecovery(), OPEN, start)
    return step(recovery, CLOSED, start + minutes * MINUTE)


def _held_until(recovery: ContactRecovery, closed_at: float, length: float) -> bool:
    """Return whether the hold lasts ``length`` seconds from ``closed_at``, no longer."""
    return recovery.holds_learning(
        closed_at + length - 1.0
    ) and not recovery.holds_learning(closed_at + length + 1.0)


def test_a_room_that_was_never_aired_holds_nothing():
    """Without an opening there is nothing to recover from."""
    recovery = step(ContactRecovery(), CLOSED, 100.0)
    assert not recovery.holds_learning(100.0)


@pytest.mark.parametrize(
    ("open_minutes", "recovery_minutes"),
    [(1, 15), (15, 15), (75, 75), (81, 81), (120, 120), (600, 120)],
)
def test_the_recovery_is_as_long_as_the_opening(open_minutes, recovery_minutes):
    """81 minutes open take 81 minutes; the bounds are 15 and 120 minutes."""
    assert _held_until(
        _aired(open_minutes), open_minutes * MINUTE, recovery_minutes * MINUTE
    )


def test_an_open_contact_holds_learning_however_long_it_stays_open():
    """An opening has no upper bound; only the recovery after it has."""
    recovery = step(ContactRecovery(), OPEN, 0.0)
    assert recovery.holds_learning(48 * 60 * MINUTE)


@given(
    openings=st.lists(
        st.tuples(
            st.floats(min_value=0.1, max_value=400.0),
            st.floats(min_value=0.0, max_value=0.99),
        ),
        min_size=1,
        max_size=8,
    ),
    start=st.floats(min_value=0.0, max_value=1e6),
)
def test_openings_within_a_recovery_add_up(openings, start):
    """Openings that each begin within the last recovery count as one long one.

    Each pair is how long the contact was open, in minutes, and the share of
    the recovery that passed before it opened again.
    """
    recovery = ContactRecovery()
    now = start
    open_seconds = 0.0
    length = 0.0
    for open_minutes, share_passed in openings:
        now += share_passed * length
        recovery = step(recovery, OPEN, now)
        assert recovery.holds_learning(now)
        now += open_minutes * MINUTE
        open_seconds += open_minutes * MINUTE
        recovery = step(recovery, CLOSED, now)
        length = min(max(open_seconds, SHORTEST), LONGEST)
        assert _held_until(recovery, now, length)


@given(
    first_minutes=st.floats(min_value=0.1, max_value=400.0),
    second_minutes=st.floats(min_value=0.1, max_value=400.0),
    pause_minutes=st.floats(min_value=0.1, max_value=1000.0),
)
def test_an_opening_after_the_recovery_counts_alone(
    first_minutes, second_minutes, pause_minutes
):
    """A room that has recovered owes nothing for the opening before."""
    first_end = first_minutes * MINUTE
    recovered = first_end + min(max(first_end, SHORTEST), LONGEST)
    opened = recovered + pause_minutes * MINUTE
    recovery = step(_aired(first_minutes), OPEN, opened)
    closed = opened + second_minutes * MINUTE
    recovery = step(recovery, CLOSED, closed)
    assert _held_until(
        recovery, closed, min(max(second_minutes * MINUTE, SHORTEST), LONGEST)
    )


def _steps(*readings: tuple[float, ContactReading]) -> ContactRecovery:
    """Step a fresh region through readings, each with its time in minutes."""
    recovery = ContactRecovery()
    for minutes, reading in readings:
        recovery = step(recovery, reading, minutes * MINUTE)
    return recovery


def test_an_opening_shorter_than_its_open_delay_is_no_opening():
    """The delay is the user's word for what is too short to count.

    Learning still waits while the contact reports open, because the delay
    can yet confirm the opening.
    """
    opening = _steps((0, OPENING))
    assert opening.holds_learning(MINUTE)
    flap = _steps((0, OPENING), (2, CLOSED))
    assert not flap.holds_learning(2 * MINUTE)


def test_a_short_flap_leaves_a_running_recovery_as_it_is():
    """An opening that does not count neither ends nor lengthens a recovery."""
    recovery = _steps((0, OPEN), (40, CLOSED), (50, OPENING), (51, CLOSED))
    assert _held_until(recovery, 40 * MINUTE, 40 * MINUTE)


def test_a_confirmed_opening_counts_from_the_moment_the_contact_opened():
    """The room cools during the open delay too."""
    recovery = _steps((0, OPENING), (10, OPEN), (40, CLOSED))
    assert _held_until(recovery, 40 * MINUTE, 40 * MINUTE)


def test_a_recovery_counts_from_the_moment_the_contact_closed():
    """The close delay holds the heating, not the walls: it is recovery time."""
    recovery = _steps((0, OPEN), (40, CLOSING), (45, CLOSED))
    assert _held_until(recovery, 40 * MINUTE, 40 * MINUTE)


def test_a_contact_that_opens_again_in_its_close_delay_was_never_closed():
    """One opening with a flap in it is one opening."""
    recovery = _steps((0, OPEN), (20, CLOSING), (21, OPEN), (50, CLOSED))
    assert _held_until(recovery, 50 * MINUTE, 50 * MINUTE)


@pytest.mark.parametrize(
    "readings",
    [
        pytest.param(
            ((0, ContactReading(True, True, change_seen=False)), (5, CLOSED)),
            id="open_at_the_first_reading",
        ),
        pytest.param(
            ((0, OPEN), (5, ContactReading(False, False, change_seen=False))),
            id="lost_while_open",
        ),
        pytest.param(
            (
                (0, OPEN),
                (4, ContactReading(False, True, change_seen=False)),
                (5, CLOSED),
            ),
            id="lost_while_open_with_a_close_delay",
        ),
    ],
)
def test_an_opening_of_unknown_length_gets_the_longest_recovery(readings):
    """Without its start or its end an opening may have been a long one."""
    assert _held_until(_steps(*readings), 5 * MINUTE, LONGEST)


def test_a_restart_in_an_opening_or_a_recovery_gets_the_longest_recovery():
    """How long the contact was open before the restart is not known."""
    assert _held_until(recovery_after_restart(300.0), 300.0, LONGEST)


def test_an_opening_after_such_a_restart_adds_to_the_longest_recovery():
    """A minute of airing in that recovery starts the longest one again."""
    recovery = step(recovery_after_restart(0.0), OPEN, 10 * MINUTE)
    recovery = step(recovery, CLOSED, 11 * MINUTE)
    assert _held_until(recovery, 11 * MINUTE, LONGEST)


def test_a_contact_lost_after_it_closed_leaves_the_length_known():
    """The close was seen; what the sensor does in the close delay is its own."""
    recovery = _steps(
        (0, OPEN),
        (40, CLOSING),
        (42, ContactReading(False, True, change_seen=False)),
        (45, CLOSED),
    )
    assert _held_until(recovery, 40 * MINUTE, 40 * MINUTE)
