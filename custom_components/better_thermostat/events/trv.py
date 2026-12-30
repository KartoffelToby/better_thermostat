"""TRV event handlers and helpers for better_thermostat.

This module contains the various Home Assistant TRV event handlers and
helper functions used by the Better Thermostat integration to read and
convert thermostat states and prepare outbound payloads.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
import logging
import math
from typing import TYPE_CHECKING, NotRequired, TypedDict

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, Event, EventStateChangedData, State, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from custom_components.better_thermostat.adapters.delegate import get_calibration_offset
from custom_components.better_thermostat.calibration import (
    calculate_calibration_local,
    calculate_calibration_setpoint,
)
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.target_change import ChangeCause
from custom_components.better_thermostat.events.channel_reports import (
    note_offset_on_climate,
)
from custom_components.better_thermostat.events.cooler import cooling_writes_as_held
from custom_components.better_thermostat.model_fixes.model_quirks import (
    is_plausible_trv_temperature,
    lowest_setpoint,
    trv_report_is_unreadable,
)
from custom_components.better_thermostat.trv import UnreadReport
from custom_components.better_thermostat.utils.absence import (
    actor_behind,
    keep_targets_for_return,
)
from custom_components.better_thermostat.utils.advanced_flags import advanced_flag
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CONF_CHILD_LOCK,
    CONF_HOMEMATICIP,
    CONF_NO_OFF_SYSTEM_MODE,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.held_offset import diverging_offset
from custom_components.better_thermostat.utils.helpers import (
    TRV_SETPOINT_KEYS,
    InboundSetpoint,
    SentCommand,
    adopt_reported_hvac_modes,
    attr_to_celsius,
    configured_calibration_mode,
    configured_calibration_output,
    convert_to_float,
    cooler_send_cache,
    cooling_owns_dual_role_device,
    cooling_owns_dual_role_report,
    defers_to_bound_sensor,
    device_offers_mode,
    device_released,
    dual_role_entity_id,
    group_all_members_off,
    is_own_context,
    is_switchbot_matter_trv,
    mode_remap,
    normalize_step,
    published_in_whole_fahrenheit,
    read_bound_celsius,
    read_setpoint_celsius,
    regulation_target,
    resolve_inbound_setpoint,
    resolve_state_change_event,
    room_mode_intent,
    setpoint_at_minimum,
    setpoint_echo_window,
    target_offset_of,
)
from custom_components.better_thermostat.utils.hvac_action import parse_hvac_action
from custom_components.better_thermostat.utils.scheduler import request_control_cycle
from custom_components.better_thermostat.utils.target_changes import change_cause

if TYPE_CHECKING:
    from custom_components.better_thermostat.climate import BetterThermostat
    from custom_components.better_thermostat.trv import Trv

_LOGGER = logging.getLogger(__name__)


class OutboundTrvPayload(TypedDict):
    """The writes one control cycle sends to a TRV, in °C.

    ``system_mode`` is the mode in the device's own spelling, or None when
    the device's mode is left untouched. ``local_temperature_calibration``
    is present only for a TRV calibrated through its local offset.
    """

    temperature: float | None
    local_temperature: float | None
    system_mode: str | None
    local_temperature_calibration: NotRequired[float]


def accepts_user_setpoint(
    trv: Trv, *, is_echo: bool, child_lock: bool, was_off: bool
) -> bool:
    """Decide whether a setpoint a TRV reports is a user press to adopt.

    An open window or door does not decide it: a turn at the knob then is
    the user's word on the room's target, as a target set in Home Assistant
    is. The contact keeps suppressing the heating, and the cycle the adopted
    turn requests writes the suppressed setpoint back to the device; once
    the contact closes the room heats to the adopted target. A device
    without an off mode stays on while the contact is open, parked at its
    minimum, and that minimum coming back is an echo. A device BT switches
    off for the contact falls under the ``hvac_mode`` and ``was_off`` rules
    below, so neither what it reports while off nor the setpoint it shows
    when switched on at the device is a press.

    Parameters
    ----------
    trv
        The device that reported the setpoint. ``target_temperature_received``
        and ``system_mode_received`` say whether BT's own commands have
        landed, ``hvac_mode`` says whether the device is off, and
        ``ignore_trv_states`` is set while BT drives the device.
    is_echo
        Whether the reported value is a BT write coming back.
    child_lock
        Whether the device is configured as child-locked, so a press on
        its knob does not speak for the user.
    was_off
        Whether the device was off before this report. A report that
        switches it on carries a setpoint turned while it was off, which is
        no more a press than one reported while it is still off.

    Returns
    -------
    bool
        ``True`` when the report is a user press BT adopts as its own
        target, ``False`` when any guard suppresses it.
    """
    return (
        not is_echo
        and not child_lock
        and trv.target_temperature_received is True
        and trv.system_mode_received is True
        and trv.hvac_mode != HVACMode.OFF
        and not was_off
        and not trv.ignore_trv_states
    )


def _hold_report(
    self: BetterThermostat,
    trv: Trv,
    old_state: State,
    new_state: State,
    *,
    copied: bool = False,
    held_state: bool = False,
) -> None:
    """Park a report that arrives while a control cycle holds the handler off.

    The end of the cycle reads the device's state against the state kept
    here, which answers the one question the handler asks of a previous
    state: whether the device was publishing a setpoint. A report whose
    previous state carries none is the device coming back, and the state it
    came back from becomes the reference. A later report that moves the
    setpoint the device came back with makes the state before that move the
    reference, so a knob turned after the return is still read as a press.
    A later report that switches the device on makes the off state it
    switched on from the reference, and off the mode it is judged against,
    as the handler would have cached the earlier report outside a cycle.
    A report that moves the setpoint of a device that is on, after the
    reference was set to off, makes the state before that move the reference
    and its mode the mode it is judged against: outside a cycle the handler
    has cached the device as on by then, and reads the move as a press.
    Any report that moves the setpoint of a device that is on is kept as
    the held turn, for the end of the cycle to read when a later report
    switches the device off, brings it back or shows the setpoint it woke
    with, which is no turn itself. Neither is a setpoint a confirmation
    replaced: its deadline can pass before the end of the cycle, so it is
    judged when the report arrives and kept as the held echo. A report ``copied`` from a
    neighbour's write is no turn, and the end of the cycle could no longer
    tell once the neighbour has moved on.

    A ``held_state`` report stands in for one that crossed a release or a
    take-back. The end of the cycle reads it as such as long as no report of
    the device's own was held since, so the setpoint it shows is no turn.
    """
    unread = trv.unread_report
    only_held_states = held_state and (unread is None or unread.held_state)
    previous_setpoint = _held_setpoint(self, old_state)
    reported_setpoint = _held_setpoint(self, new_state)
    shows_superseded = reported_setpoint is not None and _shows_superseded_setpoint(
        self, trv, reported_setpoint
    )
    returned = previous_setpoint is None
    moved_after_return = _held_setpoint(
        self, unread.state_before if unread is not None else None
    ) is None and previous_setpoint != _held_setpoint(self, new_state)
    switched_on_after_first_report = (
        unread is not None
        and old_state.state == HVACMode.OFF
        and _reports_on(new_state)
    )
    pressed_after_switch_on = (
        not trv.switched_on_during_cycle
        and unread is not None
        and unread.hvac_mode_before == HVACMode.OFF
        and _reports_on(old_state)
        and _reports_on(new_state)
        and previous_setpoint != _held_setpoint(self, new_state)
    )
    if unread is None or returned or moved_after_return:
        mode_before = HVACMode.OFF if trv.switched_on_during_cycle else trv.hvac_mode
        unread = UnreadReport(state_before=old_state, hvac_mode_before=mode_before)
    if switched_on_after_first_report:
        unread = UnreadReport(state_before=old_state, hvac_mode_before=HVACMode.OFF)
    if pressed_after_switch_on:
        unread = UnreadReport(state_before=old_state, hvac_mode_before=old_state.state)
    if (
        not copied
        and not trv.switched_on_during_cycle
        and _reports_on(old_state)
        and _reports_on(new_state)
        and previous_setpoint is not None
        and reported_setpoint is not None
        and reported_setpoint != previous_setpoint
        and not trv.shows_wake_up_setpoint(reported_setpoint)
        and not shows_superseded
    ):
        trv.held_turn = (old_state, new_state)
    trv.held_echo = reported_setpoint if shows_superseded else None
    trv.unread_report = replace(unread, held_state=only_held_states)


def _note_wake_up(
    self: BetterThermostat, trv: Trv, entity_id: str, old_state: State, new_state: State
) -> None:
    """Note what a report says about a TRV Better Thermostat just switched on.

    Some TRVs report their maximum of their own accord some seconds after they
    were switched on, and SwitchBot TRVs under Matter report 26 °C. The report is judged when it arrives, because
    a control cycle can hold it past the end of the wake-up window. A device
    that shows the switch late, a sleeping one for example, wakes up from then.
    A device the cooling channel took over no longer wakes up to heat.
    """
    now = self.clock.monotonic()
    # A switch the device did not answer is on record as withdrawn and can
    # still land.
    withdrawn = trv.withdrawn_hvac_mode
    switch_outstanding = trv.system_mode_received is False or (
        withdrawn is not None and now < withdrawn.until
    )
    if (
        trv.woken_at is not None
        and switch_outstanding
        and old_state.state == HVACMode.OFF
        and _reports_on(new_state)
    ):
        trv.woken_at = now
    if not _reports_on(new_state):
        return
    if cooling_owns_dual_role_report(self, entity_id, new_state.state):
        trv.woken_at = None
        trv.wake_up_setpoint = None
        return
    reported = read_setpoint_celsius(
        self, new_state, TRV_SETPOINT_KEYS, "_note_wake_up()"
    )
    if reported is not None:
        # The maximum as the device publishes it, converted as its setpoint is.
        # ``trv.max_temp`` bounds what is written and lies inward of it on a
        # Fahrenheit system.
        maximum = attr_to_celsius(self, new_state, "max_temp", None, "_note_wake_up()")
        trv.note_wake_up_setpoint(
            reported,
            trv.max_temp if maximum is None else maximum,
            now,
            switchbot=is_switchbot_matter_trv(self.hass, entity_id),
        )


def sibling_setpoint_writes(
    self: BetterThermostat, entity_id: str
) -> list[tuple[float, float]]:
    """Return the setpoints Better Thermostat wants the room's other TRVs to hold.

    Some systems keep the TRVs of one room on a shared setpoint: Tado copies
    the setpoint of one TRV in a Tado room onto the others. A calibration that
    gives each TRV its own setpoint then sees a TRV report the value Better
    Thermostat wrote to its neighbour. That value is Better Thermostat's own
    write arriving at the wrong device, not a turn at the device, so it counts
    among the values Better Thermostat wrote. A TRV released to the user is
    not Better Thermostat's to write, so its values do not count.

    Only values the neighbour is meant to hold now count: its last command,
    the writes still on the wire, and the setpoint it confirmed for that
    command, which may be another form of it such as one step lower. A
    confirmation of a command since replaced does not count: a neighbour
    that has not yet taken the room's new setpoint still confirms the
    previous one, which is the value a user turns back to.

    A neighbour whose state is unreadable (missing, unavailable, or
    ``unknown`` on a model that does not operate while ``unknown``) takes no
    write and copies none, and its command is the one from before it dropped
    out, so it counts with no value.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose TRVs are compared.
    entity_id : str
        The TRV that reported; its own writes are not included.

    Returns
    -------
    list[tuple[float, float]]
        The last command, the setpoint confirmed for it and the writes still
        on the wire of every other readable TRV the room controls, in °C,
        each with the setpoint step of the TRV it was written to.
    """
    values: list[tuple[float, float]] = []
    for sibling_id, sibling in self.real_trvs.items():
        if (
            sibling_id == entity_id
            or device_released(self, sibling_id)
            or trv_report_is_unreadable(
                self, sibling_id, self.hass.states.get(sibling_id)
            )
        ):
            continue
        confirmed = (
            sibling.confirmed_setpoint
            if sibling.confirmed_command == sibling.commanded_setpoint
            else None
        )
        step = normalize_step(
            sibling.target_temp_step or self.bt_target_temperature_step
        )
        values += [
            (value, step)
            for value in (
                sibling.commanded_setpoint,
                confirmed,
                *sibling.echo_setpoint_values(),
            )
            if value is not None
        ]
    return values


def reports_sibling_write(
    self: BetterThermostat, entity_id: str, reported: float, step: float
) -> bool:
    """Return whether a reported setpoint is one BT wrote to another TRV of the room.

    A system that keeps one setpoint per room holds one value for all of its
    TRVs, so the copy sits on both TRVs' grids and matches the neighbour's
    write within the echo window of the finer of the two steps. A value a
    coarser step away from the write, such as a whole degree next to a
    half-degree write, is a setpoint of its own.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose TRVs are compared.
    entity_id : str
        The TRV that reported; its own writes are not included.
    reported : float
        The setpoint the TRV reported, in °C.
    step : float
        The setpoint step of the TRV that reported, in °C.

    Returns
    -------
    bool
        Whether the reported setpoint is one of the values
        ``sibling_setpoint_writes`` returns.
    """
    return any(
        abs(reported - value) < setpoint_echo_window(min(step, sibling_step))
        for value, sibling_step in sibling_setpoint_writes(self, entity_id)
    )


def _note_copied_setpoint(
    self: BetterThermostat, trv: Trv, entity_id: str, reported: float
) -> bool:
    """Record whether a TRV's reported setpoint is a copy of a neighbour's write.

    A system that keeps one setpoint per room copies a value BT wrote to one
    of the room's other TRVs onto this one, and the device reports it as it
    got it. The device holds the copy until it reports another setpoint, so
    a later report of it is BT's write even once the neighbour has moved on;
    a report of any other value ends the copy.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose TRVs are compared.
    trv : Trv
        The TRV that reported; its copy is updated.
    entity_id : str
        The TRV's entity id.
    reported : float
        The setpoint the TRV reported, in °C, before any range clamp.

    Returns
    -------
    bool
        Whether the reported setpoint is a neighbour's write or the copy the
        TRV already held.
    """
    step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    copied = reports_sibling_write(self, entity_id, reported, step) or (
        trv.copied_setpoint is not None
        and abs(reported - trv.copied_setpoint) < setpoint_echo_window(step)
    )
    trv.copied_setpoint = reported if copied else None
    return copied


def _note_copied_report(
    self: BetterThermostat, trv: Trv, entity_id: str, state: State
) -> bool:
    """Update a TRV's copy from a report the handler reads no further.

    A report that says the device is gone says nothing about what it holds,
    whatever setpoint it still names.

    Returns
    -------
    bool
        Whether the report carries a neighbour's write or the TRV's copy.
    """
    if trv_report_is_unreadable(self, entity_id, state):
        return False
    reported = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "trigger_trv_change()"
    )
    if reported is None:
        return False
    return _note_copied_setpoint(self, trv, entity_id, reported)


def reports_written_setpoint(
    self: BetterThermostat, entity_id: str, trv: Trv, state: State | None
) -> bool | None:
    """Return whether a TRV state carries a setpoint Better Thermostat wrote.

    The setpoint counts as written when it lies within the echo window of the
    last command, the setpoint the device last confirmed, or a write since,
    of the same values of the room's other TRVs, of a setpoint a confirmation
    on this TRV replaced within the last ``SUPERSEDED_SETPOINT_ECHO_SECONDS``,
    of the setpoint the device woke with,
    and on the device that also serves as the cooler, of the cooling
    channel's writes as the device holds them.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose writes the setpoint is compared with.
    entity_id : str
        The TRV the state belongs to; it decides whether the cooling
        channel's writes count as well.
    trv : Trv
        The TRV's record, which holds its writes and its step.
    state : State | None
        The state the TRV reported.

    Returns
    -------
    bool | None
        None when the state carries no setpoint or nothing has been written
        to compare it with, else whether the setpoint is one of those writes.
        Another TRV's write counts the way ``reports_sibling_write`` matches
        it, within the window of the finer of the two TRVs' steps.
    """
    reported = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "reports_written_setpoint()"
    )
    known: list[float | None] = [
        trv.commanded_setpoint,
        trv.confirmed_setpoint,
        *trv.echo_setpoint_values(),
        *trv.superseded_setpoint_values(self.clock.monotonic()),
        trv.copied_setpoint,
    ]
    if state is not None and entity_id == dual_role_entity_id(self):
        known += cooling_writes_as_held(self, state)
    written = [value for value in known if value is not None]
    if reported is None or not (written or sibling_setpoint_writes(self, entity_id)):
        return None
    step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    window = setpoint_echo_window(step)
    return any(
        abs(reported - value) < window for value in written
    ) or reports_sibling_write(self, entity_id, reported, step)


def _reports_only_own_writes(
    self: BetterThermostat, trv: Trv, entity_id: str, old_state: State, new_state: State
) -> bool:
    """Return whether a report under BT's own context carries only BT's writes.

    Home Assistant stamps every state an entity writes for a few seconds after
    a service call with the context of that call, and an integration that
    receives the device's reports over a radio or a broker sets no context of
    its own. A press at the device inside those seconds therefore reaches the
    handler under BT's context as well, so the context alone does not say the
    report is BT's write coming back. The values do: a report is BT's own when
    its mode is the one the device already reported or the one BT last sent
    it, and its setpoint is the one the device already reported or one BT
    wrote to it.
    """
    if new_state.state not in (old_state.state, trv.last_hvac_mode):
        return False
    reported = read_setpoint_celsius(
        self, new_state, TRV_SETPOINT_KEYS, "_reports_only_own_writes()"
    )
    if reported is None or reported == read_setpoint_celsius(
        self, old_state, TRV_SETPOINT_KEYS, "_reports_only_own_writes()"
    ):
        return True
    return reports_written_setpoint(self, entity_id, trv, new_state) is True


def _reports_on(state: State) -> bool:
    """Return whether a held report's state names a mode other than off."""
    return state.state not in (HVACMode.OFF, STATE_UNAVAILABLE, STATE_UNKNOWN)


