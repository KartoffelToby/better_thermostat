"""Properties of the boost region over sequences of events.

The region is driven the way the thermostat drives it: presets are selected
and the duration changes at any moment, and every tick asks whether the boost
is over and returns to the preset before it when it is. A model kept next to
the region remembers when Boost was selected last.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.boost import (
    RunningBoost,
    is_over,
    select_preset,
)
from custom_components.better_thermostat.core.snapshot import Preset

START = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)
TICK = timedelta(seconds=60)


@dataclass(frozen=True)
class Select:
    """The user or a schedule selects a preset."""

    preset: Preset


@dataclass(frozen=True)
class SetDuration:
    """The user changes the boost duration."""

    minutes: int


@dataclass(frozen=True)
class Wait:
    """Time passes, with a tick every minute."""

    ticks: int


@dataclass
class Room:
    """A room whose preset only the events and the end of a boost change."""

    now: datetime = START
    preset: Preset = Preset.NONE
    duration_minutes: int = 0
    boost: RunningBoost | None = None
    boost_selected_at: datetime = START
    presets_before_boost: list[Preset] = field(default_factory=list)

    def select(self, preset: Preset) -> None:
        """Select ``preset`` as a user does."""
        if preset == Preset.BOOST:
            self.boost_selected_at = self.now
            if self.preset != Preset.BOOST:
                self.presets_before_boost.append(self.preset)
        self.boost = select_preset(
            self.boost, before=self.preset, after=preset, now=self.now
        )
        self.preset = preset

    def tick(self) -> bool:
        """Let one minute pass and run the check; return whether the boost ended."""
        self.now += TICK
        if self.boost is None or not is_over(
            self.boost,
            now=self.now,
            duration_minutes=self.duration_minutes,
            room_temperature=18.0,
            target_temperature=24.0,
        ):
            return False
        self.select(self.boost.preset_before)
        return True


events = st.lists(
    st.one_of(
        st.builds(Select, st.sampled_from([*Preset, Preset.BOOST, Preset.BOOST])),
        st.builds(SetDuration, st.sampled_from([0, 5, 30, 60, 120, 1440])),
        st.builds(Wait, st.integers(min_value=1, max_value=90)),
    ),
    max_size=30,
)


@settings(max_examples=300, deadline=None)
@given(events)
def test_a_boost_with_a_duration_is_over_by_the_next_tick(sequence):
    """After a tick no boost runs on that was selected a duration ago.

    Its end returns to the preset that was in force before the first
    selection, and a boost without a duration ends by no tick.
    """
    room = Room()
    for event in sequence:
        match event:
            case Select(preset):
                room.select(preset)
            case SetDuration(minutes):
                room.duration_minutes = minutes
            case Wait(ticks):
                for _ in range(ticks):
                    ended = room.tick()
                    if ended:
                        assert room.duration_minutes > 0
                        assert room.preset == room.presets_before_boost[-1]
                    if room.preset == Preset.BOOST and room.duration_minutes > 0:
                        assert room.now - room.boost_selected_at < timedelta(
                            minutes=room.duration_minutes
                        )
        assert (room.boost is not None) == (room.preset == Preset.BOOST)
