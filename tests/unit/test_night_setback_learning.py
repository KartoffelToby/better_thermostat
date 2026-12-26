"""Examples at the night setback region: what two nights teach it.

The region reads one bit per step, whether the room-level no-heat anomaly
is active, together with the local wall clock. Each stretch of active steps
is a supply episode. The fixtures follow the nights measured in a live home
(``evidence.md``, "No heat delivery"), with synthetic dates.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackChange,
    step,
)

BERLIN = ZoneInfo("Europe/Berlin")


def _at(day: int, hour: int, minute: int) -> datetime:
    """Return a local wall-clock time in December 2026."""
    return datetime(2026, 12, 1, tzinfo=BERLIN) + timedelta(
        days=day - 1, hours=hour, minutes=minute
    )


def _episode(
    state: NightSetbackState, start: datetime, end: datetime
) -> NightSetbackState:
    """Feed one supply episode: the anomaly turns active at start, clears at end."""
    state = step(state, now=start - timedelta(minutes=1), supply_missing=False)
    state = step(state, now=start, supply_missing=True)
    state = step(state, now=start + (end - start) / 2, supply_missing=True)
    return step(state, now=end, supply_missing=False)


def test_two_nights_in_a_row_learn_the_window_from_the_earlier_start_to_the_later_end():
    state = _episode(NightSetbackState(), _at(1, 4, 2), _at(1, 6, 32))
    assert not state.learned

    state = _episode(state, _at(2, 2, 55), _at(2, 6, 10))

    assert state.learned
    assert state.change is SetbackChange.LEARNED
    assert state.window is not None
    assert (state.window.start, state.window.end) == (time(2, 55), time(6, 32))


def test_episodes_that_cross_midnight_are_compared_by_time_of_day():
    state = _episode(NightSetbackState(), _at(1, 23, 0), _at(2, 1, 30))
    state = _episode(state, _at(2, 22, 40), _at(3, 0, 50))

    assert state.window is not None
    assert (state.window.start, state.window.end) == (time(22, 40), time(1, 30))


def _learned_two_to_six() -> NightSetbackState:
    """Return a region that learned the window 02:00 to 06:00 on 2 December."""
    state = _episode(NightSetbackState(), _at(1, 2, 0), _at(1, 5, 0))
    state = _episode(state, _at(2, 3, 0), _at(2, 6, 0))
    assert state.window is not None
    assert (state.window.start, state.window.end) == (time(2, 0), time(6, 0))
    return state


def test_an_active_episode_is_explained_from_one_hour_before_the_window_to_one_after():
    state = _learned_two_to_six()
    state = step(state, now=_at(3, 1, 30), supply_missing=True)
    assert state.explained

    explained = [
        step(state, now=_at(3, hour, minute), supply_missing=True).explained
        for hour, minute in ((2, 0), (4, 0), (6, 0), (6, 59))
    ]
    late = step(state, now=_at(3, 7, 0), supply_missing=True)

    assert explained == [True, True, True, True]
    assert not late.explained
    assert not step(late, now=_at(4, 3, 0), supply_missing=True).explained


def test_no_episode_is_explained_without_an_active_one_or_without_a_window():
    state = _learned_two_to_six()

    assert not step(state, now=_at(3, 3, 0), supply_missing=False).explained
    assert not step(
        NightSetbackState(), now=_at(3, 3, 0), supply_missing=True
    ).explained


ROOM_A_NIGHTS = (
    ((4, 2), (6, 32)),
    ((2, 55), (6, 10)),
    ((2, 17), (6, 10)),
    ((2, 35), (6, 10)),
    ((3, 24), (5, 55)),
)

ROOM_C_NIGHTS = (
    (((5, 36), (6, 41)),),
    (((4, 25), (5, 39)),),
    (((0, 20), (1, 15)), ((3, 20), (6, 10))),
    (((1, 42), (3, 31)),),
)


def test_the_nights_of_room_a_learn_a_window_on_night_two_that_ends_at_06_32():
    state = NightSetbackState()
    learned_on = []
    for night, ((start_hour, start_minute), (end_hour, end_minute)) in enumerate(
        ROOM_A_NIGHTS, start=1
    ):
        state = _episode(
            state,
            _at(night, start_hour, start_minute),
            _at(night, end_hour, end_minute),
        )
        if state.change is SetbackChange.LEARNED:
            learned_on.append(night)
            assert state.window is not None
            assert state.window.end == time(6, 32)

    assert learned_on == [2]
    assert state.learned


def test_the_nights_of_room_c_learn_a_window_on_the_third_night():
    state = NightSetbackState()
    learned_on = []
    for night, episodes in enumerate(ROOM_C_NIGHTS, start=1):
        for (start_hour, start_minute), (end_hour, end_minute) in episodes:
            state = _episode(
                state,
                _at(night, start_hour, start_minute),
                _at(night, end_hour, end_minute),
            )
            if state.change is SetbackChange.LEARNED:
                learned_on.append(night)

    assert learned_on == [3]
    assert state.learned