def _held_setpoint(self: BetterThermostat, state: State | None) -> float | None:
    """Return the setpoint a held report's state carries, or None."""
    return read_setpoint_celsius(self, state, TRV_SETPOINT_KEYS, "_hold_report()")


def _shows_superseded_setpoint(
    self: BetterThermostat, trv: Trv, setpoint: float
) -> bool:
    """Return whether a reported setpoint is one a confirmation replaced lately."""
    window = setpoint_echo_window(
        normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    )
    return any(
        abs(setpoint - superseded) < window
        for superseded in trv.superseded_setpoint_values(self.clock.monotonic())
    )


def _adopt_reported_range(
    self: BetterThermostat, entity_id: str, trv: Trv, state: State
) -> bool:
    """Take the range a TRV publishes while it heats as the range it is driven in.

    Some integrations publish a range that depends on the device's mode, and
    Home Assistant checks a setpoint against the range of the mode the device
    is in: HomeKit Controller publishes the device's own range while a
    thermostat heats and Home Assistant's defaults of 7 to 35 °C in off and
    in the modes it has no range of its own for. A range read in any of those
    would let setpoints through that the device refuses once it heats, so
    only a report whose mode decodes to heat replaces it. A bound the report
    does not publish keeps its value. The bounds are also kept as published,
    as the TRV's heating range the room's own range is derived from.

    Returns
    -------
    bool
        True when the report changed the range.
    """
    if mode_remap(self, entity_id, state.state, True) != HVACMode.HEAT:
        return False
    _max_temp = read_bound_celsius(
        self, state, "max_temp", lower=False, context="trigger_trv_change()"
    )
    _min_temp = read_bound_celsius(
        self, state, "min_temp", lower=True, context="trigger_trv_change()"
    )
    _last_low, _last_high = trv.heating_range or (None, None)
    trv.heating_range = (
        _last_low if _min_temp is None else _min_temp,
        _last_high if _max_temp is None else _max_temp,
    )
    _ceiling = trv.max_temp if _max_temp is None else _max_temp
    _floor = (
        trv.min_temp
        if _min_temp is None
        else lowest_setpoint(self, entity_id, _min_temp)
    )
    if (_floor, _ceiling) == (trv.min_temp, trv.max_temp):
        return False
    _LOGGER.info(
        "better_thermostat %s: TRV %s now publishes the range %s to %s (was %s to %s)",
        self.device_name,
        entity_id,
        _floor,
        _ceiling,
        trv.min_temp,
        trv.max_temp,
    )
    # A setpoint the device held in place of its old maximum says nothing
    # about the one it publishes now, and the next write of it finds out.
    if _ceiling != trv.max_temp:
        trv.held_ceiling = None
    trv.min_temp = _floor
    trv.max_temp = _ceiling
    return True


