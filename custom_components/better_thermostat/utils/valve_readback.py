"""What a TRV's entities say about a valve opening that was written to it.

The control loop reads a write back to decide whether it goes out again, and
the write log to say when the TRV took it. Both ask here, so a position the
control loop counts as held is the one the log counts as confirmed.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import Enum
import math
from typing import TYPE_CHECKING, Final

from homeassistant.core import HomeAssistant, State

from custom_components.better_thermostat.adapters.valve_entity import (
    ValveEntityRange,
    valve_entity_range,
    valve_entity_value,
)
from custom_components.better_thermostat.model_fixes.types import ValveReading
from custom_components.better_thermostat.utils.helpers import (
    state_is_assumed,
    state_is_live,
)
from custom_components.better_thermostat.utils.stored_values import finite_or_none

if TYPE_CHECKING:
    from custom_components.better_thermostat.trv import Trv

# Valve deviations below this share of an entity's range, in percent, are
# the device's own business.
VALVE_MATCH_TOLERANCE_PERCENT: Final = 5.0


class ValveReadback(Enum):
    """What the device's entities say about a valve opening written to it."""

    HOLDS = "holds"
    """Every entity the write set reports the written value."""
    DIVERGED = "diverged"
    """An entity reports a value other than the one written."""
    UNCONFIRMED = "unconfirmed"
    """An entity shows only what was sent to it, not what the device holds."""
    UNREADABLE = "unreadable"
    """No entity reports a value the write could be checked against."""


def adopted_valve_readings(
    hass: HomeAssistant, trv: Trv, percent: int
) -> Sequence[ValveReading]:
    """Read the adopted valve entity against a write of ``percent``.

    Empty when the entity takes no writes: a read-only one reports the
    device's own position, not what was written. Empty as well while it
    reports nothing or publishes no usable range.
    """
    if not (trv.valve_position_entity and trv.valve_position_writable is True):
        return ()
    state = hass.states.get(trv.valve_position_entity)
    if not state_is_live(state):
        return ()
    valve_range = _usable_valve_range(state)
    if valve_range is None:
        return ()
    return (ValveReading(state, valve_entity_value(valve_range, percent)),)


def _usable_valve_range(state: State) -> ValveEntityRange | None:
    """Return the grid a valve entity publishes, or None when it is unusable.

    An entity that publishes no bounds or step has the 0-100 grid with step
    1 the write assumes for it. The range is unusable when a bound or the
    step is not a finite number, or the maximum does not lie above the
    minimum.
    """
    try:
        valve_range = valve_entity_range(state)
    except ValueError:
        return None
    if not all(math.isfinite(value) for value in valve_range):
        return None
    if valve_range.maximum <= valve_range.minimum:
        return None
    return valve_range


def _valve_band(state: State) -> tuple[float, float] | None:
    """How far below and above the value written a valve entity may report.

    ``VALVE_MATCH_TOLERANCE_PERCENT`` of the entity's range either way, and
    at least one step of its grid below: ZHA truncates a number onto its
    grid, so a write can land one step below the value sent. A write is
    always a point of the grid or its clamped maximum, so no device rounds
    it upwards. A step that spans the whole range gets no such allowance:
    one step below would take in every position the entity has. None when
    the entity publishes no usable range.
    """
    valve_range = _usable_valve_range(state)
    if valve_range is None:
        return None
    minimum, maximum, step = valve_range
    span = maximum - minimum
    above = span * VALVE_MATCH_TOLERANCE_PERCENT / 100.0
    if step >= span:
        return above, above
    return max(step, above), above


def compare_valve_readings(trv: Trv, readings: Iterable[ValveReading]) -> ValveReadback:
    """Compare what the valve entities report with what a write put there.

    A value outside the entity's band around what the write put there is a
    divergence. That holds for an assumed state too: it repeats the last
    command, so a different value means a later command replaced this one.
    An assumed state that matches only repeats the write and confirms
    nothing. An entity without a usable range is not read. The write is
    held only when every entity it set reports its value: one entity that
    cannot be read leaves a write the others match unreadable, since the
    device may never have taken that part of it.
    """
    if not trv.capabilities().supports_valve_write:
        return ValveReadback.UNREADABLE
    verdict = ValveReadback.UNREADABLE
    every_entity_read = True
    for reading in readings:
        state = reading.state
        if not state_is_live(state):
            every_entity_read = False
            continue
        reported = finite_or_none(state.state)
        band = _valve_band(state)
        if reported is None or band is None:
            every_entity_read = False
            continue
        below, above = band
        if not -below <= reported - reading.expected_value <= above:
            return ValveReadback.DIVERGED
        if state_is_assumed(state):
            verdict = ValveReadback.UNCONFIRMED
        elif verdict is ValveReadback.UNREADABLE:
            verdict = ValveReadback.HOLDS
    if verdict is ValveReadback.HOLDS and not every_entity_read:
        return ValveReadback.UNREADABLE
    return verdict
