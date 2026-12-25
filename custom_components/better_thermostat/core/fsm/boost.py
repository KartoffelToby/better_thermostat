"""Boost region: no boost -> running -> no boost, ended by time or warmth.

A boost runs from the selection of the Boost preset until another preset
rules. It ends by itself once its duration has passed since it was
started, or once the room has reached the boost target, whichever comes
first. The region holds what that end needs: when the boost started, the
preset to return to and whether the room was below the target meanwhile.
The duration and the target are settings that can change while the boost
runs, so they come in with every question instead of being stored, and a
changed duration counts from the start.

A room counts as warm only after it was below the target during this
boost. Selected in a room at or above its target, a boost would otherwise
be over the moment it starts.

No boost is ``None``, so a running one cannot lack a start.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ..snapshot import Preset


@dataclass(frozen=True)
class RunningBoost:
    """A boost in progress.

    Attributes
    ----------
    started_at : datetime
        When Boost was selected last.
    preset_before : Preset
        The preset the boost replaced, ``Preset.NONE`` without one.
    was_below_target : bool
        Whether the room was colder than the boost target since the start.
    """

    started_at: datetime
    preset_before: Preset = Preset.NONE
    was_below_target: bool = False


def select_preset(
    boost: RunningBoost | None,
    *,
    before: Preset | None,
    after: Preset | None,
    now: datetime,
) -> RunningBoost | None:
    """Return the region after a preset was selected.

    Parameters
    ----------
    boost : RunningBoost | None
        The boost running before the selection.
    before, after : Preset | None
        The preset in force before the selection and the one selected.
    now : datetime
        The time of the selection.

    Returns
    -------
    RunningBoost | None
        A boost that starts now when Boost was selected, else ``None``.
        Selecting Boost during a boost keeps the preset the first
        selection replaced.
    """
    if after != Preset.BOOST:
        return None
    if before == Preset.BOOST:
        before = None if boost is None else boost.preset_before
    return RunningBoost(started_at=now, preset_before=before or Preset.NONE)


def follow_preset(
    boost: RunningBoost | None, preset: Preset | None
) -> RunningBoost | None:
    """Return the region under ``preset``: a boost ends with the Boost preset."""
    return boost if preset == Preset.BOOST else None


def cap_start(boost: RunningBoost, now: datetime) -> RunningBoost:
    """Return ``boost`` with a start no later than ``now``.

    A clock that is set back leaves the start in the future, and the end
    would move away by the same amount. Counted from ``now``, a boost ends at
    most one duration later.
    """
    return replace(boost, started_at=now) if boost.started_at > now else boost


def observe(
    boost: RunningBoost, room_temperature: float | None, target_temperature: float
) -> RunningBoost:
    """Return ``boost`` after one reading of the room, which may be missing."""
    if room_temperature is not None and room_temperature < target_temperature:
        return replace(boost, was_below_target=True)
    return boost


def ends_at(boost: RunningBoost, duration_minutes: float) -> datetime | None:
    """Return when the time of ``boost`` is up, ``None`` without a duration."""
    if duration_minutes <= 0:
        return None
    return boost.started_at + timedelta(minutes=duration_minutes)


def is_over(
    boost: RunningBoost,
    *,
    now: datetime,
    duration_minutes: float,
    room_temperature: float | None,
    target_temperature: float,
) -> bool:
    """Return whether ``boost`` ends by itself at ``now``.

    Parameters
    ----------
    boost : RunningBoost
        The running boost.
    now : datetime
        The time of the check.
    duration_minutes : float
        How long a boost lasts; 0 leaves its end to the user.
    room_temperature : float | None
        The room temperature, ``None`` for a sensor without a reading.
    target_temperature : float
        The heating target the boost heats the room to.

    Returns
    -------
    bool
        Whether the duration has passed since the boost started, or the
        room has warmed up to the target.
    """
    end = ends_at(boost, duration_minutes)
    if end is None:
        return False
    return now >= end or (
        boost.was_below_target
        and room_temperature is not None
        and room_temperature >= target_temperature
    )