def hand_over_trv(self: BetterThermostat, entity_id: str, trv: Trv) -> bool:
    """Settle a TRV's record for a release or a take-back that just happened.

    A report still on its way to the handler was sent by whoever held the
    TRV before, so the handover is counted and such a report is not read as
    the TRV's. What the TRV was sent before is no repeat for the cycle that
    takes it back, and a neighbour's setpoint it copied says nothing about a
    turn after it.

    A TRV that is no longer released is read from the state Home Assistant
    holds. Home Assistant sets a state before it hands its report to the
    listeners, so that state is at least as new as any report still on its
    way. Its mode is cached as it reports it and its heating range is read as
    a report's, so the next report reads as no change. Its setpoint was set
    while the device was the user's and is kept as the TRV's copy: a report
    that repeats it is no press, and the room's next control cycle writes the
    room's setpoint over it. A state that says the device is gone says
    nothing about what it holds, and a TRV still awaiting its initialisation
    reads the device's state itself.

    Returns
    -------
    bool
        True when that read moved the TRV's heating range or the bounds it
        is driven in.
    """
    trv.handovers += 1
    trv.last_hvac_mode_sent = None
    trv.mode_write_run_mode = None
    trv.mode_write_run = 0
    trv.copied_setpoint = None
    if device_released(self, entity_id) or trv.awaiting_initialization:
        return False
    state = self.hass.states.get(entity_id)
    if state is None or trv_report_is_unreadable(self, entity_id, state):
        return False
    adopt_reported_hvac_modes(trv, state.attributes.get("hvac_modes"))
    trv.hvac_mode = state.state
    trv.copied_setpoint = read_setpoint_celsius(
        self, state, TRV_SETPOINT_KEYS, "hand_over_trv()"
    )
    # A device that left the setpoint it woke with while it was the user's
    # can be turned back to it.
    if not trv.shows_wake_up_setpoint(trv.copied_setpoint):
        trv.wake_up_setpoint = None
    heating_range_before = trv.heating_range
    return (
        _adopt_reported_range(self, entity_id, trv, state)
        or trv.heating_range != heating_range_before
    )


def _crossed_handover(trv: Trv, handovers: int) -> bool:
    """Return whether the TRV was released or taken back since ``handovers``."""
    return trv.handovers != handovers


def _report_of_held_state(
    entity_id: str, state: State | None
) -> Event[EventStateChangedData]:
    """Build a report of the state Home Assistant holds that changes nothing.

    It stands in for a report that crossed a release or a take-back: the
    state it repeats is at least as new as that report, and the change that
    report carried was made by whoever held the device before. A TRV whose
    state is gone gives a report the handler reads nothing of.
    """
    return Event(
        EVENT_STATE_CHANGED,
        EventStateChangedData(entity_id=entity_id, old_state=state, new_state=state),
        context=Context(),
    )


def _internal_temperature_interval(trv: Trv) -> float:
    """Return the seconds between two internal temperatures taken from a TRV.

    A HomematicIP valve is radio-duty-cycle limited and is therefore read
    far apart; every other integration only needs the short anti-flicker
    window.
    """
    return 600 if advanced_flag(trv.advanced, CONF_HOMEMATICIP) else 5


def _note_reported_temperature(trv: Trv, reading: float) -> bool:
    """Note when a TRV first reported a reading, until the reading is stored.

    A device repeats its reading with every other attribute it reports, so a
    repeat keeps the time of the first report. A device back at the stored
    reading has reported that one anew.

    Returns
    -------
    bool
        True when the stored reading was reported anew.
    """
    held_back = trv.internal_temperature_held_back
    if reading == trv.current_temperature:
        if held_back is not None:
            trv.internal_temperature_reported = dt_util.utcnow()
            trv.internal_temperature_held_back = None
        return held_back is not None
    if held_back is None or held_back[0] != reading:
        trv.internal_temperature_held_back = (reading, dt_util.utcnow())
    return False


def _store_reported_temperature(trv: Trv, reading: float) -> None:
    """Store a TRV's reading together with the time it was first reported."""
    held_back = trv.internal_temperature_held_back
    trv.current_temperature = reading
    trv.internal_temperature_reported = (
        held_back[1] if held_back is not None and held_back[0] == reading else None
    )
    trv.internal_temperature_held_back = None
    trv.last_internal_sensor_change = dt_util.now()


def _take_temperature_of_own_report(
    self: BetterThermostat, trv: Trv, entity_id: str, state: State
) -> None:
    """Have the internal temperature read that arrives under BT's own context.

    Home Assistant stamps the device's own reports with BT's context for a few
    seconds after a write, so a new reading can come with the echo of one.
    While an offset write is unconfirmed the reading is left to the next
    report, which confirms the write with it.
    """
    # A device that is gone can keep its last temperature as an attribute.
    reading = (
        None
        if trv_report_is_unreadable(self, entity_id, state)
        else attr_to_celsius(
            self, state, "current_temperature", None, "TRV_current_temp"
        )
    )
    if reading is None:
        # A reading that returns after the gap is a new one.
        trv.internal_temperature_held_back = None
        return
    if not is_plausible_trv_temperature(self, entity_id, reading):
        return
    _note_reported_temperature(trv, reading)
    if reading == trv.current_temperature or (
        trv.calibration_received is False
        and trv.calibration is CalibrationOutput.LOCAL_BASED
    ):
        return
    _read_internal_temperature_later(
        self, trv, entity_id, _internal_temperature_interval(trv)
    )


