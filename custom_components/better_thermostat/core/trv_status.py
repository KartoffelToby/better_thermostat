"""Whether each TRV takes what Better Thermostat writes, and if not, why.

A TRV can sit where Better Thermostat does not reach it: released to the
user, unavailable, failing every write, or refusing a setpoint or a valve
position. The thermostat names that state for each of its
TRVs, and the most severe one for the room, so a room that does not follow
its target says where the chain breaks.

The values are a public contract: the diagnostic sensor publishes them, and
automations compare against them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class TrvStatus(StrEnum):
    """The state of one TRV, from the most severe to none at all.

    The order of the members is their severity: the room shows the first
    one any of its TRVs is in.
    """

    # Home Assistant reports the TRV unavailable or unknown. The value is not
    # ``unavailable``, which Home Assistant reserves for an entity without a
    # state.
    OFFLINE = "offline"
    # Writes to the TRV raise errors on every attempt.
    WRITE_FAILING = "write_failing"
    # The TRV does not take the setpoint Better Thermostat keeps writing.
    SETPOINT_NOT_APPLIED = "setpoint_not_applied"
    # The TRV refused the last valve position written to it.
    VALVE_REFUSED = "valve_refused"
    # The calibration offset sits at the TRV's limit and cannot go further.
    OFFSET_AT_LIMIT = "offset_at_limit"
    # The TRV joined after startup and is being set up.
    INITIALIZING = "initializing"
    # The TRV is released to the user; Better Thermostat writes nothing.
    RELEASED = "released"
    # Better Thermostat controls the TRV and the TRV takes what it is sent.
    OK = "ok"


@dataclass(frozen=True, slots=True)
class TrvConditions:
    """What the thermostat knows about one TRV's writes.

    Attributes
    ----------
    released : bool
        The TRV, or the whole room, is released to the user.
    unavailable : bool
        Home Assistant reports the TRV unavailable or unknown.
    initializing : bool
        The TRV is being set up after it joined late.
    failing_writes : tuple[str, ...]
        The write channels whose last write spent every attempt.
    setpoint_not_applied : bool
        The TRV was reported for not taking its setpoint.
    refused_valve_writes : int
        Valve writes the TRV refused in a row.
    offset_at_limit : bool
        The TRV was reported for an offset stuck at its limit.
    """

    released: bool = False
    unavailable: bool = False
    initializing: bool = False
    failing_writes: tuple[str, ...] = ()
    setpoint_not_applied: bool = False
    refused_valve_writes: int = 0
    offset_at_limit: bool = False


def trv_status(conditions: TrvConditions) -> TrvStatus:
    """Return the state of one TRV.

    A released TRV is the user's whatever else holds, so it is released;
    otherwise the most severe condition names the state.
    """
    if conditions.released:
        return TrvStatus.RELEASED
    held = (
        (conditions.unavailable, TrvStatus.OFFLINE),
        (bool(conditions.failing_writes), TrvStatus.WRITE_FAILING),
        (conditions.setpoint_not_applied, TrvStatus.SETPOINT_NOT_APPLIED),
        (conditions.refused_valve_writes > 0, TrvStatus.VALVE_REFUSED),
        (conditions.offset_at_limit, TrvStatus.OFFSET_AT_LIMIT),
        (conditions.initializing, TrvStatus.INITIALIZING),
    )
    return next((status for holds, status in held if holds), TrvStatus.OK)


def room_trv_status(statuses: Iterable[TrvStatus]) -> TrvStatus:
    """Return the most severe state of a room's TRVs; ``OK`` without any."""
    order = list(TrvStatus)
    return min(statuses, key=order.index, default=TrvStatus.OK)
