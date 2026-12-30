"""Keep the control thermostat and the room's heating target in step.

The control thermostat is a climate entity the user turns but that heats
nothing itself, typically a wall thermostat. Its setpoint mirrors the room's
heating target in both directions: a turn at it becomes the room's target, and
a target that moves by any other path is written to it. It is never
calibrated and its mode is never written. While it is off, its setpoint is a
placeholder of its integration: it is neither read nor written.

It is no part of the control cycle. One write follows each move of the target
and none goes out while the device already shows it, so the write budget of
the TRVs does not apply; the call is bounded like every other device call.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import logging
from typing import TYPE_CHECKING

from homeassistant.components.climate.const import (
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

from custom_components.better_thermostat.core.target_change import ChangeCause
from custom_components.better_thermostat.utils.absence import (
    actor_behind,
    keep_targets_for_return,
)
from custom_components.better_thermostat.utils.helpers import (
    celsius_to_system_temperature,
    device_setpoint_step,
    on_cooler_grid,
    read_bound_celsius,
    read_setpoint_celsius,
    setpoint_echo_window,
    state_says_nothing,
)
from custom_components.better_thermostat.utils.retry import (
    command_cancellation_as_disconnect,
    device_call_deadline,
)
from custom_components.better_thermostat.utils.scheduler import request_control_cycle
from custom_components.better_thermostat.utils.target_changes import change_cause

if TYPE_CHECKING:
    from homeassistant.core import Event, EventStateChangedData, State

    from custom_components.better_thermostat.climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# A control thermostat has one setpoint.
SETPOINT_KEYS = (ATTR_TEMPERATURE,)

# How long a written value is recognised when the device reports it late. Two
# writes in quick succession can answer in order, and the answer to the first
# one is not a turn at the device.
ECHO_MEMORY_SECONDS = 30.0

# How often one value is written to a device that keeps showing another. A
# device that takes the call and does not follow it, such as a locked one,
# would otherwise be written again on every reconciliation tick.
MAX_UNANSWERED_WRITES = 3

# Two setpoints in °C closer than this are the same grid point. A step such as
# a tenth of a degree is no exact binary number, so a value rounded onto the
# grid can differ from the bound it equals.
GRID_NOISE = 1e-6


@dataclass(slots=True)
class ControlThermostatWrites:
    """The setpoints written to the control thermostat it may still report.

    Attributes
    ----------
    sent : deque[tuple[float, float]]
        Each written setpoint the device has not answered, in °C, with the
        monotonic time it went out, oldest first.
    contexts : dict[str, float]
        The id of each context a write went out under, answered or not, with
        the monotonic time of the write.
    lock : asyncio.Lock
        Held around a write, so two moves of the target reach the device in
        their order and the later one decides what it shows.
    unanswered_value : float | None
        The value last written that the device has not shown since, in °C.
    unanswered_count : int
        How many times in a row ``unanswered_value`` was written.
    """

    sent: deque[tuple[float, float]] = field(default_factory=deque)
    contexts: dict[str, float] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    unanswered_value: float | None = None
    unanswered_count: int = 0

    def shown(self) -> None:
        """Record that the device shows the room's target."""
        self.unanswered_value = None
        self.unanswered_count = 0

    def may_write(self, setpoint: float) -> bool:
        """Count a write of ``setpoint`` and return whether it may go out.

        Returns
        -------
        bool
            False once the same value went out ``MAX_UNANSWERED_WRITES``
            times and the device has not shown it.
        """
        if self.unanswered_value != setpoint:
            self.unanswered_value = setpoint
            self.unanswered_count = 0
        if self.unanswered_count >= MAX_UNANSWERED_WRITES:
            return False
        self.unanswered_count += 1
        return True

    def _forget(self, now: float) -> None:
        """Drop the writes older than ``ECHO_MEMORY_SECONDS``."""
        while self.sent and now - self.sent[0][1] > ECHO_MEMORY_SECONDS:
            self.sent.popleft()
        for context_id in [
            context_id
            for context_id, sent_at in self.contexts.items()
            if now - sent_at > ECHO_MEMORY_SECONDS
        ]:
            del self.contexts[context_id]

    def remember(self, setpoint: float, now: float) -> Context:
        """Keep a written setpoint and return the context it goes out under.

        The context is one of this write alone. A context of the control
        cycle would tie the write to a cycle it does not belong to.
        """
        self._forget(now)
        context = Context()
        self.sent.append((setpoint, now))
        self.contexts[context.id] = now
        return context

    def wrote_under(self, context: Context, now: float) -> bool:
        """Return whether ``context`` is one a remembered write went out under."""
        self._forget(now)
        return context.id in self.contexts

    def settle(self, setpoint: float, window: float, now: float) -> bool:
        """Return whether ``setpoint`` answers a write, and retire that write.

        The device answers its writes in order, so the oldest write the report
        matches is the one it answers, and the writes before that one are
        retired with it. A write older than ``ECHO_MEMORY_SECONDS`` is
        answered by nothing any more.

        Parameters
        ----------
        setpoint : float
            The setpoint the device reports, in °C.
        window : float
            The largest difference that still counts as the same setpoint.
        now : float
            The current monotonic time.

        Returns
        -------
        bool
            True when the report answers a write that was still remembered.
        """
        self._forget(now)
        for index, (sent, _) in enumerate(self.sent):
            if abs(setpoint - sent) < window:
                for _ in range(index + 1):
                    self.sent.popleft()
                return True
        return False