def _read_internal_temperature_later(
    self: BetterThermostat, trv: Trv, entity_id: str, interval_seconds: float
) -> None:
    """Read a device's internal temperature again once its debounce is over.

    A reading turned away only because it came within the debounce interval
    of the last one is the device's temperature once the interval is over: a
    device that reports on change says nothing more until it moves again.
    The interval runs from the reading the device last had accepted, which a
    reading that bypasses the debounce can move while the wait is on, so the
    wait lasts until the interval from the latest one is over. The wait runs
    on Home Assistant's timer, and the task around it is what the entity
    cancels when it is removed.

    The pending flag is set before the task is created, since Home Assistant
    starts the task eagerly and its coroutine can run to its end inside the
    call that creates it. It is cleared however the reread ends: by the
    coroutine once it runs, here when no task is created, and by the task's
    done callback when the task is cancelled before its coroutine starts,
    which then never runs a line of it.
    """
    if trv.internal_reread_pending:
        return
    started = False

    async def _wait(delay_seconds: float) -> None:
        due: asyncio.Future[None] = self.hass.loop.create_future()

        @callback
        def _due(_now: datetime) -> None:
            if not due.done():
                due.set_result(None)

        cancel_timer = async_call_later(self.hass, delay_seconds, _due)
        try:
            await due
        finally:
            cancel_timer()

    async def _reread() -> None:
        nonlocal started
        started = True
        try:
            while True:
                _last = trv.last_internal_sensor_change
                if _last is None:
                    break
                _remaining = interval_seconds - (dt_util.now() - _last).total_seconds()
                if _remaining <= 0:
                    break
                await _wait(max(0.1, _remaining))
        finally:
            trv.internal_reread_pending = False
        if self.is_removed or self.real_trvs.get(entity_id) is not trv:
            return
        _state = self.hass.states.get(entity_id)
        # A device that is gone has had its reading invalidated; the
        # attributes it still carries are not a live temperature.
        if trv_report_is_unreadable(self, entity_id, _state):
            return
        _reading = attr_to_celsius(
            self, _state, "current_temperature", None, "TRV_current_temp"
        )
        if _reading is None or not is_plausible_trv_temperature(
            self, entity_id, _reading
        ):
            return
        if _reading == trv.current_temperature:
            # An offset held back while this read was due can be computed now.
            if diverging_offset(self, trv) is not None:
                request_control_cycle(
                    self, origin=None if _state is None else _state.context
                )
            return
        _LOGGER.debug(
            "better_thermostat %s: TRV %s internal temperature read again after "
            "the debounce interval: %s to %s",
            self.device_name,
            entity_id,
            trv.current_temperature,
            _reading,
        )
        _store_reported_temperature(trv, _reading)
        # The reading is the one the state carries, so the cycle answers
        # that state's report as it would have answered it on arrival.
        request_control_cycle(self, origin=None if _state is None else _state.context)

    def _release_unstarted(_task: asyncio.Task[object]) -> None:
        if not started:
            trv.internal_reread_pending = False

    trv.internal_reread_pending = True
    task = self.task_manager.create_task(
        _reread(), name=f"bt_internal_reread_{entity_id}"
    )
    if task is None:
        trv.internal_reread_pending = False
        return
    task.add_done_callback(_release_unstarted)


def _decode_offset_turn(
    self: BetterThermostat, reported: float, commanded: float
) -> float:
    """Return the heating target a turn of a TRV driven with the target offset names.

    The device holds the target plus the offset, so the offset comes off a
    setpoint turned on it. The room's range and the cooling cap can hold
    the shifted target short of the full offset, and a turn from there
    decoded by the full offset can land on the far side of the target it
    turned from: up from a target of 29 °C written as 30 °C with an offset
    of +3 K decodes 30.5 °C as 27.5 °C. A turn that would so reverse is
    taken as the same turn of the target, by the distance the knob moved
    from what was written.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat the TRV belongs to.
    reported : float
        The setpoint the TRV reports, in °C.
    commanded : float
        The setpoint last written to the TRV, in °C.

    Returns
    -------
    float
        The heating target the turn names, in °C, before the room's range
        is applied.
    """
    target_offset = target_offset_of(self)
    decoded = reported - target_offset
    target = self.heat_target_temperature
    if math.isclose(regulation_target(self) - target, target_offset, abs_tol=1e-9):
        return decoded
    turned = reported - commanded
    if (turned > 0 and decoded < target) or (turned < 0 and decoded > target):
        return target + turned
    return decoded


def _keep_report_for_return(
    self: BetterThermostat,
    trv: Trv,
    setpoint: InboundSetpoint,
    *,
    cooling: bool,
    origin: Context | None,
) -> bool:
    """Take a reported setpoint an automation set while nobody is there.

    A turn at the device is the user's and applies. An automation that sets
    the TRV itself is heard like one that sets the thermostat: the room
    returns to that target, and the cycle requested for the report writes
    the room's own target back to the TRV.
    """
    actor = actor_behind(origin, device_report=True)
    if cooling:
        return keep_targets_for_return(
            self,
            heat=None,
            cool=setpoint.value,
            cause=ChangeCause.COOLER,
            actor=actor,
            origin=origin,
        )
    target = (
        setpoint.raw - target_offset_of(self)
        if trv.commanded_setpoint is None
        else _decode_offset_turn(self, setpoint.raw, trv.commanded_setpoint)
    )
    return keep_targets_for_return(
        self,
        heat=self._applied_target(target),
        cool=None,
        cause=ChangeCause.TRV,
        actor=actor,
        origin=origin,
    )


def _report_origin(self: BetterThermostat, context: Context) -> Context | None:
    """Return the cause a device report speaks for, or None for the device.

    A report under the context of one of BT's own writes that still moves
    the target is no copy of that write: the device moved it, and the cause
    of BT's write does not stand behind the move.
    """
    return None if is_own_context(self, context) else context


def end_withdrawn_mode_on_cool_report(
    self: BetterThermostat, entity_id: str, reported: State | None
) -> None:
    """Forget a withdrawn mode command once the device reports COOL after it.

    A device carrying both roles that reports COOL while the cooling channel
    owns it has taken that channel's command, which supersedes every heating
    command still on the wire, so the mode it left is no longer one that
    can land late: a report of it from now on is a press. The device's own
    echo of that command says so as well, and no cycle follows it to say it
    instead. A COOL report while the heating channel owns the device is the
    mode a heating command is moving it out of, and that command can still
    land late.

    This holds for a report as it arrives and for the state Home Assistant
    holds, which is the newest report. A report read later than it arrived
    says nothing about a command withdrawn in between: the device had not
    taken the command that replaced it when it reported.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat the TRV belongs to.
    entity_id : str
        The reporting device.
    reported : State | None
        The report as it arrives, or the state Home Assistant holds.
    """
    trv = self.real_trvs.get(entity_id)
    if (
        trv is not None
        and reported is not None
        and reported.state == HVACMode.COOL
        and cooling_owns_dual_role_device(self, entity_id)
    ):
        trv.withdrawn_hvac_mode = None


def note_trv_report(
    self: BetterThermostat, event: Event[EventStateChangedData]
) -> None:
    """Hold a TRV's report against the write log of what it shows.

    That is its setpoint and mode, and its offset where the ecosystem shows
    it on the climate entity.

    Every report of the TRV passes here once, as it arrives, also one the
    handler reads later or not at all. A released TRV is the user's, and the
    setpoint and mode a dual-role device reports while it cools belong to
    the cooling channel, so neither is held against what was written.
    """
    old_state = event.data.get("old_state")
    new_state = event.data.get("new_state")
    entity_id = event.data.get("entity_id")
    trv = self.real_trvs.get(entity_id)
    if (
        trv is None
        or new_state is None
        or new_state.state == STATE_UNAVAILABLE
        or device_released(self, entity_id)
    ):
        return
    note_offset_on_climate(self, trv, new_state)
    written = trv.write_log.last_written("temperature")
    if written is None and trv.write_log.last_written("hvac_mode") is None:
        return
    if cooling_owns_dual_role_report(self, entity_id, new_state.state):
        return
    now = dt_util.now()
    if new_state.state != STATE_UNKNOWN:
        trv.write_log.note_report(
            "hvac_mode",
            new_state.state,
            now,
            matches=new_state.state == trv.write_log.last_written("hvac_mode"),
            moved=old_state is None or old_state.state != new_state.state,
        )
    if not isinstance(written, int | float):
        return
    reported = read_setpoint_celsius(
        self, new_state, TRV_SETPOINT_KEYS, "note_trv_report()"
    )
    if reported is None:
        return
    step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    trv.write_log.note_report(
        "temperature",
        reported,
        now,
        matches=abs(reported - written) < setpoint_echo_window(step),
        moved=reported
        != read_setpoint_celsius(
            self, old_state, TRV_SETPOINT_KEYS, "note_trv_report()"
        ),
    )


