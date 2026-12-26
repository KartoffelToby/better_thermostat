"""Night setback region: the hours in which the heat supply is missing each day.

A boiler with a night setback delivers no heat in the same hours every
night, and the room-level ``no_heat_delivery`` anomaly reports each of those
nights. The region records every stretch of that anomaly as a supply
episode, with its local start and end. Two episodes whose starts lie 12 to
36 hours apart and that share at least 30 minutes of the day teach it a
setback window:
the span of the day from the earlier start to the later end. A later
episode that overlaps the window confirms it and can widen it, never past
12 hours. Seven days without a confirmation forget it.

An active episode is explained while the local time stands between 60
minutes before the window's start and 60 minutes after its end, if it began
in that span. So an outage that begins just before the window is explained
from its first moment. The region only learns and
explains; what the shell shows or withdraws for it is the shell's concern.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum

_MICROSECONDS_PER_DAY = 86_400_000_000


@dataclass(frozen=True)
class NightSetbackParams:
    """Limits of the night setback region."""

    min_shared_minutes: float = 30.0
    min_pair_distance_hours: float = 12.0
    max_pair_distance_hours: float = 36.0
    max_window_minutes: float = 720.0
    explained_after_end_minutes: float = 60.0
    explained_before_start_minutes: float = 60.0
    forget_after_days: float = 7.0
    episode_memory_days: int = 2


DEFAULT_NIGHT_SETBACK_PARAMS = NightSetbackParams()


class SetbackChange(StrEnum):
    """What one step did to the setback window."""

    LEARNED = "learned"
    FORGOTTEN = "forgotten"


class HeatSupply(StrEnum):
    """Whether the radiators get heat, as the room's user is shown it."""

    NORMAL = "normal"
    NIGHT_SETBACK = "night_setback"
    FAILURE = "failure"


@dataclass(frozen=True)
class SupplyEpisode:
    """One stretch of an active room-level no-heat anomaly, in local time."""

    start: datetime
    end: datetime


@dataclass(frozen=True)
class SetbackWindow:
    """The learned span of the day in which the heat supply is missing.

    ``start`` and ``end`` are local times of day; a window that crosses
    midnight has an ``end`` before its ``start``.
    """

    start: time
    end: time
    last_confirmed: datetime

    @property
    def length(self) -> timedelta:
        """Return the span of the day the window covers; 0 when start equals end."""
        return timedelta(microseconds=_window_arc(self).length)


@dataclass(frozen=True)
class NightSetbackState:
    """State of the night setback region.

    ``episodes`` holds the closed supply episodes of the last two local
    days, ``active_episode_start`` the start of the episode in progress.
    ``explained`` and ``change`` describe the last step only.
    """

    window: SetbackWindow | None = None
    episodes: tuple[SupplyEpisode, ...] = ()
    active_episode_start: datetime | None = None
    explained: bool = False
    change: SetbackChange | None = None

    @property
    def learned(self) -> bool:
        """Whether a setback window is learned."""
        return self.window is not None


@dataclass(frozen=True)
class _Arc:
    """A span of the day: a start and a length, in microseconds."""

    start: int
    length: int


def _microseconds(duration: timedelta) -> int:
    return duration // timedelta(microseconds=1)


def _microseconds_of_day(moment: time) -> int:
    return (
        (moment.hour * 60 + moment.minute) * 60 + moment.second
    ) * 1_000_000 + moment.microsecond


def _time_of_day(microseconds: int) -> time:
    return (
        datetime.min + timedelta(microseconds=microseconds % _MICROSECONDS_PER_DAY)
    ).time()


def _episode_arc(episode: SupplyEpisode) -> _Arc:
    return _Arc(
        start=_microseconds_of_day(episode.start.time()),
        length=max(
            0, min(_microseconds(episode.end - episode.start), _MICROSECONDS_PER_DAY)
        ),
    )


def _window_arc(window: SetbackWindow) -> _Arc:
    start = _microseconds_of_day(window.start)
    return _Arc(
        start=start,
        length=(_microseconds_of_day(window.end) - start) % _MICROSECONDS_PER_DAY,
    )


def _shared(first: _Arc, second: _Arc) -> int:
    """Return how much of the day two arcs share, in microseconds."""
    displacement = (second.start - first.start) % _MICROSECONDS_PER_DAY
    return sum(
        max(0, min(first.length, shift + second.length) - max(0, shift))
        for shift in (displacement, displacement - _MICROSECONDS_PER_DAY)
    )


def _union(first: _Arc, second: _Arc) -> _Arc | None:
    """Return the span of the day two overlapping arcs cover together.

    ``None`` when they do not overlap, or when they overlap at both ends
    and so cover the whole day between them.
    """
    displacement = (second.start - first.start) % _MICROSECONDS_PER_DAY
    spans = [
        (shift, shift + second.length)
        for shift in (displacement, displacement - _MICROSECONDS_PER_DAY)
        if min(first.length, shift + second.length) > max(0, shift)
    ]
    if len(spans) != 1:
        return None
    begin, finish = spans[0]
    low = min(0, begin)
    return _Arc(start=first.start + low, length=max(first.length, finish) - low)


def _window_of(arc: _Arc, confirmed: datetime) -> SetbackWindow:
    return SetbackWindow(
        start=_time_of_day(arc.start),
        end=_time_of_day(arc.start + arc.length),
        last_confirmed=confirmed,
    )


