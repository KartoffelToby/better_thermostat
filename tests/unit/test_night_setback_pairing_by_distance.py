"""Two episodes pair by the distance of their starts, not by their calendar days.

A night setback that starts near midnight starts before it on one night and
after it on the next. Paired by calendar day, 23:50 and 00:10 two days later
learn nothing, while 23:50 and 23:40 the next day do. The region pairs two
episodes whose starts lie 12 to 36 hours apart and share 30 minutes of the day.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from hypothesis import assume, given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackChange,
    step,
)

BERLIN = ZoneInfo("Europe/Berlin")
FIRST_START = datetime(2026, 12, 1, tzinfo=BERLIN)
MINUTES_PER_DAY = 1440


def _episode(
    state: NightSetbackState, start: datetime, end: datetime
) -> NightSetbackState:
    state = step(state, now=start, supply_missing=True)
    return step(state, now=end, supply_missing=False)


def _minutes_of_day(start: datetime, length: int) -> set[int]:
    first = start.hour * 60 + start.minute
    return {(first + minute) % MINUTES_PER_DAY for minute in range(length)}


def test_starts_at_23_50_and_at_00_10_two_calendar_days_later_learn_a_window():
    first_start = datetime(2026, 12, 1, 23, 50, tzinfo=BERLIN)
    second_start = datetime(2026, 12, 3, 0, 10, tzinfo=BERLIN)
    state = _episode(
        NightSetbackState(), first_start, datetime(2026, 12, 2, 5, 0, tzinfo=BERLIN)
    )

    state = _episode(state, second_start, datetime(2026, 12, 3, 5, 0, tzinfo=BERLIN))

    assert second_start - first_start == timedelta(days=1, minutes=20)
    assert state.change is SetbackChange.LEARNED
    assert state.window is not None
    assert (state.window.start, state.window.end) == (time(23, 50), time(5, 0))


starts = st.integers(min_value=0, max_value=MINUTES_PER_DAY - 1)
lengths = st.integers(min_value=30, max_value=6 * 60)


@settings(max_examples=300, deadline=None)
@given(first_start=starts, first_length=lengths, second_length=lengths, data=st.data())
def test_starts_12_to_36_hours_apart_that_share_30_minutes_learn_a_window(
    first_start: int, first_length: int, second_length: int, data: st.DataObject
) -> None:
    """Shift the second start by a day and by less than both lengths allow.

    Two episodes of at most 6 hours share 30 minutes of the day only when
    their starts lie 18.5 to 29.5 hours apart, inside the 12 to 36 hours.
    """
    shift = data.draw(
        st.integers(min_value=-(second_length - 30), max_value=first_length - 30)
    )
    distance = MINUTES_PER_DAY + shift
    first = FIRST_START + timedelta(minutes=first_start)
    second = first + timedelta(minutes=distance)
    shared = _minutes_of_day(first, first_length) & _minutes_of_day(
        second, second_length
    )

    state = _episode(
        NightSetbackState(), first, first + timedelta(minutes=first_length)
    )
    state = _episode(state, second, second + timedelta(minutes=second_length))

    assert 12 * 60 <= distance <= 36 * 60
    assert len(shared) >= 30
    assert state.learned


@settings(max_examples=300, deadline=None)
@given(
    first_start=starts,
    first_length=lengths,
    distance=st.integers(min_value=1, max_value=12 * 60 - 1)
    | st.integers(min_value=36 * 60 + 1, max_value=5 * MINUTES_PER_DAY),
    second_length=lengths,
)
def test_starts_less_than_12_or_more_than_36_hours_apart_learn_no_window(
    first_start: int, first_length: int, distance: int, second_length: int
) -> None:
    first = FIRST_START + timedelta(minutes=first_start)
    second = first + timedelta(minutes=distance)
    assume(distance > first_length)

    state = _episode(
        NightSetbackState(), first, first + timedelta(minutes=first_length)
    )
    state = _episode(state, second, second + timedelta(minutes=second_length))

    assert not state.learned


def test_two_episodes_that_overlap_at_both_ends_of_the_day_learn_no_window():
    """20:00 to 10:00, then 08:00 to 22:00 36 hours later: they cover the whole day."""
    state = _episode(
        NightSetbackState(),
        datetime(2026, 12, 1, 20, 0, tzinfo=BERLIN),
        datetime(2026, 12, 2, 10, 0, tzinfo=BERLIN),
    )

    state = _episode(
        state,
        datetime(2026, 12, 3, 8, 0, tzinfo=BERLIN),
        datetime(2026, 12, 3, 22, 0, tzinfo=BERLIN),
    )

    assert not state.learned