async def trigger_trv_change(
    self: BetterThermostat,
    event: Event[EventStateChangedData],
    *,
    mode_settled: bool = False,
    request_cycle: bool = True,
    prior_hvac_mode: str | None = None,
    earlier_turn: bool = False,
    handovers: int | None = None,
    held_state: bool = False,
    report_context: Context | None = None,
) -> None:
    """Trigger a change in the trv state.

    ``mode_settled`` reads a report whose mode the end of a control cycle
    has already settled, so the mode it carries is left to the device's next
    report. ``request_cycle=False`` reads the report without requesting a
    control cycle for it, for a caller that decides that itself.
    ``prior_hvac_mode`` is the mode the device was cached in before the
    report, for a caller whose cache has moved since; without it the cache
    is that mode. ``earlier_turn`` reads a turn a control cycle held off. It
    was no copy when it arrived and the TRV's copy follows the reports after
    it, so the two are not compared.

    ``handovers`` is the TRV's handover count when the report arrived; without
    it the count is read here. A report that crossed a release or a take-back
    of the TRV was sent by a device someone else held, and nothing of it is
    read: the state Home Assistant holds is read in its place, as a report
    that changes nothing.

    ``held_state`` reads such a stand-in. Its setpoint is no turn: a turn
    made since the handover reaches the handler as a report of its own, and
    one made before it was the user's. The setpoint is never adopted, so
    what the TRV holds is read without becoming the room's target.

    ``report_context`` is the context the device reported under, for a
    caller that hands the report over under a context of its own; without it
    the event's context is. A target the report moves is attributed to it.
    """
    if self.startup_running:
        return
    if self.bt_update_lock:
        return
    _main_change = False
    resolved_event = resolve_state_change_event(
        self, event, "TRV", skip_own_context=False
    )
    if resolved_event is None:
        return
    old_state, new_state, entity_id = resolved_event

    _org_trv_state = self.hass.states.get(entity_id)
    if _org_trv_state is None:
        _LOGGER.debug(
            "better_thermostat %s: TRV %s state not found in registry, skipping",
            self.device_name,
            entity_id,
        )
        return
    trv = self.real_trvs.get(entity_id)
    if trv is None:
        _LOGGER.debug(
            "better_thermostat %s: TRV %s is no longer tracked, skipping",
            self.device_name,
            entity_id,
        )
        return
    if handovers is None:
        handovers = trv.handovers
    elif _crossed_handover(trv, handovers):
        return await _read_held_state_instead(
            self, entity_id, trv, _org_trv_state, mode_settled, request_cycle
        )
    # A device seen holding the mode last sent to it has taken that write, so
    # it leaving the mode again is a new divergence: the write that answers it
    # is no repeat of a write the device did not take.
    if new_state.state == trv.last_hvac_mode_sent:
        trv.last_hvac_mode_sent = None
    # The offered mode list changes at runtime on devices whose
    # heating/cooling changeover is driven centrally, so every mode is judged
    # against the list reported with it rather than the startup snapshot: a
    # state remapped against another list decodes into a mode of a device
    # that no longer exists, and the entity mode that follows from it is
    # emitted before any later cache update could correct it.
    #
    # The device's range is read before the report is told apart from BT's
    # own writes: the report that follows BT switching the device on is the
    # one that carries the range it heats in. It is read from the event's own
    # report and decoded against that report's modes, because the registry
    # may already hold a later report in a mode whose range does not count.
    # A changed range bounds the room's heating range anew and asks for a
    # cycle of its own, which rewrites a setpoint the old range let through.
    # Everything after it reads the registry, so the cache then takes the
    # registry's list.
    # A released device is the user's, so its reports leave the room's
    # settings alone; its range is read once it is taken back.
    adopt_reported_hvac_modes(trv, new_state.attributes.get("hvac_modes"))
    _heating_range_before = trv.heating_range
    _range_changed = not device_released(self, entity_id) and _adopt_reported_range(
        self, entity_id, trv, new_state
    )
    adopt_reported_hvac_modes(trv, _org_trv_state.attributes.get("hvac_modes"))
    # The room is bounded by the heating range kept for the TRV, which a
    # quirk's higher floor can move while the TRV's own range stays, so a
    # moved or first heating range bounds the room anew. A room whose bounds
    # or target move with it asks for a cycle as a moved TRV range does.
    if _range_changed or trv.heating_range != _heating_range_before:
        _room_before = (
            self.bt_min_temp,
            self.bt_max_temp,
            self.heat_target_temperature,
        )
        # A target the new range moves is the range's doing, and traces
        # back to this report.
        with change_cause(
            self,
            ChangeCause.RANGE,
            origin=_report_origin(self, report_context or event.context),
            entity_id=entity_id,
        ):
            self._refresh_heating_range()
        _range_changed = _range_changed or _room_before != (
            self.bt_min_temp,
            self.bt_max_temp,
            self.heat_target_temperature,
        )
    # A report the end of a cycle reads was noted when it arrived.
    if prior_hvac_mode is None and not device_released(self, entity_id):
        _note_wake_up(self, trv, entity_id, old_state, new_state)
    # The state Home Assistant holds is the device's newest report, so a
    # COOL there follows any withdrawn mode on record.
    end_withdrawn_mode_on_cool_report(self, entity_id, _org_trv_state)
    if is_own_context(self, event.context) and _reports_only_own_writes(
        self, trv, entity_id, old_state, new_state
    ):
        # A write the device first held one step lower can still arrive in
        # full, and a device holding it holds its published maximum.
        # A setpoint a confirmed write replaced, reported again, leaves the
        # device away from the command, so the cycle writes the command back.
        _holds_superseded = False
        if not cooling_owns_dual_role_report(self, entity_id, _org_trv_state.state):
            _echoed_setpoint = read_setpoint_celsius(
                self, new_state, TRV_SETPOINT_KEYS, "trigger_trv_change()"
            )
            if _echoed_setpoint is not None:
                trv.lift_setpoint_ceiling(_echoed_setpoint)
                _holds_superseded = trv.holds_superseded_setpoint(
                    _echoed_setpoint,
                    setpoint_echo_window(
                        normalize_step(
                            trv.target_temp_step or self.bt_target_temperature_step
                        )
                    ),
                    self.clock.monotonic(),
                )
        _note_copied_report(self, trv, entity_id, new_state)
        _take_temperature_of_own_report(self, trv, entity_id, _org_trv_state)
        if (_range_changed or _holds_superseded) and request_cycle:
            self.async_write_ha_state()
            request_control_cycle(self)
        return

    if trv_report_is_unreadable(self, entity_id, _org_trv_state):
        # The device is gone; its last internal temperature must not
        # keep feeding SENSOR_FALLBACK and the ladder as if it were live.
        if trv.current_temperature is not None:
            _LOGGER.debug(
                "better_thermostat %s: TRV %s became %s; invalidating its "
                "internal temperature",
                self.device_name,
                entity_id,
                _org_trv_state.state,
            )
            trv.current_temperature = None
        trv.internal_temperature_held_back = None
        # The next valid reading is the first live data after the
        # outage and must not be dropped by the debounce below.
        trv.accept_next_internal_temperature = True
        # Reachability/fail-soft state must re-evaluate now; otherwise it
        # stays stale until the next unrelated event.
        self.async_write_ha_state()
        request_control_cycle(self, origin=event.context)
        return

    advanced = trv.advanced
    # A missing flag counts as unlocked, and it can be missing: nothing
    # backfills the key, so an entry that has not been through the options flow
    # carries none, and an older one may hold a string. The config flow, the
    # child lock switch and both guards below read the flag the same way.
    child_lock = advanced_flag(advanced, CONF_CHILD_LOCK)

    _new_current_temperature = attr_to_celsius(
        self, _org_trv_state, "current_temperature", None, "TRV_current_temp"
    )
    # Only a report that carries no readable internal temperature invalidates
    # the stored one; a marker value such as AVM's 126.5 / 127 °C is ignored
    # below and leaves the stored reading in place.
    _reports_no_temperature = _new_current_temperature is None
    # SENSOR_FALLBACK counts a stored reading only while the TRV's report
    # confirms it. A report that turns a plausible reading into a marker
    # value takes the TRV out of the mean, and one that turns a marker value
    # back into a plausible reading puts it back, so either moves the room
    # temperature the control law reads while the stored value stays.
    _previous_temperature = attr_to_celsius(
        self, old_state, "current_temperature", None, "TRV_previous_temp"
    )
    if (
        self.kernel_state.control_mode.mode == ControlMode.SENSOR_FALLBACK
        and trv.current_temperature is not None
        and _new_current_temperature is not None
        and _previous_temperature is not None
        and is_plausible_trv_temperature(self, entity_id, _new_current_temperature)
        != is_plausible_trv_temperature(self, entity_id, _previous_temperature)
    ):
        _main_change = True
    if _new_current_temperature is not None and not is_plausible_trv_temperature(
        self, entity_id, _new_current_temperature
    ):
        _LOGGER.warning(
            "better_thermostat %s: TRV %s reports implausible current_temperature "
            "%s; ignoring",
            self.device_name,
            entity_id,
            _new_current_temperature,
        )
        _new_current_temperature = None

    # Both the interval and the stamp it is measured against belong to
    # the device this event came from, so a duty-cycle limit on one valve does
    # not hold back the internal temperature of the other valves in the room.
    _time_diff = _internal_temperature_interval(trv)
    if (
        _new_current_temperature is not None
        and _note_reported_temperature(trv, _new_current_temperature)
        and diverging_offset(self, trv) is not None
    ):
        # The offset was held back until a reading followed it.
        _main_change = True
    _last_internal_change = trv.last_internal_sensor_change
    if _reports_no_temperature:
        trv.internal_temperature_held_back = None
        # A report without an internal temperature leaves no live value to
        # keep: the stored one would otherwise feed SENSOR_FALLBACK and the
        # ladder for as long as the device keeps reporting without it.
        if trv.current_temperature is not None:
            _LOGGER.debug(
                "better_thermostat %s: TRV %s reports no internal "
                "temperature; invalidating %s",
                self.device_name,
                entity_id,
                trv.current_temperature,
            )
            trv.current_temperature = None
            # The next valid reading is the first live data after the gap
            # and must not be dropped by the debounce below.
            trv.accept_next_internal_temperature = True
            _main_change = True
    elif (
        _new_current_temperature is not None
        and trv.current_temperature != _new_current_temperature
        and (
            trv.consume_accept_next_internal_temperature()
            or _last_internal_change is None
            or (dt_util.now() - _last_internal_change).total_seconds() > _time_diff
            or (
                trv.calibration_received is False
                and trv.calibration is CalibrationOutput.LOCAL_BASED
            )
        )
    ):
        _old_temperature = trv.current_temperature
        _store_reported_temperature(trv, _new_current_temperature)
        _LOGGER.debug(
            "better_thermostat %s: TRV %s sends new internal temperature from %s to %s",
            self.device_name,
            entity_id,
            _old_temperature,
            _new_current_temperature,
        )
        _main_change = True

        # async def in controlling? (left as note)
        if trv.calibration_received is False:
            trv.calibration_received = True
            _LOGGER.debug(
                "better_thermostat %s: calibration accepted by TRV %s",
                self.device_name,
                entity_id,
            )
            _main_change = False
            if trv.calibration is CalibrationOutput.LOCAL_BASED:
                trv.last_calibration = await get_calibration_offset(self, entity_id)
                if _crossed_handover(trv, handovers):
                    return await _read_held_state_instead(
                        self,
                        entity_id,
                        trv,
                        self.hass.states.get(entity_id),
                        mode_settled,
                        request_cycle,
                    )

        # Under SENSOR_FALLBACK the TRV readings are the room temperature,
        # so a new one is controlled on even when it confirms an offset write.
        if self.kernel_state.control_mode.mode == ControlMode.SENSOR_FALLBACK:
            _main_change = True
    elif (
        _new_current_temperature is not None
        and trv.current_temperature != _new_current_temperature
        and _last_internal_change is not None
    ):
        # Turned away by the debounce alone: the reading is read again once
        # the interval is over.
        _read_internal_temperature_later(self, trv, entity_id, _time_diff)

    if self.ignore_states:
        _hold_report(
            self,
            trv,
            old_state,
            new_state,
            copied=_note_copied_report(self, trv, entity_id, new_state),
            held_state=held_state,
        )
        if _main_change or _range_changed:
            trv.temperature_moved_while_held = True
        return

    mapped_state = convert_inbound_states(self, entity_id, _org_trv_state)

    # Always cache the reported hvac_action and valve position so both stay
    # current
    hvac_action_attr = _org_trv_state.attributes.get("hvac_action")
    if hvac_action_attr is None:
        hvac_action_attr = _org_trv_state.attributes.get("action")
    if hvac_action_attr is not None:
        value = parse_hvac_action(hvac_action_attr)
        prev = trv.hvac_action
        trv.hvac_action = value
        if prev != value:
            _main_change = True
            _LOGGER.debug(
                "better_thermostat %s: TRV %s hvac_action changed: %s -> %s",
                self.device_name,
                entity_id,
                prev,
                value,
            )

    val_pos = _org_trv_state.attributes.get("valve_position")
    if val_pos is not None:
        trv.valve_position = convert_to_float(
            str(val_pos), self.device_name, "trv_event"
        )
        trv.valve_report_answered = False

    if device_released(self, entity_id):
        # The user drives the device. Its mode is cached as it reports it, so
        # that once the device is taken back its next report reads as no
        # change rather than as a press, and nothing it reports becomes the
        # room's mode or target.
        trv.hvac_mode = _org_trv_state.state
        self.async_write_ha_state()
        return

    if trv.uses_valve_only_control:
        # Keep device telemetry, but its thermostat is not the room's input.
        trv.hvac_mode = _org_trv_state.state
        self.async_write_ha_state()
        if request_cycle and (_main_change or _range_changed):
            request_control_cycle(self, origin=event.context)
        return

    _was_off = (
        prior_hvac_mode if prior_hvac_mode is not None else trv.hvac_mode
    ) == HVACMode.OFF
    if mapped_state in (HVACMode.OFF, HVACMode.HEAT) and not mode_settled:
        if trv.hvac_mode != _org_trv_state.state and not child_lock:
            _old = trv.hvac_mode
            _LOGGER.debug(
                "better_thermostat %s: TRV %s decoded TRV mode changed from %s to %s - converted %s",
                self.device_name,
                entity_id,
                _old,
                _org_trv_state.state,
                new_state.state,
            )
            trv.hvac_mode = _org_trv_state.state
            _main_change = True
            # A mode the room took back before the device applied it is
            # Better Thermostat's own command landing late, not a press, for
            # as long as a device is given to apply a command.
            _withdrawn_command_landed = False
            _withdrawn = trv.withdrawn_hvac_mode
            if _withdrawn is not None:
                _withdrawn_still_pending = self.clock.monotonic() < _withdrawn.until
                _withdrawn_command_landed = _withdrawn_still_pending and (
                    _withdrawn.mode == _org_trv_state.state
                )
                if _withdrawn_command_landed or not _withdrawn_still_pending:
                    trv.withdrawn_hvac_mode = None
            if (
                not child_lock
                and not _withdrawn_command_landed
                and trv.system_mode_received is True
                and trv.last_hvac_mode != _org_trv_state.state
                and (mapped_state != HVACMode.OFF or group_all_members_off(self))
            ):
                # The decoded mode is the room's intent, which the service
                # paths store the same way; get_hvac_bt_mode() publishes it as
                # HEAT_COOL in a room with a cooler.
                with change_cause(
                    self,
                    ChangeCause.TRV,
                    origin=_report_origin(self, report_context or event.context),
                    device_report=True,
                    entity_id=entity_id,
                ):
                    self.bt_hvac_mode = room_mode_intent(HVACMode(mapped_state))

    if (
        child_lock
        and not mode_settled
        and new_state.state != old_state.state
        and _org_trv_state.state != trv.last_hvac_mode
    ):
        # A mode switched at a locked device is not adopted, whichever mode it
        # is, and the cycle requested for it drives the device back to the
        # mode Better Thermostat last sent it.
        _main_change = True

    # The previous state only answers whether the TRV was publishing a setpoint
    # at all, so it is read without clamping or echo detection.
    _old_heating_setpoint = read_setpoint_celsius(
        self, old_state, TRV_SETPOINT_KEYS, "trigger_trv_change()"
    )
    # Compare only against values BT itself wrote to this device: the last
    # command, the setpoint the device last confirmed, the writes since,
    # which a device may still hold against a later write it did not take,
    # and for a while after a confirmation the setpoints it replaced, which a
    # device may still report from before it took the write.
    # The room target is not one of them: the device holds it rounded onto
    # its own grid, and a knob turned one step toward an off-grid target
    # lands closer to the target than a step.
    # ``_old_heating_setpoint`` is the TRV's previously published state and is
    # not necessarily a BT-written value, so it does not belong in the
    # echo-suppression set.
    _step = normalize_step(trv.target_temp_step or self.bt_target_temperature_step)
    # A device that carries both the heating and the cooling role reports one
    # setpoint for two targets, so the set of values BT itself wrote holds what
    # either channel wrote: the cooling channel's own write is no more a user
    # press than the heating channel's is.
    _cooling_owns = cooling_owns_dual_role_report(self, entity_id, _org_trv_state.state)
    _is_no_off_device = advanced_flag(advanced, CONF_NO_OFF_SYSTEM_MODE)
    target_offset = target_offset_of(self)
    if entity_id == dual_role_entity_id(self):
        _known_values = (
            trv.commanded_setpoint,
            trv.confirmed_setpoint,
            *trv.echo_setpoint_values(),
            *trv.superseded_setpoint_values(self.clock.monotonic()),
            *cooling_writes_as_held(self, _org_trv_state),
        )
    else:
        _known_values = (
            trv.commanded_setpoint,
            trv.confirmed_setpoint,
            *trv.echo_setpoint_values(),
            *trv.superseded_setpoint_values(self.clock.monotonic()),
        )
    _setpoint = resolve_inbound_setpoint(
        self,
        new_state,
        keys=TRV_SETPOINT_KEYS,
        known_values=_known_values,
        step=_step,
        log_source="trigger_trv_change()",
        # A report the cooling channel owns is bounded by the cooling range.
        cooling=_cooling_owns,
        echo_offset=(0.0 if _cooling_owns else target_offset),
    )
    # The echo comparison shifts the minimum by the offset and can land on a
    # write; a no-off device at its minimum is only an echo of a write of that
    # exact value. The minimum is BT's, which can lie inward of the device's
    # own, so the report is matched as the no-off branch below matches it.
    if (
        target_offset
        and not _cooling_owns
        and _setpoint is not None
        and _setpoint.is_echo
        and mode_settled
        and _is_no_off_device
        and not child_lock
        and setpoint_at_minimum(
            _setpoint.raw,
            trv.min_temp,
            step=trv.target_temp_step,
            whole_degrees=published_in_whole_fahrenheit(
                new_state, self.hass.config.units.temperature_unit
            ),
        )
    ):
        _setpoint = _setpoint._replace(
            is_echo=any(
                isinstance(known, (int, float))
                and abs(_setpoint.raw - known) < setpoint_echo_window(_step)
                for known in _known_values
            )
        )
    # Only the reported value counts here: a turn beyond BT's range that the
    # clamp brings onto a neighbour's write is still a turn.
    if (
        _setpoint is not None
        and not earlier_turn
        and not trv_report_is_unreadable(self, entity_id, new_state)
        and _note_copied_setpoint(self, trv, entity_id, _setpoint.raw)
        and not _setpoint.is_echo
    ):
        _setpoint = _setpoint._replace(is_echo=True)
    if _setpoint is not None and not _cooling_owns:
        trv.lift_setpoint_ceiling(_setpoint.raw)
        # A device that took a write of its published maximum and holds one
        # step less reports the write as it took it, not a press at the knob.
        _written_maximum = trv.commanded_setpoint
        if not _setpoint.is_echo and trv.learn_setpoint_ceiling(
            _written_maximum, _setpoint.raw, _step
        ):
            _LOGGER.debug(
                "better_thermostat %s: TRV %s holds %s for its published maximum "
                "%s, writing at most %s from now on",
                self.device_name,
                entity_id,
                _setpoint.raw,
                _written_maximum,
                trv.setpoint_ceiling,
            )
            _setpoint = _setpoint._replace(is_echo=True)
    # An AUTO the mode decoding ignores says nothing about the room, so the
    # setpoint it carries, typically the device's own schedule, is not adopted
    # either. A swapped device decodes AUTO as HEAT and never matches. The
    # setpoint comes from the event's own state, so that state decides, not
    # the registry state, which may already hold a later report.
    _ignored_auto_report = new_state.state == HVACMode.AUTO and mode_remap(
        self, entity_id, new_state.state, True
    ) not in (HVACMode.OFF, HVACMode.HEAT)
    if (
        _setpoint is not None
        and _old_heating_setpoint is not None
        and (self.bt_hvac_mode != HVACMode.OFF or _is_no_off_device)
        and not _ignored_auto_report
    ):
        # The logs name the value the TRV reported; BT's range clamp is shown
        # beside it, so a setpoint BT wrote above its own maximum does not
        # read as capped.
        _reported_setpoint = (
            f"{_setpoint.raw} (clamped to {_setpoint.value})"
            if _setpoint.clamped
            else f"{_setpoint.value}"
        )
        _LOGGER.debug(
            "better_thermostat %s: trigger_trv_change / _old_heating_setpoint: %s - _new_heating_setpoint: %s - commanded_setpoint: %s",
            self.device_name,
            _old_heating_setpoint,
            _reported_setpoint,
            trv.commanded_setpoint,
        )
        # The no_off OFF detection compares against the TRV's minimum, so it
        # uses the reported value, not one the clamp may have raised into the
        # channel's range.
        _raw_heating_setpoint = _setpoint.raw
        _new_heating_setpoint = _setpoint.value
        _is_echo = _setpoint.is_echo
        _accept_user_setpoint = not held_state and accepts_user_setpoint(
            trv, is_echo=_is_echo, child_lock=child_lock, was_off=_was_off
        )
        if _was_off and trv.hvac_mode != HVACMode.OFF and not _is_echo:
            # The report that switches the device on shows the setpoint it
            # held while it was off. That is the device's own value, as it
            # is at startup: the reports after this one carry it as well and
            # are no press either, until a write replaces it.
            trv.remember_setpoint_confirmed(
                _raw_heating_setpoint, trv.confirmed_write_id
            )
        if _accept_user_setpoint and _keep_report_for_return(
            self,
            trv,
            _setpoint,
            cooling=_cooling_owns,
            origin=_report_origin(self, report_context or event.context),
        ):
            _accept_user_setpoint = False
            _main_change = True
            trv.setpoint_kept_for_return = True
        elif _accept_user_setpoint:
            _reported_display_target = (
                _raw_heating_setpoint - target_offset
                if _cooling_owns or trv.commanded_setpoint is None
                else _decode_offset_turn(
                    self, _raw_heating_setpoint, trv.commanded_setpoint
                )
            )
            _bounded_heating_setpoint = (
                self._bound_target_to_range(_reported_display_target)
                if target_offset and not _cooling_owns
                else _new_heating_setpoint
            )
            if (
                _setpoint.clamped
                if _cooling_owns or not target_offset
                else _bounded_heating_setpoint != _reported_display_target
            ):
                _LOGGER.warning(
                    "better_thermostat %s: New TRV %s setpoint outside of range, overwriting it",
                    self.device_name,
                    entity_id,
                )
            with change_cause(
                self,
                ChangeCause.COOLER if _cooling_owns else ChangeCause.TRV,
                origin=_report_origin(self, report_context or event.context),
                device_report=True,
                entity_id=entity_id,
            ):
                if _cooling_owns:
                    # The device is running as the cooler, so a press on its own
                    # remote names a cooling setpoint. It is filed under the
                    # cooling channel with the same bound the cooler handler
                    # applies: the value is raised to clear the heating target
                    # rather than pulling that target down.
                    _adopted_cooling_setpoint = self._clamp_inbound_cool_target(
                        _new_heating_setpoint
                    )
                    if _adopted_cooling_setpoint != _new_heating_setpoint:
                        _LOGGER.info(
                            "better_thermostat %s: TRV %s reported setpoint %.2f does "
                            "not clear the heating target %.2f, keeping %.2f",
                            self.device_name,
                            entity_id,
                            _new_heating_setpoint,
                            self.heat_target_temperature,
                            _adopted_cooling_setpoint,
                        )
                    _LOGGER.debug(
                        "better_thermostat %s: TRV %s decoded cooling target changed "
                        "from %s to %s",
                        self.device_name,
                        entity_id,
                        self.cool_target_temperature,
                        _adopted_cooling_setpoint,
                    )
                    _heating_target_before = self.heat_target_temperature
                    self.cool_target_temperature = _adopted_cooling_setpoint
                    # The turn takes the place of the cooling channel's last write
                    # as what the device holds, so the cycle compares the cooling
                    # target with the turn rather than with a write the device no
                    # longer holds. The turn was not sent, so it carries no send
                    # time for the resend throttle, and the device has not settled
                    # on any write since.
                    _cooler_sent = cooler_send_cache(self)
                    _cooler_sent["temperature"] = SentCommand(
                        _raw_heating_setpoint, None
                    )
                    _cooler_sent.pop("temperature_settled", None)
                    trv.drop_superseded_setpoints()
                    # Residual tie-break only, the counterpart of the one below.
                    self._enforce_heat_below_cool()
                    # A turn at the device is a manual target like one set through
                    # the entity: it leaves a preset it does not match.
                    self._record_manual_targets(
                        heating=self.heat_target_temperature != _heating_target_before,
                        cooling=True,
                    )
                else:
                    # What the TRV reports speaks for the heating channel alone: a
                    # value that would cross the cooling target is lowered below
                    # it, so a knob turn on a radiator valve cannot move the
                    # cooler's target.
                    _adopted_heating_setpoint = self._clamp_inbound_heat_target(
                        _bounded_heating_setpoint
                    )
                    if _adopted_heating_setpoint != _bounded_heating_setpoint:
                        # A user turning the knob up step by step would collect one
                        # warning per press, so yielding to the cooling target is an
                        # INFO: the range clamp above and the ordering fallback below
                        # own the WARNING level.
                        _LOGGER.info(
                            "better_thermostat %s: TRV %s reported setpoint %.2f does not "
                            "clear the cooling target %.2f, keeping %.2f",
                            self.device_name,
                            entity_id,
                            _raw_heating_setpoint,
                            self.cool_target_temperature,
                            _adopted_heating_setpoint,
                        )
                    _LOGGER.debug(
                        "better_thermostat %s: TRV %s decoded TRV target temp changed from %s to %s",
                        self.device_name,
                        entity_id,
                        self.heat_target_temperature,
                        _adopted_heating_setpoint,
                    )
                    self.heat_target_temperature = _adopted_heating_setpoint
                    trv.remember_setpoint_adopted(_raw_heating_setpoint)
                    # The clamp leaves the cooling target alone, so this only settles
                    # the degenerate case where no heating value below the cooling
                    # target exists inside the range: at a cooling target within one
                    # step of bt_min_temp it lifts that target by one step, and a
                    # range the children narrowed above a target already in place is
                    # what moves it further — that move is what brings it back inside
                    # the range.
                    self._enforce_cool_above_heat()
                    # A turn at the device is a manual target like one set through
                    # the entity: it leaves a preset it does not match, and in
                    # PRESET_NONE it is recorded as the manual temperature.
                    self._record_manual_targets(heating=True, cooling=False)

            _main_change = True
        elif (
            child_lock
            and not _is_echo
            and abs(_raw_heating_setpoint - _old_heating_setpoint)
            >= setpoint_echo_window(_step)
        ):
            # A turn at a locked device is not adopted, and the cycle requested
            # for it writes the room's setpoint back over it.
            _LOGGER.debug(
                "better_thermostat %s: TRV %s is child-locked, turning its "
                "setpoint %s back",
                self.device_name,
                entity_id,
                _new_heating_setpoint,
            )
            _main_change = True
        elif _new_heating_setpoint != _old_heating_setpoint:
            # A setpoint change arrived from the TRV but was not adopted as user
            # intent. Record which guard suppressed it so intermittent "change
            # ignored" / "device not syncing" reports can be diagnosed from a
            # debug log instead of guesswork.
            _LOGGER.debug(
                "better_thermostat %s: TRV %s setpoint change %s -> %s NOT adopted "
                "(echo=%s child_lock=%s target_temperature_received=%s system_mode_received=%s "
                "hvac_mode=%s ignore_trv_states=%s "
                "heat_target_temperature=%s commanded_setpoint=%s pending_setpoints=%s step=%s)",
                self.device_name,
                entity_id,
                _old_heating_setpoint,
                _reported_setpoint,
                _is_echo,
                child_lock,
                trv.target_temperature_received,
                trv.system_mode_received,
                trv.hvac_mode,
                trv.ignore_trv_states,
                self.heat_target_temperature,
                trv.commanded_setpoint,
                trv.echo_setpoint_values(),
                _step,
            )
            # A setpoint the device held before a confirmed write, reported
            # again, leaves the device away from the command: the cycle
            # requested for it writes the command back as soon as the
            # channel's write budget allows.
            if _is_echo and trv.holds_superseded_setpoint(
                _raw_heating_setpoint,
                setpoint_echo_window(_step),
                self.clock.monotonic(),
            ):
                _main_change = True

        if _is_no_off_device and _accept_user_setpoint:
            # The setpoint of a device without an off mode carries the room's
            # mode, so a report is a control change only where it moves it.
            # Only a press the room adopts speaks for that mode: BT parks the
            # device at its minimum itself while it calls for no heat or a
            # contact is open, and that value coming back is BT's own write,
            # just as a turn at a locked device or one BT ignores is no word
            # from the user. A turn while a contact is open switches the room
            # all the same; the contact keeps the heating suppressed until it
            # closes.
            _room_before = (self.bt_hvac_mode, self.cool_target_temperature)
            with change_cause(
                self,
                ChangeCause.TRV,
                origin=_report_origin(self, report_context or event.context),
                device_report=True,
                entity_id=entity_id,
            ):
                if setpoint_at_minimum(
                    _raw_heating_setpoint,
                    trv.min_temp,
                    step=trv.target_temp_step,
                    whole_degrees=published_in_whole_fahrenheit(
                        new_state, self.hass.config.units.temperature_unit
                    ),
                ):
                    # Only when the whole group agrees, so a single no_off valve
                    # dropping to min_temp cannot switch the room off.
                    if group_all_members_off(self):
                        # A room already off for another reason, such as the
                        # user switching it off, stays off for that reason.
                        _off_from_reported_minimum = (
                            self.off_from_reported_minimum
                            if self.bt_hvac_mode == HVACMode.OFF
                            else _raw_heating_setpoint
                        )
                        if self.bt_hvac_mode != HVACMode.OFF:
                            _LOGGER.debug(
                                "better_thermostat %s: TRV %s reported min_temp %s on a "
                                "no_off_system_mode device -> interpreting as heating OFF",
                                self.device_name,
                                entity_id,
                                _new_heating_setpoint,
                            )
                        self.bt_hvac_mode = HVACMode.OFF
                        self.off_from_reported_minimum = _off_from_reported_minimum
                else:
                    self.bt_hvac_mode = HVACMode.HEAT
                    # Leaving OFF is what puts a group with a cooler into HEAT_COOL,
                    # so this is the first moment the ordering of the two targets is
                    # checked at all: a setpoint adopted while the group was still
                    # off has not passed that check yet.
                    self._enforce_cool_above_heat()
            if (self.bt_hvac_mode, self.cool_target_temperature) != _room_before:
                _main_change = True

    if (_main_change is True or _range_changed) and request_cycle:
        self.async_write_ha_state()
        # The cycle answers the move, which under BT's own context is the
        # device's and names no cause.
        return request_control_cycle(
            self, origin=_report_origin(self, report_context or event.context)
        )

    self.async_write_ha_state()
    return