def _elapsed(earlier: datetime, later: datetime) -> timedelta:
    """Return the time that passed between two zoned moments."""
    return later.astimezone(UTC) - earlier.astimezone(UTC)


def _learned_window(
    episode: SupplyEpisode,
    earlier: tuple[SupplyEpisode, ...],
    params: NightSetbackParams,
) -> SetbackWindow | None:
    """Return the window ``episode`` learns with an episode of the night before.

    Two episodes pair when their starts lie 12 to 36 hours apart, so a
    night setback that starts near midnight pairs on either side of it.
    """
    arc = _episode_arc(episode)
    min_shared = _microseconds(timedelta(minutes=params.min_shared_minutes))
    max_length = _microseconds(timedelta(minutes=params.max_window_minutes))
    nearest = timedelta(hours=params.min_pair_distance_hours)
    farthest = timedelta(hours=params.max_pair_distance_hours)
    for candidate in earlier:
        if not nearest <= _elapsed(candidate.start, episode.start) <= farthest:
            continue
        other = _episode_arc(candidate)
        if _shared(other, arc) < min_shared:
            continue
        union = _union(other, arc)
        if union is not None and union.length <= max_length:
            return _window_of(union, episode.end)
    return None


def _confirmed_window(
    window: SetbackWindow, episode: SupplyEpisode, params: NightSetbackParams
) -> SetbackWindow:
    """Return the window after a later episode, which confirms it if it overlaps.

    The confirmation widens the window to cover the episode as well, unless
    the widened window would be longer than the limit.
    """
    current = _window_arc(window)
    arc = _episode_arc(episode)
    if _shared(current, arc) == 0:
        return window
    union = _union(current, arc)
    max_length = _microseconds(timedelta(minutes=params.max_window_minutes))
    if union is None or union.length > max_length:
        return replace(window, last_confirmed=episode.end)
    return _window_of(union, episode.end)


def _closed(
    state: NightSetbackState, episode: SupplyEpisode, params: NightSetbackParams
) -> NightSetbackState:
    """Record a closed episode and learn from it."""
    window = state.window
    change = state.change
    if window is None:
        window = _learned_window(episode, state.episodes, params)
        if window is not None:
            change = SetbackChange.LEARNED
    else:
        window = _confirmed_window(window, episode, params)
    return replace(
        state,
        window=window,
        episodes=(*state.episodes, episode),
        active_episode_start=None,
        change=change,
    )


def _explained(
    window: SetbackWindow,
    episode_start: datetime,
    now: datetime,
    params: NightSetbackParams,
) -> bool:
    """Return whether an episode active at ``now`` is explained by the window.

    The window explains the time of day from 60 minutes before its start to
    60 minutes past its end, and only an episode that began in that span: an
    outage from the evening stays a failure through the night.
    """
    arc = _window_arc(window)
    before = _microseconds(timedelta(minutes=params.explained_before_start_minutes))
    after = _microseconds(timedelta(minutes=params.explained_after_end_minutes))
    into_span = (
        _microseconds_of_day(now.time()) - (arc.start - before)
    ) % _MICROSECONDS_PER_DAY
    return into_span < before + arc.length + after and episode_start >= now - timedelta(
        microseconds=into_span
    )


def step(
    state: NightSetbackState,
    *,
    now: datetime,
    supply_missing: bool,
    params: NightSetbackParams = DEFAULT_NIGHT_SETBACK_PARAMS,
) -> NightSetbackState:
    """Advance the region by one observation.

    Parameters
    ----------
    state : NightSetbackState
        The region before this step.
    now : datetime
        The local wall clock of the observation.
    supply_missing : bool
        Whether the room-level no-heat anomaly is active.
    params : NightSetbackParams, optional
        Limits of the region.

    Returns
    -------
    NightSetbackState
        The region after this step.
    """
    oldest_kept = now.date() - timedelta(days=params.episode_memory_days)
    state = replace(
        state,
        episodes=tuple(
            episode for episode in state.episodes if episode.start.date() >= oldest_kept
        ),
        change=None,
        explained=False,
    )
    if state.window is not None and now - state.window.last_confirmed >= timedelta(
        days=params.forget_after_days
    ):
        state = replace(state, window=None, change=SetbackChange.FORGOTTEN)
    if supply_missing:
        episode_start = state.active_episode_start or now
        return replace(
            state,
            active_episode_start=episode_start,
            explained=state.window is not None
            and _explained(state.window, episode_start, now, params),
        )
    if state.active_episode_start is not None:
        state = _closed(
            state, SupplyEpisode(start=state.active_episode_start, end=now), params
        )
    return state


def heat_supply(state: NightSetbackState, *, supply_missing: bool) -> HeatSupply:
    """Return whether the radiators get heat, and why not if they do not.

    Parameters
    ----------
    state : NightSetbackState
        The region after the step that read ``supply_missing``.
    supply_missing : bool
        Whether the room-level no-heat anomaly is active.

    Returns
    -------
    HeatSupply
        ``NORMAL`` without a supply episode, ``NIGHT_SETBACK`` in one the
        window explains, ``FAILURE`` in one it does not.
    """
    if not supply_missing:
        return HeatSupply.NORMAL
    return HeatSupply.NIGHT_SETBACK if state.explained else HeatSupply.FAILURE
