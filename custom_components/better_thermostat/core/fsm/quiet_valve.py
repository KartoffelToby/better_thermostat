"""Quiet valve region: the valve is set once while Sleep heats, then rests.

A radiator thermostat makes noise when its motor turns. While the Sleep
preset heats the room, the valve therefore takes one answer of the
calibration, a *setting*, and keeps it. A new setting is made only when

* the target changed, which is the user's word and waits for nothing, or
* the room is further from its target than the tolerance and the last
  setting is at least ``SETTING_INTERVAL_SECONDS`` old.

The region decides when a setting is made and which way it may move the
valve. What the valve is set to is the calibration's answer, which the shell
keeps per TRV for as long as the setting stands.

No quiet is ``None``, so a running one cannot lack a setting.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

# A radiator needs the better part of an hour to show in the room what a new
# opening does; a setting before that would answer the previous one.
SETTING_INTERVAL_SECONDS: Final = 3600.0

# How far the room may drift from its target while the valve rests, unless the
# user says otherwise.
DEFAULT_TOLERANCE_KELVIN: Final = 1.0

# The grid the room temperature, the target and the tolerance are compared on.
_GRID_DECIMALS: Final = 2


class ValveCorrection(StrEnum):
    """What a setting is to do about a room outside the tolerance.

    ``OPEN`` and ``CLOSE`` name the way an hourly setting may move the valve.
    ``SHUT`` closes it entirely: a night that starts in a room too warm for it
    needs no heat until the room is too cold, whatever opening the calibration
    has in mind for the hours after that.
    """

    OPEN = "open"
    CLOSE = "close"
    SHUT = "shut"


@dataclass(frozen=True)
class QuietValve:
    """The setting the valve rests on.

    Attributes
    ----------
    target_temperature : float
        The heating target the setting was made for.
    set_at : datetime
        When the setting was made, for the user to read.
    set_at_monotonic : float
        The same moment on the monotonic clock the interval counts on, which
        a clock change in the night does not move.
    correction : ValveCorrection | None
        What the setting does about a room outside the tolerance, ``None`` for
        one that takes the calibration's answer whichever way it moves the
        valve.
    """

    target_temperature: float
    set_at: datetime
    set_at_monotonic: float
    correction: ValveCorrection | None = None


def step(
    state: QuietValve | None,
    *,
    sleep_heats: bool,
    tolerance_kelvin: float,
    room_temperature: float | None,
    target_temperature: float,
    now: datetime,
    now_monotonic: float,
) -> QuietValve | None:
    """Return the region after one control cycle.

    Parameters
    ----------
    state : QuietValve | None
        The setting the valve rests on, ``None`` while there is none.
    sleep_heats : bool
        Whether the Sleep preset is active and the room is being heated.
    tolerance_kelvin : float
        How far the room may be from its target; 0 switches the quiet off.
    room_temperature : float | None
        The room temperature, ``None`` for a sensor without a reading.
    target_temperature : float
        The heating target of the room.
    now : datetime
        The time of the cycle.
    now_monotonic : float
        The monotonic time of the cycle.

    Returns
    -------
    QuietValve | None
        ``state`` itself while the valve rests, a new setting when it is to
        be set, ``None`` when there is no quiet.
    """
    if not sleep_heats or tolerance_kelvin <= 0:
        return None
    excess = (
        0.0
        if room_temperature is None
        else round(room_temperature - target_temperature, _GRID_DECIMALS)
    )
    outside = abs(excess) > round(tolerance_kelvin, _GRID_DECIMALS)
    if state is None or state.target_temperature != target_temperature:
        return QuietValve(
            target_temperature,
            now,
            now_monotonic,
            ValveCorrection.SHUT if outside and excess > 0 else None,
        )
    if not outside or now_monotonic - state.set_at_monotonic < SETTING_INTERVAL_SECONDS:
        return state
    return QuietValve(
        target_temperature,
        now,
        now_monotonic,
        ValveCorrection.CLOSE if excess > 0 else ValveCorrection.OPEN,
    )