async def _read_held_state_instead(
    self: BetterThermostat,
    entity_id: str,
    trv: Trv,
    state: State | None,
    mode_settled: bool,
    request_cycle: bool,
) -> None:
    """Read the state Home Assistant holds in place of a report that crossed a handover."""
    _LOGGER.debug(
        "better_thermostat %s: TRV %s was released or taken back while its "
        "report was on its way; reading its current state instead",
        self.device_name,
        entity_id,
    )
    await trigger_trv_change(
        self,
        _report_of_held_state(entity_id, state),
        mode_settled=mode_settled,
        request_cycle=request_cycle,
        handovers=trv.handovers,
        held_state=True,
    )


def convert_inbound_states(
    self: BetterThermostat, entity_id: str, state: State
) -> str | None:
    """Convert HVAC mode in a thermostat state from Home Assistant.

    Parameters
    ----------
    self :
        self instance of better_thermostat
    entity_id :
        entity id of the TRV whose state is being converted
    state : State
        Inbound thermostat state, which will be modified

    Returns
    -------
    Modified state
    """

    if state.attributes is None or state.state is None:
        raise TypeError("convert_inbound_states() received None state, cannot convert")

    remapped_state = mode_remap(self, entity_id, state.state, True)

    if remapped_state not in (HVACMode.OFF, HVACMode.HEAT):
        return None
    return remapped_state