def _bound_on_grid(
    self: BetterThermostat, state: State, bound: float, *, lower: bool
) -> float:
    """Return the device's grid point at ``bound``, or the next one inside it.

    A bound is read inward of what the device publishes, which can put it
    between two grid points. The device's grid can be coarser than the step
    it publishes, so the search moves inward until the grid point follows.
    """
    value = on_cooler_grid(self, state, bound)
    if abs(value - bound) < GRID_NOISE:
        return bound
    step = device_setpoint_step(self, state, "sync_control_thermostat()")
    inward = step if lower else -step
    moved = bound
    while (value < bound) if lower else (bound < value):
        moved += inward
        value = on_cooler_grid(self, state, moved)
    return value


def _on_device_grid(self: BetterThermostat, state: State, target: float) -> float:
    """Return ``target`` in °C as the control thermostat can hold it.

    The value lies on the device's own grid and inside its own range, which
    can be narrower than the room's: Home Assistant refuses a setpoint outside
    it.
    """
    value = on_cooler_grid(self, state, target)
    lowest = read_bound_celsius(
        self, state, ATTR_MIN_TEMP, lower=True, context="sync_control_thermostat()"
    )
    highest = read_bound_celsius(
        self, state, ATTR_MAX_TEMP, lower=False, context="sync_control_thermostat()"
    )
    if lowest is not None and value < lowest:
        value = _bound_on_grid(self, state, lowest, lower=True)
    if highest is not None and highest < value:
        value = _bound_on_grid(self, state, highest, lower=False)
    return value


async def sync_control_thermostat(self: BetterThermostat) -> None:
    """Write the room's heating target to the control thermostat if it differs.

    The state and the target are read under the lock, so a call that waited
    for an earlier write sends the target in force by then.
    """
    entity_id = self.control_thermostat_entity_id
    if entity_id is None:
        return
    async with self.control_thermostat_writes.lock:
        if self.startup_running or self.devices_released:
            return
        state = self.hass.states.get(entity_id)
        target = self.heat_target_temperature
        if (
            state is None
            or state_says_nothing(state)
            or state.state == HVACMode.OFF
            or target is None
        ):
            return
        value = _on_device_grid(self, state, target)
        current = read_setpoint_celsius(
            self, state, SETPOINT_KEYS, "sync_control_thermostat()"
        )
        step = device_setpoint_step(self, state, "sync_control_thermostat()")
        writes = self.control_thermostat_writes
        if current is not None and abs(current - value) < setpoint_echo_window(step):
            writes.shown()
            return
        if not writes.may_write(value):
            return
        if writes.unanswered_count == MAX_UNANSWERED_WRITES:
            _LOGGER.warning(
                "better_thermostat %s: control thermostat %s still shows %s after "
                "%s writes of %s; this is the last one until the target moves "
                "or the device returns",
                self.device_name,
                entity_id,
                current,
                MAX_UNANSWERED_WRITES - 1,
                value,
            )
        # The device can report the write back while the call is in flight.
        context = writes.remember(value, self.clock.monotonic())
        _LOGGER.debug(
            "better_thermostat %s: TO CONTROL THERMOSTAT set_temperature: %s "
            "from: %s to: %s",
            self.device_name,
            entity_id,
            current,
            value,
        )
        try:
            async with device_call_deadline():
                with command_cancellation_as_disconnect():
                    await self.hass.services.async_call(
                        CLIMATE_DOMAIN,
                        SERVICE_SET_TEMPERATURE,
                        {
                            ATTR_ENTITY_ID: entity_id,
                            ATTR_TEMPERATURE: celsius_to_system_temperature(
                                self.hass, value
                            ),
                        },
                        blocking=True,
                        context=context,
                    )
        except (HomeAssistantError, TimeoutError, ConnectionError) as err:
            # The room's heating does not depend on the control thermostat.
            # The next move of the target, the device's return or the
            # reconciliation tick writes again.
            _LOGGER.warning(
                "better_thermostat %s: set_temperature for control thermostat %s "
                "failed (%s); will retry on a later reconciliation",
                self.device_name,
                entity_id,
                err,
            )


