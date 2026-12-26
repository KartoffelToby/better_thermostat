"""Pure tests for the boost region: when a boost ends by itself."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.better_thermostat.core.fsm.boost import (
    RunningBoost,
    ends_at,
    follow_preset,
    is_over as region_is_over,
    select_preset,
)
from custom_components.better_thermostat.core.snapshot import Preset

START = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)


def _after(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def is_over(boost: RunningBoost, *, now: datetime, duration_minutes: float) -> bool:
    """Ask the region about a room that stays below its target."""
    return region_is_over(
        boost,
        now=now,
        duration_minutes=duration_minutes,
        room_temperature=18.0,
        target_temperature=24.0,
    )


def test_selecting_boost_remembers_the_preset_before_it():
    """A boost knows when it started and which preset it replaced."""
    boost = select_preset(None, before=Preset.ECO, after=Preset.BOOST, now=START)

    assert boost == RunningBoost(started_at=START, preset_before=Preset.ECO)


def test_another_preset_is_no_boost():
    """Only Boost starts a boost, and any other preset ends the one running."""
    running = RunningBoost(started_at=START, preset_before=Preset.ECO)

    assert select_preset(None, before=Preset.NONE, after=Preset.ECO, now=START) is None
    assert (
        select_preset(running, before=Preset.BOOST, after=Preset.AWAY, now=START)
        is None
    )


def test_a_boost_is_over_once_its_duration_has_passed():
    """The duration counts from the start of the boost."""
    boost = RunningBoost(started_at=START)

    assert not is_over(boost, now=_after(59.9), duration_minutes=60)
    assert is_over(boost, now=_after(60), duration_minutes=60)
    assert is_over(boost, now=_after(600), duration_minutes=60)


def test_a_duration_of_zero_leaves_the_end_to_the_user():
    """Zero is no duration, so the boost has no end of its own."""
    boost = RunningBoost(started_at=START)

    assert not is_over(boost, now=_after(24 * 60), duration_minutes=0)
    assert ends_at(boost, duration_minutes=0) is None


def test_the_end_is_the_start_plus_the_duration():
    """The end a boost is shown with is the one it ends at."""
    boost = RunningBoost(started_at=START)

    assert ends_at(boost, duration_minutes=45) == _after(45)


def test_selecting_boost_again_starts_the_time_anew():
    """The second press extends the boost and keeps the preset to return to."""
    boost = select_preset(None, before=Preset.ECO, after=Preset.BOOST, now=START)
    boost = select_preset(
        boost, before=Preset.BOOST, after=Preset.BOOST, now=_after(50)
    )

    assert boost is not None
    assert boost.preset_before == Preset.ECO
    assert not is_over(boost, now=_after(60), duration_minutes=60)
    assert is_over(boost, now=_after(110), duration_minutes=60)


def test_a_changed_duration_counts_from_the_start_of_the_boost():
    """A longer duration extends the boost, a passed one ends it."""
    boost = RunningBoost(started_at=START)
    now = _after(45)

    assert not is_over(boost, now=now, duration_minutes=60)
    assert not is_over(boost, now=now, duration_minutes=120)
    assert is_over(boost, now=now, duration_minutes=30)


def test_a_boost_ends_with_the_preset_it_belongs_to():
    """A boost left by another way than a selection is no longer running."""
    boost = RunningBoost(started_at=START, preset_before=Preset.ECO)

    assert follow_preset(boost, Preset.BOOST) == boost
    assert follow_preset(boost, None) is None
    assert follow_preset(boost, Preset.ECO) is None