def convert_outbound_states(
    self: BetterThermostat, entity_id: str, hvac_mode: HVACMode | str | None
) -> OutboundTrvPayload | None:
    """Convert outbound states for TRV control.

    Returns the payload for setting the TRV state.
    """
    _new_local_calibration = None
    _new_heating_setpoint = None
    advanced = self.real_trvs[entity_id].advanced

    try:
        _calibration_output = configured_calibration_output(advanced)
        _calibration_mode = configured_calibration_mode(advanced)

        if defers_to_bound_sensor(self.hass, entity_id):
            # The TRV controls the room on the sensor bound to it, so any
            # calibration would work against its own control.
            _new_heating_setpoint = regulation_target(self)

        elif _calibration_output == CalibrationOutput.LOCAL_BASED:
            _new_local_calibration = calculate_calibration_local(self, entity_id)
            _new_heating_setpoint = regulation_target(self)

        elif _calibration_output in (
            CalibrationOutput.TARGET_TEMP_BASED,
            CalibrationOutput.DIRECT_VALVE_BASED,
        ):
            if _calibration_mode == CalibrationMode.NO_CALIBRATION:
                _new_heating_setpoint = regulation_target(self)
            else:
                _new_heating_setpoint = calculate_calibration_setpoint(self, entity_id)
            _new_local_calibration = None

        else:
            # Fallback: do not apply local calibration, only set the target
            # temperature.
            _LOGGER.warning(
                "better_thermostat %s: no known calibration type in device "
                "config (%s), talking to the TRV using fallback mode",
                self.device_name,
                advanced.get(CONF_CALIBRATION),
            )
            _new_heating_setpoint = regulation_target(self)
            _new_local_calibration = None

        # System mode handling - applies to ALL calibration modes including fallback
        _system_modes = self.real_trvs[entity_id].hvac_modes
        _has_system_mode = _system_modes is not None

        # Normalize without forcing to str to avoid values like "HVACMode.HEAT"
        _orig_mode = hvac_mode
        # No mode leaves the device's mode untouched, which is what the
        # remap answers for a mode the device does not offer as well.
        hvac_mode = (
            None if hvac_mode is None else mode_remap(self, entity_id, hvac_mode, False)
        )
        _LOGGER.debug(
            "better_thermostat %s: convert_outbound_states(%s) system_mode in=%s out=%s",
            self.device_name,
            entity_id,
            _orig_mode,
            hvac_mode,
        )

        if not _has_system_mode:
            _LOGGER.debug(
                "better_thermostat %s: device config expects no system mode, while the device has one. Device system mode will be ignored",
                self.device_name,
            )
            if hvac_mode == HVACMode.OFF:
                _new_heating_setpoint = self.real_trvs[entity_id].min_temp
            hvac_mode = None
            _LOGGER.debug(
                "better_thermostat %s: convert_outbound_states(%s) suppressing system_mode for no-off device",
                self.device_name,
                entity_id,
            )
        # The cache holds the device's own spelling, so whether it offers OFF is
        # decided on the normalized list, like every other capability check.
        if hvac_mode == HVACMode.OFF and (
            (
                _system_modes is not None
                and not device_offers_mode(_system_modes, HVACMode.OFF)
            )
            or advanced_flag(advanced, CONF_NO_OFF_SYSTEM_MODE)
        ):
            _min_temp = self.real_trvs[entity_id].min_temp
            if not self.real_trvs[entity_id].uses_valve_only_control:
                _LOGGER.debug(
                    "better_thermostat %s: sending %s°C to the TRV because this device has no system mode off and heater should be off",
                    self.device_name,
                    _min_temp,
                )
            _new_heating_setpoint = _min_temp
            hvac_mode = None

        # Build payload; include calibration only if present
        _payload: OutboundTrvPayload = {
            "temperature": _new_heating_setpoint,
            "local_temperature": self.real_trvs[entity_id].current_temperature,
            "system_mode": hvac_mode,
        }
        if _new_local_calibration is not None:
            _payload["local_temperature_calibration"] = _new_local_calibration
        return _payload
    except Exception as e:
        _LOGGER.exception(
            "better_thermostat %s: exception in convert_outbound_states for %s: %s",
            self.device_name,
            entity_id,
            e,
        )
        return None