async def trigger_control_thermostat_change(
    self: BetterThermostat, event: Event[EventStateChangedData]
) -> None:
    """Take a turn at the control thermostat as the room's heating target.

    A report is a turn unless it leaves the setpoint where it was, shows the
    target in force, answers a write, or comes under the context of a write.
    A device that is off, or switches its mode in the same report, names no
    target.
    """
    if self.startup_running or self.devices_released:
        return
    new_state = event.data.get("new_state")
    old_state = event.data.get("old_state")
    if new_state is None or state_says_nothing(new_state):
        return
    if old_state is None or state_says_nothing(old_state):
        # The device is back and may hold a target that is long outdated.
        self.control_thermostat_writes.shown()
        await sync_control_thermostat(self)
        return
    if new_state.state == HVACMode.OFF:
        return
    if new_state.state != old_state.state:
        # Many integrations change the setpoint together with the mode, to a
        # placeholder or to the value of a schedule.
        if old_state.state == HVACMode.OFF:
            # Switched on again, the device takes writes it may have ignored.
            self.control_thermostat_writes.shown()
        await sync_control_thermostat(self)
        return

    previous = read_setpoint_celsius(
        self, old_state, SETPOINT_KEYS, "trigger_control_thermostat_change()"
    )
    reported = read_setpoint_celsius(
        self, new_state, SETPOINT_KEYS, "trigger_control_thermostat_change()"
    )
    current_target = self.heat_target_temperature
    if previous is None or reported is None or current_target is None:
        return
    step = device_setpoint_step(self, new_state, "trigger_control_thermostat_change()")
    window = setpoint_echo_window(step)
    if abs(reported - previous) < window:
        # An attribute refresh, such as a new room temperature.
        return
    writes = self.control_thermostat_writes
    now = self.clock.monotonic()
    if (
        writes.settle(reported, window, now)
        # Home Assistant keeps the context of a call on the entity for a few
        # seconds. A device can show the written value first and its own
        # after, rounded or clamped, so no report under it is a turn.
        or writes.wrote_under(event.context, now)
        # The target in force, as this device holds it.
        or abs(reported - current_target) < window
    ):
        return

    entity_id = new_state.entity_id
    _LOGGER.debug(
        "better_thermostat %s: control thermostat %s set to %s",
        self.device_name,
        entity_id,
        reported,
    )
    if keep_targets_for_return(
        self,
        heat=self._applied_target(reported),
        cool=None,
        cause=ChangeCause.CONTROL_THERMOSTAT,
        actor=actor_behind(event.context, device_report=True),
        origin=event.context,
    ):
        # An automation set the device while nobody is there. The room
        # returns to that target, and the device shows the lowered one again.
        await sync_control_thermostat(self)
        return
    self.last_user_change_monotonic = self.clock.monotonic()
    with change_cause(
        self,
        ChangeCause.CONTROL_THERMOSTAT,
        origin=event.context,
        device_report=True,
        entity_id=entity_id,
    ):
        self.heat_target_temperature = self._applied_target(reported)
        self._enforce_cool_above_heat()
        # A turn at the device is a manual target like one set through the
        # entity: it leaves a preset it does not match.
        self._record_manual_targets(heating=True, cooling=False)
    self._supersede_held_device_reports()
    self.async_write_ha_state()
    request_control_cycle(self, origin=event.context)
    # The room may have clamped the value, which the device has to show.
    await sync_control_thermostat(self)
