"""Properties of the night setback region over generated supply episodes.

An episode is generated as a local day, a start minute of that day and a
length. The region only sees the steps at the start and the end of each.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackChange,
    step,
)

BERLIN = ZoneInfo("Europe/Berlin")
FIRST_DAY = datetime(2026, 12, 1, tzinfo=BERLIN)
MINUTES_PER_DAY = 1440
TWELVE_HOURS = timedelta(hours=12)


def _start(day: int, minute: int) -> datetime:
    return FIRST_DAY + timedelta(days=day, minutes=minute)


def _episode(
    state: NightSetbackState, start: datetime, end: datetime
) -> NightSetbackState:
    state = step(state, now=start, supply_missing=True)
    return step(state, now=end, supply_missing=False)


def _shared_minutes(
    first_start: int, first_length: int, second_start: int, second_length: int
) -> int:
    """Count the minutes of the day both episodes cover, minute by minute."""
    first = {(first_start + minute) % MINUTES_PER_DAY for minute in range(first_length)}
    second = {
        (second_start + minute) % MINUTES_PER_DAY for minute in range(second_length)
    }
    return len(first & second)


def _window_length(state: NightSetbackState) -> timedelta:
    assert state.window is not None
    start = datetime.combine(FIRST_DAY.date(), state.window.start)
    end = datetime.combine(FIRST_DAY.date(), state.window.end)
    return (end - start) % timedelta(days=1)


minutes = st.integers(min_value=0, max_value=MINUTES_PER_DAY - 1)
lengths = st.integers(min_value=1, max_value=16 * 60)


@settings(max_examples=200, deadline=None)
@given(start=minutes, length=lengths)
def test_one_episode_learns_no_window(start: int, length: int) -> None:
    state = _episode(NightSetbackState(), _start(0, start), _start(0, start + length))

    assert not state.learned


@settings(max_examples=200, deadline=None)
@given(
    first_start=st.integers(min_value=0, max_value=719),
    first_length=st.integers(min_value=1, max_value=360),
    pause=st.integers(min_value=1, max_value=300),
    second_length=lengths,
)
def test_two_episodes_on_the_same_day_learn_no_window(
    first_start: int, first_length: int, pause: int, second_length: int
) -> None:
    second_start = first_start + first_length + pause

    state = _episode(
        NightSetbackState(),
        _start(0, first_start),
        _start(0, first_start + first_length),
    )
    state = _episode(
        state, _start(0, second_start), _start(0, second_start + second_length)
    )

    assert not state.learned


@settings(max_examples=300, deadline=None)
@given(first=st.tuples(minutes, lengths), second=st.tuples(minutes, lengths))
def test_two_nights_that_share_less_than_30_minutes_learn_no_window(
    first: tuple[int, int], second: tuple[int, int]
) -> None:
    (first_start, first_length), (second_start, second_length) = first, second
    shared = _shared_minutes(first_start, first_length, second_start, second_length)

    state = _episode(
        NightSetbackState(),
        _start(0, first_start),
        _start(0, first_start + first_length),
    )
    state = _episode(
        state, _start(1, second_start), _start(1, second_start + second_length)
    )

    if shared < 30:
        assert not state.learned
    if state.learned:
        assert shared >= 30


def _minutes_of(start_minute: int, length: int) -> set[int]:
    return {(start_minute + minute) % MINUTES_PER_DAY for minute in range(length)}


def _window_minutes(state: NightSetbackState) -> set[int]:
    assert state.window is not None
    start = state.window.start.hour * 60 + state.window.start.minute
    return _minutes_of(start, int(_window_length(state) / timedelta(minutes=1)))


def _learned_two_to_six() -> NightSetbackState:
    state = _episode(NightSetbackState(), _start(0, 120), _start(0, 300))
    return _episode(state, _start(1, 180), _start(1, 360))


@settings(max_examples=300, deadline=None)
@given(day=st.integers(min_value=2, max_value=6), start=minutes, length=lengths)
def test_a_later_episode_that_overlaps_the_window_confirms_and_widens_it(
    day: int, start: int, length: int
) -> None:
    learned = _learned_two_to_six()
    before = _window_minutes(learned)
    episode = _minutes_of(start, length)

    state = _episode(learned, _start(day, start), _start(day, start + length))

    assert state.window is not None
    if not before & episode:
        assert state.window == learned.window
        return
    assert state.window.last_confirmed == _start(day, start + length)
    assert before <= _window_minutes(state)
    if len(before | episode) <= 12 * 60 and len(before | episode) < MINUTES_PER_DAY:
        assert _window_minutes(state) == before | episode


episodes = st.lists(
    st.tuples(st.integers(min_value=0, max_value=2), minutes, lengths),
    min_size=1,
    max_size=12,
)


@settings(max_examples=300, deadline=None)
@given(sequence=episodes)
def test_no_sequence_of_episodes_gives_a_window_longer_than_12_hours(
    sequence: list[tuple[int, int, int]],
) -> None:
    state = NightSetbackState()
    day = 0
    for day_step, start, length in sequence:
        day += day_step
        state = _episode(state, _start(day, start), _start(day, start + length))
        if state.learned:
            assert _window_length(state) <= TWELVE_HOURS
        day += (start + length) // MINUTES_PER_DAY


SEVEN_DAYS = timedelta(days=7)


@settings(max_examples=300, deadline=None)
@given(
    quiet=st.lists(
        st.integers(min_value=1, max_value=4 * 24 * 60), min_size=1, max_size=8
    )
)
def test_the_window_is_forgotten_seven_days_after_its_last_confirmation_and_never_earlier(
    quiet: list[int],
) -> None:
    state = _learned_two_to_six()
    assert state.window is not None
    confirmed = state.window.last_confirmed
    now = confirmed
    forgotten_at = None
    for minutes_later in quiet:
        now += timedelta(minutes=minutes_later)
        state = step(state, now=now, supply_missing=False)
        if now - confirmed < SEVEN_DAYS:
            assert state.learned
            assert state.change is None
        elif forgotten_at is None:
            forgotten_at = now
            assert not state.learned
            assert state.change is SetbackChange.FORGOTTEN
        else:
            assert not state.learned
            assert state.change is None


@settings(max_examples=200, deadline=None)
@given(sequence=episodes)
def test_the_region_keeps_the_episodes_of_the_last_two_local_days_only(
    sequence: list[tuple[int, int, int]],
) -> None:
    state = NightSetbackState()
    day = 0
    for day_step, start, length in sequence:
        day += day_step
        end = _start(day, start + length)
        state = _episode(state, _start(day, start), end)
        oldest_kept = end.date() - timedelta(days=2)
        assert all(episode.start.date() >= oldest_kept for episode in state.episodes)
        assert state.episodes[-1].end == end
        day += (start + length) // MINUTES_PER_DAY
