"""Shared contact sensor event handling and debounce queue.

Window and door sensors follow the same contract: a binary contact whose
confirmed "open" state suppresses heating after a configurable delay. Each
kind drives its own region of the control kernel, so the two remain
independent and can be pending at the same time; only the behavior around
them is shared. This module implements that behavior once, and
:mod:`events.window` and :mod:`events.door` bind it to the entity
attributes and the kernel region of their kind.

The window detection switch masks both regions in the control law. The
regions keep following their sensors while it is off, without delays, so
the thermostat still knows the window is open for everything but control.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
import logging
from typing import TYPE_CHECKING, Final, Literal

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import issue_registry as ir

from custom_components.better_thermostat import DOMAIN
from custom_components.better_thermostat.core.decide import KernelState
from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactReading,
    step as contact_recovery_step,
)
from custom_components.better_thermostat.core.fsm.window import (
    WindowParams,
    WindowPhase,
    WindowState,
    step as window_step,
)
from custom_components.better_thermostat.utils.clock import wait_for_ha_timer
from custom_components.better_thermostat.utils.helpers import (
    async_fire_logbook_entry,
    entry_issue_id,
)
from custom_components.better_thermostat.utils.scheduler import request_control_cycle

if TYPE_CHECKING:
    from homeassistant.core import Event, EventStateChangedData

    from custom_components.better_thermostat.climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# Words a contact sensor may use for a confirmed open/closed reading.
OPEN_WORDS: Final = frozenset({"on", "true", "open"})
CLOSED_WORDS: Final = frozenset({"off", "false", "closed"})
# A non-active sensor is not a reading, but it is a recognized state.
INACTIVE_WORDS: Final = frozenset({"unknown", "unavailable"})


def _window_region(state: KernelState) -> WindowState:
    """Return the window region of the kernel state."""
    return state.window


def _with_window_region(state: KernelState, region: WindowState) -> KernelState:
    """Return the kernel state carrying a stepped window region."""
    return replace(state, window=region)


def _door_region(state: KernelState) -> WindowState:
    """Return the door region of the kernel state."""
    return state.door


def _with_door_region(state: KernelState, region: WindowState) -> KernelState:
    """Return the kernel state carrying a stepped door region."""
    return replace(state, door=region)


def _window_sensor_entity_id(self: BetterThermostat) -> str | None:
    """Return the window sensor entity id."""
    return self.window_sensor_entity_id


def _door_sensor_entity_id(self: BetterThermostat) -> str | None:
    """Return the door sensor entity id."""
    return self.door_sensor_entity_id


def _window_open_delay(self: BetterThermostat) -> float:
    """Return the window-open debounce delay in seconds."""
    return self.window_open_delay_seconds


def _window_close_delay(self: BetterThermostat) -> float:
    """Return the window-close debounce delay in seconds."""
    return self.window_close_delay_seconds


def _door_open_delay(self: BetterThermostat) -> float:
    """Return the door-open debounce delay in seconds."""
    return self.door_open_delay_seconds


def _door_close_delay(self: BetterThermostat) -> float:
    """Return the door-close debounce delay in seconds."""
    return self.door_close_delay_seconds


def _window_queue(self: BetterThermostat) -> asyncio.Queue[bool]:
    """Return the queue feeding the window settle worker."""
    return self.window_queue_task


def _door_queue(self: BetterThermostat) -> asyncio.Queue[bool]:
    """Return the queue feeding the door settle worker."""
    return self.door_queue_task


@dataclass(frozen=True)
class ContactRole:
    """Binding of the shared contact logic to one sensor kind.

    The entity id, delay and queue accessors say where the configuration
    and the settle queue of this kind of contact live on the
    BetterThermostat instance; the two region accessors say which kernel
    region it drives. Naming the region through a pair of
    functions keeps the two regions separate types-wise, so a window event
    cannot reach the door region by a typo in a string.
    """

    kind: Literal["window", "door"]
    entity_id_of: Callable[[BetterThermostat], str | None]
    open_delay_of: Callable[[BetterThermostat], float]
    close_delay_of: Callable[[BetterThermostat], float]
    queue_of: Callable[[BetterThermostat], asyncio.Queue[bool]]
    region_of: Callable[[KernelState], WindowState]
    with_region: Callable[[KernelState, WindowState], KernelState]
    issue_translation_key: str
    learn_more_url: str


WINDOW: Final = ContactRole(
    kind="window",
    entity_id_of=_window_sensor_entity_id,
    open_delay_of=_window_open_delay,
    close_delay_of=_window_close_delay,
    queue_of=_window_queue,
    region_of=_window_region,
    with_region=_with_window_region,
    issue_translation_key="invalid_window_state",
    learn_more_url="https://better-thermostat.org/faq/window-sensor",
)

DOOR: Final = ContactRole(
    kind="door",
    entity_id_of=_door_sensor_entity_id,
    open_delay_of=_door_open_delay,
    close_delay_of=_door_close_delay,
    queue_of=_door_queue,
    region_of=_door_region,
    with_region=_with_door_region,
    issue_translation_key="invalid_door_state",
    learn_more_url="https://better-thermostat.org/faq/door-sensor",
)


CONTACT_ROLES: Final = (WINDOW, DOOR)


def _issue_id(self: BetterThermostat, role: ContactRole) -> str:
    """Return the repair issue id for this contact of this thermostat."""
    return entry_issue_id(self._config_entry_id, role.issue_translation_key)


def _contact_params(self: BetterThermostat, role: ContactRole) -> WindowParams:
    """Debounce delays from the entity configuration.

    The delays keep a short flap from switching the heating. With window
    detection off the regions switch nothing, so they follow the sensor
    without delay.
    """
    if not self.kernel_state.window_detection:
        return WindowParams()
    return WindowParams(
        open_delay_seconds=float(role.open_delay_of(self) or 0),
        close_delay_seconds=float(role.close_delay_of(self) or 0),
    )


def advance_contact_recovery(self: BetterThermostat, *, change_seen: bool) -> None:
    """Step the room's contact recovery with what its contacts read now.

    Runs after every change of the window or the door region.
    ``change_seen`` is ``False`` when the contact did not report the change
    itself, because it had no reading before or has none any more.
    """
    regions = tuple(role.region_of(self.kernel_state) for role in CONTACT_ROLES)
    self.contact_recovery = contact_recovery_step(
        self.contact_recovery,
        ContactReading(
            reported_open=any(region.reported_open for region in regions),
            confirmed_open=any(region.effective_open for region in regions),
            change_seen=change_seen,
        ),
        self.clock.monotonic(),
    )


async def trigger_contact_change(
    self: BetterThermostat, role: ContactRole, event: Event[EventStateChangedData]
) -> None:
    """Handle a contact sensor state event and step the matching region.

    Parameters
    ----------
    self :
            self instance of better_thermostat
    role :
            Binding that selects the window or door attributes.
    event :
            Event object from the eventbus. Contains the new and old state
            from the contact sensor (group).

    Returns
    -------
    None
    """

    entity_id = role.entity_id_of(self)
    # The entity id is checked before it is used as a lookup key: the state
    # machine does not accept None and would raise on it.
    if entity_id is None:
        return

    # A sensor removed from Home Assistant (disabled, deleted or renamed in
    # the entity registry) sends no new state and leaves none behind. It
    # reads like an unavailable one, so a contact that was open when it
    # disappeared cannot hold the heating off until the next reload.
    new_state_object = event.data.get("new_state")
    if new_state_object is None or self.hass.states.get(entity_id) is None:
        new_state = STATE_UNAVAILABLE
    else:
        new_state = new_state_object.state

    if new_state in OPEN_WORDS:
        new_contact_open = True
    elif new_state in CLOSED_WORDS:
        new_contact_open = False
    elif new_state in INACTIVE_WORDS:
        # A non-active contact sensor counts as closed so heating continues:
        # windows and doors are usually closed, and a lost sensor (e.g. a dead
        # battery) must not stop heating. The unavailability is still surfaced
        # as a warning so it does not go unnoticed.
        new_contact_open = False
        if new_state == "unknown":
            _LOGGER.warning(
                "better_thermostat %s: %s sensor state is unknown, assuming %s is closed",
                self.device_name,
                role.kind.capitalize(),
                role.kind,
            )
        else:
            _LOGGER.info(
                "better_thermostat %s: %s sensor is unavailable, assuming %s is closed",
                self.device_name,
                role.kind.capitalize(),
                role.kind,
            )
    else:
        _LOGGER.error(
            "better_thermostat %s: New %s sensor state '%s' not recognized",
            self.device_name,
            role.kind,
            new_state,
        )
        ir.async_create_issue(
            hass=self.hass,
            domain=DOMAIN,
            config_entry_id=self._config_entry_id,
            issue_id=_issue_id(self, role),
            is_fixable=False,
            is_persistent=False,
            learn_more_url=role.learn_more_url,
            severity=ir.IssueSeverity.ERROR,
            translation_key=role.issue_translation_key,
            translation_placeholders={"name": self.device_name, "state": new_state},
        )
        return

    # A recognized state clears the repair issue an unrecognized one raised.
    # It happens before the dedup below, because a sensor recovering to the
    # state it already had is exactly the case that leaves the issue behind.
    ir.async_delete_issue(self.hass, DOMAIN, _issue_id(self, role))

    if role is WINDOW and new_state not in INACTIVE_WORDS:
        self.observe_airing(window_open=new_contact_open)

    # Skip only readings that confirm the committed state while no
    # transition is pending. A flip during a pending transition must
    # reach the region so it can cancel a false positive or restart
    # the debounce.
    region = role.region_of(self.kernel_state)
    if new_contact_open == region.effective_open and region.pending_since is None:
        _LOGGER.debug(
            "better_thermostat %s: %s state did not change, skipping event",
            self.device_name,
            role.kind.capitalize(),
        )
        return

    if new_contact_open:
        # contact was opened, disable heating power calculation for this period
        self._heating_tracker.abort_cycle()
        self.async_write_ha_state()

    # Step the region; the queued task settles it (the region owns the
    # timing). The committed state before the step travels along to seed
    # the queue worker's announced state on its first item.
    was_open = region.effective_open
    self.kernel_state = role.with_region(
        self.kernel_state,
        window_step(
            region,
            sensor_open=new_contact_open,
            now=self.clock.monotonic(),
            params=_contact_params(self, role),
        ),
    )
    _end_airing_of_a_closed_window(self, role)
    old_state_object = event.data.get("old_state")
    reported_itself = new_state in CLOSED_WORDS or (
        new_contact_open
        and old_state_object is not None
        and old_state_object.state in CLOSED_WORDS
    )
    advance_contact_recovery(
        self, change_seen=reported_itself or _reading_unchanged(self, role, region)
    )
    try:
        role.queue_of(self).put_nowait(was_open)
    except asyncio.QueueFull:
        # A settle run is already pending; it re-reads the stepped region.
        # Only the first-ever item seeds the announced state, and a full
        # queue implies an earlier item already did or will.
        _LOGGER.debug(
            "better_thermostat %s: %s settle already pending, coalescing",
            self.device_name,
            role.kind,
        )


async def _settle_contact_region(self: BetterThermostat, role: ContactRole) -> None:
    """Drive one contact region until no transition is pending.

    The region owns the debounce timing: this helper sleeps exactly the
    remaining delay the region asks for, re-reads the sensor, and
    re-steps. A delay reconfigured mid-flight changes the next sleep,
    and a sensor that reverted cancels the transition (false positive).
    """
    while True:
        region = role.region_of(self.kernel_state)
        if region.pending_since is None:
            break
        params = _contact_params(self, role)
        delay = (
            params.open_delay_seconds
            if region.phase == WindowPhase.OPENING
            else params.close_delay_seconds
        )
        remaining = region.pending_since + delay - self.clock.monotonic()
        if remaining > 0:
            _LOGGER.debug(
                "better_thermostat %s: %s %s, waiting %.1f seconds before continuing",
                self.device_name,
                role.kind,
                "opened" if region.phase == WindowPhase.OPENING else "closed",
                remaining,
            )
            await wait_for_ha_timer(self.hass, remaining)
        self.kernel_state = role.with_region(
            self.kernel_state,
            window_step(
                role.region_of(self.kernel_state),
                sensor_open=_sensor_reads_open(self, role),
                now=self.clock.monotonic(),
                params=_contact_params(self, role),
            ),
        )
        _end_airing_of_a_closed_window(self, role)
        advance_contact_recovery(
            self,
            change_seen=_sensor_reports(self, role)
            or _reading_unchanged(self, role, region),
        )


def _end_airing_of_a_closed_window(self: BetterThermostat, role: ContactRole) -> None:
    """End the airing once the window region has committed to closed.

    A contact that reports the window closed has ended it before. This is the
    end of an airing whose contact stopped answering.
    """
    if role is WINDOW and self.kernel_state.window.phase is WindowPhase.CLOSED:
        self.observe_airing(window_open=False)


def _reading_unchanged(
    self: BetterThermostat, role: ContactRole, before: WindowState
) -> bool:
    """Return whether the region reads its contact as it did in ``before``."""
    return role.region_of(self.kernel_state).reported_open == before.reported_open


def _sensor_word(self: BetterThermostat, role: ContactRole) -> str | None:
    """Return the state the contact sensor holds, ``None`` without a sensor."""
    sensor_entity_id = role.entity_id_of(self)
    sensor = (
        self.hass.states.get(sensor_entity_id) if sensor_entity_id is not None else None
    )
    return None if sensor is None else sensor.state


def _sensor_reports(self: BetterThermostat, role: ContactRole) -> bool:
    """Return whether the contact sensor says itself that it is open or closed."""
    word = _sensor_word(self, role)
    return word in OPEN_WORDS or word in CLOSED_WORDS


def _sensor_reads_open(self: BetterThermostat, role: ContactRole) -> bool:
    """Return whether the contact sensor reads open right now.

    A non-active sensor (missing / unavailable / unknown) counts as closed,
    mirroring the live event handler; so does no sensor at all.
    """
    return _sensor_word(self, role) in OPEN_WORDS


async def _fire_contact_logbook_entry(
    self: BetterThermostat, role: ContactRole
) -> None:
    """Log that the contact switched the heating off or back on."""
    if role.region_of(self.kernel_state).effective_open:
        await async_fire_logbook_entry(
            self, f"{role.kind}_open", f"turned off because a {role.kind} was opened"
        )
    else:
        await async_fire_logbook_entry(
            self,
            f"{role.kind}_close",
            f"resumed heating because a {role.kind} was closed",
        )


def _request_control(self: BetterThermostat) -> None:
    """Publish the contact state and run a control cycle on it."""
    self.async_write_ha_state()
    if self.in_maintenance:
        # Keep state up to date during maintenance, but defer control
        # until maintenance ends.
        self._control_needed_after_maintenance = True
    else:
        request_control_cycle(self, replace_pending=True)


async def _announce_contact_change(self: BetterThermostat, role: ContactRole) -> None:
    """Fire the side effects of a committed contact change.

    With window detection off the change switches no heating, so nothing
    goes to the logbook; the state is still published.
    """
    if self.kernel_state.window_detection:
        await _fire_contact_logbook_entry(self, role)
    _request_control(self)


async def set_window_detection(self: BetterThermostat, enabled: bool) -> None:
    """Turn window detection on or off for both contact kinds.

    Each region starts over from closed and takes the sensor's current
    reading. Off, there are no delays, so every delay still running is
    dropped and a window that was just closed stops holding the heating
    off. On, the configured delays apply, so a window that is open waits
    out the open delay before it turns the heating off.

    Parameters
    ----------
    self : BetterThermostat
        the thermostat whose window detection changes
    enabled : bool
        whether open windows and doors turn the heating off
    """
    if self.kernel_state.window_detection == enabled:
        return
    self.kernel_state = replace(self.kernel_state, window_detection=enabled)
    for role in CONTACT_ROLES:
        if role.entity_id_of(self) is None:
            continue
        before = role.region_of(self.kernel_state)
        region = window_step(
            WindowState(),
            sensor_open=_sensor_reads_open(self, role),
            now=self.clock.monotonic(),
            params=_contact_params(self, role),
        )
        self.kernel_state = role.with_region(self.kernel_state, region)
        _end_airing_of_a_closed_window(self, role)
        advance_contact_recovery(
            self,
            change_seen=_sensor_reports(self, role)
            or _reading_unchanged(self, role, before),
        )
        # The settle worker compares later commits against this state, so a
        # window that opens fully after the delay is announced.
        self.announced_contact_open[role.kind] = region.effective_open
        if enabled and region.effective_open:
            await _fire_contact_logbook_entry(self, role)
        if region.pending_since is not None:
            try:
                role.queue_of(self).put_nowait(region.effective_open)
            except asyncio.QueueFull:
                # A settle run is already pending; it re-reads the region.
                pass
    _LOGGER.debug(
        "better_thermostat %s: window detection turned %s",
        self.device_name,
        "on" if enabled else "off",
    )
    _request_control(self)


async def contact_queue(self: BetterThermostat, role: ContactRole) -> None:
    """Process queued contact-open events for one sensor kind.

    Each queued item carries the committed state from before its trigger
    step; the first item seeds the announced state. Side effects derive
    from the settled region: only a flip of the effective state against
    the announced state fires the logbook entry and control kick, so
    several queued items sharing one commit announce it exactly once.
    The announced state lives on the entity, because turning window
    detection on or off moves the regions outside this worker.

    Parameters
    ----------
    self : BetterThermostat
        the thermostat whose queue is drained
    role : ContactRole
        which contact kind this worker serves, naming the queue
        and the kernel-state region it settles

    Returns
    -------
    None
        the worker runs until it is cancelled
    """
    announced = self.announced_contact_open
    try:
        while True:
            queue = role.queue_of(self)
            queued = await queue.get()
            try:
                announced.setdefault(role.kind, queued)
                await _settle_contact_region(self, role)
                effective = role.region_of(self.kernel_state).effective_open
                if effective != announced[role.kind]:
                    announced[role.kind] = effective
                    await _announce_contact_change(self, role)
            except asyncio.CancelledError:
                _LOGGER.debug(
                    "better_thermostat %s: %s queue processing cancelled",
                    self.device_name,
                    role.kind.capitalize(),
                )
                raise
            finally:
                queue.task_done()
    except asyncio.CancelledError:
        _LOGGER.debug(
            "better_thermostat %s: %s queue task cancelled",
            self.device_name,
            role.kind.capitalize(),
        )
        raise
