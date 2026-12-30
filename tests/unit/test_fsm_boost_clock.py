"""A wall clock set back during a boost does not extend it by that amount."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.boost import (
    RunningBoost,
    cap_start,
    ends_at,
)
from custom_components.better_thermostat.core.snapshot import Preset

START = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)


def test_a_start_ahead_of_the_clock_becomes_the_present():
    """The rest of the boost is kept: only the start moves."""
    boost = RunningBoost(
        started_at=START, preset_before=Preset.ECO, was_below_target=True
    )

    capped = cap_start(boost, START - timedelta(days=30))

    assert capped == RunningBoost(
        started_at=START - timedelta(days=30),
        preset_before=Preset.ECO,
        was_below_target=True,
    )


def test_a_start_in_the_past_stays():
    """Time that passes the normal way does not move the start."""
    boost = RunningBoost(started_at=START)

    assert cap_start(boost, START) == boost
    assert cap_start(boost, START + timedelta(minutes=5)) == boost


@settings(max_examples=300, deadline=None)
@given(
    st.integers(min_value=5, max_value=1440),
    st.lists(st.integers(min_value=-100_000, max_value=600), max_size=30),
)
def test_a_boost_is_at_most_one_duration_from_its_end(duration_minutes, jumps):
    """However the clock moves, the end stays within one duration of it."""
    now = START
    boost = RunningBoost(started_at=START)
    for minutes in jumps:
        now += timedelta(minutes=minutes)
        boost = cap_start(boost, now)
        end = ends_at(boost, duration_minutes)
        assert end is not None
        assert end - now <= timedelta(minutes=duration_minutes)
