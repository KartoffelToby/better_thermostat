"""Per-TRV domain object.

A :class:`Trv` bundles everything Better Thermostat knows about one
thermostatic radiator valve: static configuration (model,
adapter, quirks), reported device state, and the write-tracking flags
the control loop maintains. The entries of ``real_trvs`` are
instances of this class, accessed via typed attributes.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.core import Context, State

from custom_components.better_thermostat.core.calibrator import CalibratorHealth
from custom_components.better_thermostat.core.offset_limit import OffsetAtLimit
from custom_components.better_thermostat.core.write_log import TrvWriteLog
from custom_components.better_thermostat.model_fixes.model_quirks import (
    quirk_writes_valve,
)
from custom_components.better_thermostat.model_fixes.types import (
    ModelQuirks,
    QuirkScratchpad,
)
from custom_components.better_thermostat.utils.advanced_flags import advanced_flag
from custom_components.better_thermostat.utils.const import (
    CONF_NO_OFF_SYSTEM_MODE,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.entry_schema import TrvAdvanced
from custom_components.better_thermostat.utils.helpers import (
    SETPOINT_MATCH_TOLERANCE,
    configured_calibration_output,
    device_offers_mode,
)

if TYPE_CHECKING:
    from custom_components.better_thermostat.adapters.delegate import (
        ValveMethod,
        WriteOutage,
        WritePath,
    )
    from custom_components.better_thermostat.adapters.types import TrvAdapter
    from custom_components.better_thermostat.utils.calibration.strategies import (
        BalanceCalibrator,
    )
    from custom_components.better_thermostat.utils.telemetry import CalibrationBalance


# A TRV write channel with its own write budget.
type WriteChannel = Literal["setpoint", "offset", "valve", "mode"]

# How many unconfirmed writes one TRV keeps as values a report may echo. The
# confirmed setpoint is held separately and is not counted against this bound,
# which only trims the writes made since it.
ECHO_SETPOINTS_LIMIT = 8

# How long after Better Thermostat switches a TRV on from off the TRV's own
# maximum counts as the setpoint it wakes with rather than as a press. A TRVZB
# under ZHA was seen to move the room target to its maximum 21 s after a window
# closed; 30 s covers that with margin. Any other setpoint is a press as usual.
WAKE_UP_SETPOINT_SECONDS = 30.0

# SwitchBot TRVs under Matter report 26 °C of their own accord after they were
# switched on, seen between 2 and 37 s after it (#3128). For 60 s that value
# counts as the setpoint such a TRV wakes with, like its maximum.
SWITCHBOT_WAKE_UP_SETPOINT = 26.0
SWITCHBOT_WAKE_UP_SECONDS = 60.0

# How far a report may lie from the setpoint a TRV wakes with and still show
# it. Takes in the 79 °F (26.1 °C) a Fahrenheit system shows 26 °C as.
WAKE_UP_SETPOINT_TOLERANCE = 0.15


@dataclass(frozen=True)
class WithdrawnHvacMode:
    """A mode command still on the wire that the room took back.

    Attributes
    ----------
    mode : str
        The mode the command carried, in the device's spelling
    until : float
        Monotonic deadline up to which a report of that mode is the command
        landing late rather than a press at the device
    """

    mode: str
    until: float


@dataclass(frozen=True)
class UnreadReport:
    """What a report held off by a control cycle is read against.

    Attributes
    ----------
    state_before : State | None
        The state the report replaced, ``None`` when the device had none
    hvac_mode_before : str | None
        The mode the device is judged to have held before the report
    held_state : bool
        Whether every report held since is a state read in place of a report
        that crossed a release or a take-back, whose setpoint is no turn
    """

    state_before: State | None
    hvac_mode_before: str | None
    held_state: bool = False


@dataclass(frozen=True)
class BudgetRetry:
    """A follow-up control cycle for a write the write budget deferred.

    Attributes
    ----------
    due_at : float
        Monotonic time the cycle is due at
    task : asyncio.Task[None]
        The task sleeping until then
    origin : Context | None
        The cause of the latest cycle whose write waits for it and that
        answered one; the follow-up cycle answers that cause.
    """

    due_at: float
    task: asyncio.Task[None] = field(repr=False, compare=False)
    origin: Context | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class HeldCeiling:
    """The highest setpoint a device holds below the maximum it publishes.

    Attributes
    ----------
    published : float
        The maximum in °C the device published when it held less
    held : float
        The setpoint in °C the device held instead of that maximum
    """

    published: float
    held: float


@dataclass
class PendingSetpoint:
    """A setpoint on the wire that the device has not confirmed yet.

    The id says when the command went out. Two writes can carry the same
    value, so the value alone cannot tell a re-sent command from the one a
    watchdog is waiting for.
    """

    value: float
    write_id: int


@dataclass(frozen=True)
class SupersededSetpoint:
    """A setpoint the device held before it confirmed a later write.

    A device can report a setpoint it held before a write for a while after
    it confirmed that write, from a packet that was delayed on its way or a
    report it sent before taking the write.

    Attributes
    ----------
    value : float
        The setpoint in °C the device held
    until : float
        Monotonic deadline up to which a report of that value is the device
        repeating what it held rather than a press at the device
    """

    value: float
    until: float


@dataclass(frozen=True)
class TrvCapabilities:
    """What this TRV can do.

    The adapter module declares what its ecosystem supports
    (``CAPABILITIES`` in ``adapters/*``); this descriptor intersects
    that declaration with the discovered entity surface and the model
    quirks. The kernel expresses intent; whoever writes consults the
    capabilities instead of re-deriving them from scattered quirk and
    entity checks.
    """

    supports_offset_write: bool = False
    supports_valve_write: bool = False
    supports_off_mode: bool = True


@dataclass
class Trv:
    """State, adapter, and quirks of a single TRV."""

    entity_id: str

    # -- Static configuration --------------------------------------------
    model: str
    adapter: TrvAdapter
    # The model-quirk module ``load_model_quirks`` imported for the model.
    model_quirks: ModelQuirks
    # Whether the model's quirk says this TRV ignores its calibration offset,
    # answered where the quirks are loaded: the answer may read the entity
    # registry, which this record has no access to.
    calibration_offset_ignored: bool = False
    # Integration that owns the physical thermostat entity.
    integration: str = "unknown"
    # What BT writes to calibrate the TRV; None when the configuration
    # selects no calibration type.
    calibration: CalibrationOutput | None = None
    advanced: TrvAdvanced = field(default_factory=TrvAdvanced)

    # -- Reported device state -------------------------------------------
    valve_position: float | None = None
    valve_position_entity: str | None = None
    valve_position_writable: bool | None = None
    valve_max_opening: float = 100.0
    # Better Thermostat's own ceiling, which startup keeps for a device
    # that publishes none.
    max_temp: float = 30.0
    min_temp: float | None = None
    # The setpoint the device held when Better Thermostat wrote its published
    # maximum, where the device holds one step less. Writes go out at that
    # value for as long as the device publishes the same maximum. ``None``
    # while no such shortfall has been seen or the device held a higher
    # setpoint since.
    held_ceiling: HeldCeiling | None = None
    # The bounds the device last published while it heated, in °C and as
    # published, before any model quirk raises the minimum. The room's heating
    # range reads them for a device that is off or in another mode, where an
    # integration may publish a range the device does not heat in. ``None``
    # until the device has reported heating.
    heating_range: tuple[float | None, float | None] | None = None
    target_temp_step: float | None = None
    current_temperature: float | None = None
    hvac_modes: list[str] | None = None
    hvac_mode: str | None = None
    hvac_action: HVACAction | None = None
    local_temperature_calibration_entity: str | None = None
    min_local_calibration: float = -7
    max_local_calibration: float = 7
    local_calibration_step: float = 0.5

    # -- Lifecycle ---------------------------------------------------------
    # Set for a TRV the thermostat started without because it was unavailable
    # once the startup grace window had closed. Such a TRV has not been read
    # or set up by startup, so it stays out of every control cycle until it
    # reports again and its initialisation has completed.
    awaiting_initialization: bool = False
    # Attempts at initialising such a TRV in which a step failed. The count
    # bounds how long it is kept out before it is driven on defaults the way
    # startup drives a TRV whose step failed.
    failed_initialization_attempts: int = 0
    # When the TRV, and the offset entity whose reset could not be sent with
    # the TRV's remote-sensing sensor, last updated their states as of the
    # attempt that left the TRV awaiting: (entity id, last updated) per
    # entity, None for an entity without a state. Empty unless the last
    # attempt was held back that way, and emptied when the TRV is taken
    # back. The TRV is not tried again while all of them are unchanged.
    initialization_held_back_on: tuple[tuple[str, datetime | None], ...] = ()
    # Stops the listener that looks for the TRV again once that offset
    # entity is available or that sensor changes; None while no such
    # listener runs.
    stop_offset_return_watch: Callable[[], None] | None = None

    # -- Write tracking ----------------------------------------------------
    ignore_trv_states: bool = False
    calibration_received: bool = True
    target_temperature_received: bool = True
    system_mode_received: bool = True
    # One-shot flag: the next live internal reading after an outage must
    # bypass the debounce so it is not dropped as a stale duplicate.
    accept_next_internal_temperature: bool = False
    # When this device's internal temperature was last accepted. The debounce
    # that guards it is a property of the device that reported it, so the
    # stamp belongs to that device: a reading taken from one valve says
    # nothing about how fresh another valve's reading is. ``None`` means no
    # reading has been accepted yet and the next one passes.
    last_internal_sensor_change: datetime | None = None
    # Whether a reading turned away by that debounce is due to be read again
    # once the interval is over.
    internal_reread_pending: bool = False
    commanded_setpoint: float | None = None
    # The setpoint in °C the device last confirmed, its own at startup. A
    # device may report it again at any time, so it stays a value BT itself
    # wrote even once later writes are in flight.
    confirmed_setpoint: float | None = None
    # The command in °C that confirmation answered. A device may confirm a
    # write in another form, such as one step lower, so the confirmation of
    # the current command is told apart from one of a command since replaced
    # by this value, not by ``confirmed_setpoint`` itself.
    confirmed_command: float | None = None
    # The control-path writes since that confirmation, oldest write first. A
    # device that did not take the latest write still reports an earlier one,
    # so every one of them remains a value BT itself wrote.
    # ``trigger_trv_change`` reads a report within the echo window of
    # ``confirmed_setpoint`` or any of these as BT's write coming back rather
    # than as a user press. A knob turned onto one of them before the device
    # confirms is read as an echo as well; that is the price of telling a
    # held write from a press.
    pending_setpoints: list[PendingSetpoint] = field(default_factory=list)
    # The setpoints a confirmation of a write replaced, each with the deadline
    # up to which a report of it is the device repeating what it held before
    # the write. ``trigger_trv_change`` reads such a report as BT's own write
    # coming back; after the deadline the same value is a press again.
    superseded_setpoints: list[SupersededSetpoint] = field(default_factory=list)
    # Monotonic time Better Thermostat switched the device on from ``off``.
    # For a while after it, a setpoint a TRV wakes with is no press.
    # ``None`` when no such switch is on record.
    woken_at: float | None = None
    # The setpoint in °C the device woke with. It counts as a
    # superseded setpoint for as long as the device holds it, however long the
    # write budget defers the write that replaces it.
    wake_up_setpoint: float | None = None
    # The setpoint in °C of the last report a control cycle held off, when it
    # was one a confirmation replaced as the report arrived. It counts as a
    # superseded setpoint until the end of the cycle has read the report,
    # however long the cycle runs.
    held_echo: float | None = None
    # A setpoint in °C the device holds that no press at it put there: one BT
    # wrote to another TRV of the room that a system keeping one setpoint per
    # room copied onto this device, or the one the device held when it was
    # taken back from the user. The device holds it until it reports another
    # setpoint, so each report of it until then is no press, after the other
    # TRV's records have moved on from it and before the room's next control
    # cycle has written over it.
    copied_setpoint: float | None = None
    # How often the TRV was released to the user or taken back, by itself or
    # with the room's devices. A report is read against the count it arrived
    # under: one that crossed a release or a take-back on its way to the
    # handler was sent by a device someone else held.
    handovers: int = 0
    # How often the record of the room temperature sent to the device was
    # dropped. A quirk compares it across its write: a write that outlasted a
    # drop records nothing, so the next room temperature still goes out.
    external_temperature_writes_forgotten: int = 0
    # The id the last setpoint write went out under. Each write's watchdog
    # holds the id of its own write, so the confirmation retires that command
    # and the ones before it, never a write made while the wait ran, and a
    # watchdog whose id is no longer the last one has been superseded.
    last_setpoint_write_id: int = 0
    # Highest monotonic sequence id issued across watched control writes and
    # unwatched echo records, so an echo added while a control watchdog waits
    # outlives that watchdog's confirmation without advancing
    # ``last_setpoint_write_id`` or making the watchdog look superseded.
    last_setpoint_echo_id: int = 0
    # The highest write id a confirmation has already covered. Handing a
    # shared device over releases the heating channel's pending confirmation
    # without stopping its watchdog, so two can run at once and answer out of
    # order; the later command wins whichever answers last.
    confirmed_write_id: int = 0
    # Control-path setpoint writes since the device was last seen holding
    # what Better Thermostat wants or last wrote. Each further write of such
    # a run waits longer than the one before, and a run that reaches its
    # limit is reported as a device error until the device holds the value.
    unapplied_setpoint_writes: int = 0
    # Whether that report is raised: the TRV is listed in the thermostat's
    # errors and carries a repair issue.
    setpoint_unapplied_reported: bool = False
    last_hvac_mode: str | None = None
    # Whether the heating channel wants the device off, whatever the device
    # reports. ``last_hvac_mode`` cannot tell: it also holds the mode the
    # device was read in at startup or after a refused write.
    rested: bool = False
    # The mode the last mode write sent, until the device is seen holding
    # it. Writing that mode again waits for the mode channel's write budget;
    # a different mode, or one the device took and left again, goes out at
    # once.
    last_hvac_mode_sent: str | None = None
    # The mode the last mode write carried and how many writes in a row
    # carried it, whether the device was seen holding it in between or not.
    # A device that keeps leaving the mode it is sent is written it again at
    # a pace that slows with each further write of the run. The run ends
    # when the device is seen holding another mode the room asks for.
    mode_write_run_mode: str | None = None
    mode_write_run: int = 0
    # A mode command still on the wire that the room took back before the
    # device confirmed it. The device already held the mode the room wanted
    # again, so no newer command went out to replace it, and a slow device
    # may still apply it. Its report is Better Thermostat's own command
    # landing late, not a press at the device, until the monotonic deadline
    # it carries: a device gets as long to apply it as the mode watchdog gives
    # any command, and a report after that is the user's again.
    withdrawn_hvac_mode: WithdrawnHvacMode | None = None
    # Set while the device has reported something that a control cycle held
    # the inbound handler off from; ``None`` otherwise. The end of the cycle
    # reads the device's state then, before a later cycle can write over a
    # press nobody has read. It judges that state against the state the first
    # of those held reports replaced, so a device that came back from
    # ``unavailable`` inside the cycle is read as a return, not as a press,
    # and against the mode cached for the device when that state was
    # replaced: the end of the cycle settles the cache before it reads the
    # held report, as the handler judges a report against the cache outside a
    # cycle.
    unread_report: UnreadReport | None = None
    # A held report whose internal temperature was taken while the cycle ran.
    # The value is applied as it arrives, so reading the report again at the
    # end of the cycle finds nothing new; this is what still asks for a cycle.
    temperature_moved_while_held: bool = False
    # The last held report that moved the setpoint of a device that was on,
    # as the state it replaced and the state it carried. A report after it
    # that switches the device off or brings it back from ``unavailable``
    # hides the turn from the state the end of the cycle reads, so the turn
    # is read first.
    held_turn: tuple[State, State] | None = None
    # Whether the current control cycle sent a mode write that switches this
    # TRV on from ``off``. While set, multi-step wake-up setpoint reports
    # during the cycle are judged against off rather than taken as a press.
    switched_on_during_cycle: bool = False
    # ``last_calibration`` is the command the adapter actually put on the
    # wire, after its own clamp to the device's declared offset range;
    # ``last_calibration_requested`` is the value asked for before that
    # clamp. Keeping them apart lets a device resting at a limit it
    # declared be recognised as converged instead of rewritten. Both count
    # in Better Thermostat's convention, also for a device that holds the
    # negated offset.
    last_calibration: float = 0.0
    last_calibration_requested: float | None = None
    # The offset the stored ``current_temperature`` already includes. A
    # device that offsets its reading reports the new offset only with the
    # next temperature, so this stays at the previous offset until that
    # reading arrives. Hybrid calibration uses it instead of
    # ``last_calibration`` while the two differ, so the old reading is not
    # corrected a second time.
    calibration_in_reading: float = 0.0
    # The offset in force when a report last brought a temperature that
    # differed from ``old_state``. A later setpoint-only report keeps this
    # value, so accepting that temperature does not pair it with a newer
    # offset the reading does not include.
    offset_seen_with_reading: float | None = None
    # True from the moment an offset write is dispatched until the adapter
    # returns. A temperature observed in that window still belongs to the
    # offset the stored reading already includes.
    offset_write_in_flight: bool = False
    # UTC time the last offset write was dispatched. A debounce reread
    # updates ``calibration_in_reading`` only from a state delivered after
    # this time, so an older temperature is not paired with a newer offset.
    last_offset_write_at: datetime | None = None
    # The unlimited offset the latest Hybrid split used. A refused or
    # deferred write reuses it so the controller is not advanced again.
    hybrid_unlimited_offset: float | None = None
    # Whether Hybrid has read this TRV's offset, bounds and step. Startup
    # leaves it false when the offset entity is not live yet, and the first
    # control cycle after the entity returns reads them before split
    # control starts.
    offset_metadata_loaded: bool = True
    # The unbroken run of control cycles that found the offset stuck at a
    # limit of the TRV's offset range: asked for and reported at the limit,
    # with the gap between room and reading asking for a correction past it.
    # ``None`` while the latest cycle found it otherwise or followed no
    # offset, and while a cycle runs. A run that lasts long enough is reported
    # until a cycle finds the offset no longer stuck.
    calibration_offset_at_limit: OffsetAtLimit | None = None
    # Whether that report is raised: the TRV carries a repair issue.
    calibration_offset_at_limit_reported: bool = False
    # The target-temperature bound the latest hybrid split could not fit
    # into, or ``None`` when hybrid calibration absorbed the correction or
    # did not run. The control cycle reads it and then clears it.
    hybrid_setpoint_limit: float | None = None
    # The unbroken run of control cycles whose hybrid setpoint lay past the
    # TRV's target range. ``None`` while the latest cycle fitted, and while
    # a cycle runs. A run that lasts long enough is reported until a cycle
    # fits again.
    hybrid_compensation_at_limit: OffsetAtLimit | None = None
    hybrid_compensation_at_limit_reported: bool = False
    # Identity of the offset command currently in flight. Each accepted write
    # takes the next number, and only the watchdog holding that number may
    # release ``calibration_received``.
    calibration_write_generation: int = 0
    last_valve_percent: float | None = None
    last_valve_method: ValveMethod | None = None
    # Monotonic time at which a channel last took a valve position a control
    # cycle wrote; None before the first one did. A refused write leaves it
    # alone.
    last_valve_written_monotonic: float | None = None
    # Valve writes the device refused in a row since a channel last took one.
    # Each further attempt of such a run waits longer than the one before.
    refused_valve_writes: int = 0
    # Whether a close was written since the device last reported its valve
    # position. A report of an open valve is answered with one close; the
    # next close waits for the next report.
    valve_report_answered: bool = False
    # Monotonic time of the last write per write-budget channel, so one
    # channel's write cannot starve another channel's slot. A channel never
    # written to has no entry.
    last_write_monotonic: dict[WriteChannel, float] = field(default_factory=dict)
    # The follow-up control cycle for a budget-deferred write; None when no
    # retry is scheduled.
    budget_retry: BudgetRetry | None = None
    # Whether a follow-up control cycle is already scheduled for this
    # TRV's next reachability-retry window.
    reachability_retry_pending: bool = False
    # Outbound HVAC modes already annunciated as not offered by this
    # device, so the error is logged once per mode instead of per cycle.
    unsupported_modes_logged: set[str] = field(default_factory=set)
    # Helper entities (calibration, valve) already annunciated as disabled
    # in Home Assistant, so the warning is logged once per entity while it
    # stays disabled instead of per lookup or write.
    disabled_siblings_logged: set[str] = field(default_factory=set)
    # Write channels whose last write spent every attempt and still raised,
    # keyed by channel, each with the delegate's record of the outage. The
    # next write on such a channel gets one attempt instead of the retry
    # chain, which runs under the room's control lock, until the outage ends.
    unreachable_write_channels: dict[WritePath, WriteOutage] = field(
        default_factory=dict
    )

    # What was written to the TRV and what it answered; the entity hands in
    # the log it keeps across restarts.
    write_log: TrvWriteLog = field(
        default_factory=TrvWriteLog, repr=False, compare=False
    )

    # -- Calibration results -----------------------------------------------
    calibration_balance: CalibrationBalance | None = None
    # Per-TRV calibrator: the protocol adapter the
    # dispatch observes every cycle and actuates through when ready.
    calibrator: BalanceCalibrator | None = None

    # -- Calibrator annunciation --------------------------------------------
    # Worst health grade the calibrator reported for this TRV, plus the
    # recent commanded percentages the oscillation detector looks at.
    calibrator_health: CalibratorHealth = CalibratorHealth.HEALTHY
    balance_percent_history: deque[float] = field(
        default_factory=lambda: deque(maxlen=10)
    )

    # -- Quirk scratchpad ----------------------------------------------------
    # Model quirks keep their private bookkeeping here (e.g. TRVZB valve
    # bump sequencing) rather than in fields of their own; each key, and the
    # quirk module it belongs to, is named in QuirkScratchpad.
    extra: QuirkScratchpad = field(default_factory=QuirkScratchpad)

    # -- Command listeners ---------------------------------------------------
    # Write watchdogs waiting on this TRV; each is told when a newer command
    # replaces the one it watches.
    command_listeners: set[Callable[[], None]] = field(
        default_factory=set, repr=False, compare=False
    )

    def subscribe_command_moved(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Call ``listener`` whenever a newer command goes out; return the unsubscribe."""
        self.command_listeners.add(listener)
        return lambda: self.command_listeners.discard(listener)

    def announce_command_moved(self) -> None:
        """Tell every waiting watchdog that a newer command went out."""
        for listener in list(self.command_listeners):
            listener()

    @property
    def budget_retry_pending(self) -> bool:
        """Whether a follow-up control cycle is scheduled for a deferred write."""
        return self.budget_retry is not None

    @property
    def report_unread(self) -> bool:
        """Whether a report held off by a control cycle is still to be read."""
        return self.unread_report is not None

    def forget_held_reports(self) -> None:
        """Forget the reports a control cycle held off for its end to read.

        They were sent while the device was the user's, and nothing it held
        then becomes the room's once it is taken back.
        """
        self.unread_report = None
        self.held_echo = None
        self.held_turn = None
        self.temperature_moved_while_held = False
        self.switched_on_during_cycle = False

    def forget_external_temperature_writes(self) -> None:
        """Forget what the quirks last sent the device as the room temperature.

        Another controller may send the device a temperature of its own once
        the device is the user's, so a value sent before says nothing about
        what the device regulates on when it comes back. The next room
        temperature goes out whether or not it moved, and a write still on
        the wire leaves no record of itself.
        """
        self.external_temperature_writes_forgotten += 1
        for key in (
            "_zwa021_external_temperature_last_sent",
            "_zwa021_external_temperature_sent_at",
            "_danfoss_external_sensor_celsius",
            "_danfoss_external_sensor_written_at",
            "_shelly_blu_external_temperature_celsius",
            "_shelly_blu_external_temperature_written_at",
        ):
            self.extra.pop(key, None)

    def forget_valve_write(self) -> None:
        """Forget the valve position last recorded as written.

        A quirk calls this when a position it reported as taken did not
        reach the device after all. With no position on record, the next
        control cycle writes the valve whether or not its target moved.
        """
        self.last_valve_percent = None

    def consume_accept_next_internal_temperature(self) -> bool:
        """Return and clear the one-shot accept-next-internal-temperature flag.

        Returns
        -------
        bool
            ``True`` if the next internal reading should bypass the
            debounce; the flag is reset to ``False`` as a side effect.
        """
        accepted = self.accept_next_internal_temperature
        self.accept_next_internal_temperature = False
        return accepted

    def _next_setpoint_id(self) -> int:
        """Issue the next strictly monotonic id across writes and echoes."""
        next_id = (
            max(
                self.last_setpoint_write_id,
                self.last_setpoint_echo_id,
                self.confirmed_write_id,
            )
            + 1
        )
        self.last_setpoint_echo_id = next_id
        return next_id

    def _append_pending_setpoint(self, value: float, write_id: int) -> None:
        """Append ``(value, write_id)`` to the bounded pending-echo list."""
        self.pending_setpoints = [
            pending for pending in self.pending_setpoints if pending.value != value
        ]
        self.pending_setpoints.append(PendingSetpoint(value, write_id))
        if len(self.pending_setpoints) > ECHO_SETPOINTS_LIMIT:
            del self.pending_setpoints[0]

    def remember_setpoint_written(self, value: float | None) -> int:
        """Add a written setpoint to the values a report may echo.

        ``None`` (no setpoint on record) adds nothing. A value written again
        takes a new id and moves to the end, so the command most recently on
        the wire is the last one a full list gives up. The confirmed setpoint
        is held outside this list and is never evicted.

        Parameters
        ----------
        value : float | None
            the setpoint in °C as it went to the device

        Returns
        -------
        int
            the id this write went out under, or the last one issued when
            there was nothing to remember
        """
        if value is None:
            return self.last_setpoint_write_id
        write_id = self._next_setpoint_id()
        self.last_setpoint_write_id = write_id
        self._append_pending_setpoint(value, write_id)
        self.announce_command_moved()
        return write_id

    def remember_setpoint_echo(self, value: float) -> None:
        """Record a setpoint left on the device as an echo candidate.

        Issues a sequence id strictly greater than any active watchdog's write
        id without advancing ``last_setpoint_write_id``, so the active watchdog
        is neither treated as superseded nor able to retire this echo when it
        confirms; only a subsequent write confirmation retires it.

        Parameters
        ----------
        value : float
            the setpoint in °C that may still arrive in a delayed report
        """
        echo_id = self._next_setpoint_id()
        self._append_pending_setpoint(value, echo_id)

    def echo_setpoint_values(self) -> list[float]:
        """List the setpoints still on the wire, oldest write first.

        Returns
        -------
        list[float]
            the values in °C, without the ids they were written under
        """
        return [pending.value for pending in self.pending_setpoints]

    def superseded_setpoint_values(self, now: float) -> list[float]:
        """List the setpoints a confirmation replaced that may still be reported.

        Parameters
        ----------
        now : float
            the current monotonic time in seconds

        Returns
        -------
        list[float]
            the values in °C whose deadline lies after ``now``, the
            setpoint the device woke with while it still holds it, and the
            one a held report carried until that report is read
        """
        values = [
            superseded.value
            for superseded in self.superseded_setpoints
            if superseded.until > now
        ]
        if self.wake_up_setpoint is not None:
            values.append(self.wake_up_setpoint)
        if self.held_echo is not None:
            values.append(self.held_echo)
        return values

    def note_wake_up_setpoint(
        self, reported: float, maximum: float, now: float, *, switchbot: bool = False
    ) -> None:
        """Record the setpoint a device wakes with.

        That is its maximum, and on a SwitchBot TRV under Matter also
        ``SWITCHBOT_WAKE_UP_SETPOINT``.

        Any other setpoint shows the device past the one it woke with.

        Parameters
        ----------
        reported : float
            the setpoint in °C the device reports
        maximum : float
            the maximum in °C the device publishes
        now : float
            the monotonic time in seconds the report arrived at
        switchbot : bool
            whether the device is a SwitchBot TRV under Matter
        """
        if (
            switchbot
            and abs(reported - SWITCHBOT_WAKE_UP_SETPOINT) <= WAKE_UP_SETPOINT_TOLERANCE
        ):
            window = SWITCHBOT_WAKE_UP_SECONDS
        elif abs(reported - maximum) <= SETPOINT_MATCH_TOLERANCE:
            window = WAKE_UP_SETPOINT_SECONDS
        else:
            self.wake_up_setpoint = None
            return
        waking = self.woken_at is not None and now < self.woken_at + window
        # Past the window, the setpoint the device woke with may still be
        # reported a little off; the record follows what the device reports.
        if waking or self.shows_wake_up_setpoint(reported):
            self.wake_up_setpoint = reported
        else:
            self.wake_up_setpoint = None

    def shows_wake_up_setpoint(self, value: float | None) -> bool:
        """Return whether ``value`` is the setpoint the device woke with.

        Parameters
        ----------
        value : float | None
            the setpoint in °C the device reports, or None when it reports none

        Returns
        -------
        bool
            True when the device holds a setpoint it woke with and ``value``
            is that setpoint
        """
        return (
            value is not None
            and self.wake_up_setpoint is not None
            and abs(value - self.wake_up_setpoint) <= WAKE_UP_SETPOINT_TOLERANCE
        )

    def holds_superseded_setpoint(
        self, value: float, window: float, now: float
    ) -> bool:
        """Return whether ``value`` is a superseded setpoint held in place of the command.

        Parameters
        ----------
        value : float
            the setpoint in °C the device reports
        window : float
            the largest difference in °C that still counts as the same setpoint
        now : float
            the current monotonic time in seconds

        Returns
        -------
        bool
            True when ``value`` matches a setpoint a confirmation replaced
            that may still be reported, and lies a window or more away from
            the command
        """
        if (
            self.commanded_setpoint is None
            or abs(value - self.commanded_setpoint) < window
        ):
            return False
        return any(
            abs(value - superseded) < window
            for superseded in self.superseded_setpoint_values(now)
        )

    def _remember_superseded(
        self, values: list[float | None], kept: float | None, until: float
    ) -> None:
        """Record ``values`` other than ``kept`` as superseded until ``until``."""
        replaced = {
            value
            for value in values
            if value is not None
            and (kept is None or abs(value - kept) > SETPOINT_MATCH_TOLERANCE)
        }
        self.superseded_setpoints = [
            superseded
            for superseded in self.superseded_setpoints
            if superseded.value not in replaced
        ] + [SupersededSetpoint(value, until) for value in sorted(replaced)]
        if len(self.superseded_setpoints) > ECHO_SETPOINTS_LIMIT:
            del self.superseded_setpoints[:-ECHO_SETPOINTS_LIMIT]

    def remember_setpoint_confirmed(
        self,
        value: float | None,
        through_write_id: int = 0,
        *,
        answering: float | None = None,
        superseded_until: float | None = None,
    ) -> None:
        """Record the confirmed command and retire the writes it covers.

        The device holds ``value`` now, so the writes through
        ``through_write_id`` cannot come back. The caller passes the command
        it waited on rather than the current ``commanded_setpoint``, which
        another task may have moved on to. A write made while the wait ran
        carries a higher id and is still on the wire; it stays. Matching on
        the id rather than the value keeps a command that was sent again
        after the awaited one from retiring the writes between them.

        Parameters
        ----------
        value : float | None
            the confirmed setpoint in °C, or ``None`` when the device
            reported none
        through_write_id : int
            retire the writes up to and including this id; the default
            retires nothing, for callers that confirm without having waited.
            A confirmation older than one already recorded is dropped
        answering : float | None
            the command in °C the device answered; ``None`` takes the current
            ``commanded_setpoint``, for callers that confirm what the device
            holds against the command in place
        superseded_until : float | None
            monotonic deadline up to which the setpoint confirmed before and
            the writes this confirmation retires stay values a report may
            echo, for a confirmation of a write the device was seen to take;
            ``None`` keeps none of them
        """
        if through_write_id < self.confirmed_write_id:
            return
        if superseded_until is not None:
            self._remember_superseded(
                [
                    self.confirmed_setpoint,
                    *(
                        pending.value
                        for pending in self.pending_setpoints
                        if pending.write_id <= through_write_id
                    ),
                ],
                value,
                superseded_until,
            )
        self.confirmed_write_id = through_write_id
        self.confirmed_setpoint = value
        self.confirmed_command = (
            self.commanded_setpoint if answering is None else answering
        )
        self.pending_setpoints = [
            pending
            for pending in self.pending_setpoints
            if pending.write_id > through_write_id
        ]

    def remember_setpoint_adopted(self, value: float) -> None:
        """Record a setpoint turned at the device as the one it holds.

        The turn takes the place of the command BT last saw confirmed, so a
        later turn back to that command reads as the user's again instead of
        as BT's write coming back. A press reported after a confirmation also
        shows the device past what it held before that confirmation, so the
        superseded setpoints are dropped and a turn back to one of them is a
        press as well. The writes still on the wire are not retired: the
        device has not answered them, and one may still land.

        Parameters
        ----------
        value : float
            the setpoint in °C as the device reported it
        """
        self.drop_superseded_setpoints()
        self.remember_setpoint_held(value)

    def drop_superseded_setpoints(self) -> None:
        """Forget the setpoints confirmations replaced.

        A press shows the device past what it held before the last
        confirmation, so a later report of one of those setpoints is a press
        as well.
        """
        self.superseded_setpoints = []
        self.wake_up_setpoint = None
        self.held_echo = None

    def remember_setpoint_held(self, value: float) -> None:
        """Record a setpoint the device holds as the one BT wants it to hold.

        However the value got onto the device, once BT would write it there
        itself it is BT's own: the device reporting it again is no press.
        The writes still on the wire are not retired.

        Parameters
        ----------
        value : float
            the setpoint in °C the device holds
        """
        self.commanded_setpoint = value
        self.remember_setpoint_confirmed(value, self.confirmed_write_id)

    @property
    def setpoint_ceiling(self) -> float:
        """Return the highest setpoint in °C a write to the device carries.

        That is the published maximum, or the setpoint the device held in its
        place while it still publishes that maximum.
        """
        ceiling = self.held_ceiling
        if ceiling is None or ceiling.published != self.max_temp:
            return self.max_temp
        return ceiling.held

    def learn_setpoint_ceiling(
        self, written: float | None, held: float, step: float
    ) -> bool:
        """Record a device holding one step less than its published maximum.

        A device can publish a maximum it does not hold: it acknowledges a
        write of that maximum, then reports and holds the setpoint one step
        below it. That report is the write as the device took it, so it
        becomes the setpoint Better Thermostat holds the device to and the
        ceiling of every later write, which then goes out at the value the
        device holds.

        Parameters
        ----------
        written : float | None
            the setpoint in °C Better Thermostat wrote, or ``None`` when it
            has written none
        held : float
            the setpoint in °C the device reports holding
        step : float
            the device's setpoint step in °C

        Returns
        -------
        bool
            True when the write was the published maximum and the device
            holds up to one step less, which is then recorded
        """
        if written is None or abs(written - self.max_temp) > SETPOINT_MATCH_TOLERANCE:
            return False
        shortfall = self.max_temp - held
        if not SETPOINT_MATCH_TOLERANCE < shortfall <= step + SETPOINT_MATCH_TOLERANCE:
            return False
        self.held_ceiling = HeldCeiling(published=self.max_temp, held=held)
        self.remember_setpoint_held(held)
        return True

    def lift_setpoint_ceiling(self, held: float) -> None:
        """Drop the learned ceiling once the device holds a setpoint above it.

        Parameters
        ----------
        held : float
            the setpoint in °C the device reports holding
        """
        if (
            self.held_ceiling is not None
            and held > self.held_ceiling.held + SETPOINT_MATCH_TOLERANCE
        ):
            self.held_ceiling = None

    def capabilities(self) -> TrvCapabilities:
        """Effective capabilities: adapter declaration ∩ discovered surface."""
        quirk_valve = quirk_writes_valve(self.model_quirks)
        offset_entity = self.local_temperature_calibration_entity is not None
        valve_entity = bool(self.valve_position_entity and self.valve_position_writable)

        declared = self.adapter.CAPABILITIES
        # An offset the device ignores is no channel to calibrate through.
        offset_write = (
            declared.offset_write
            and (offset_entity or not declared.offset_needs_entity)
            and not self.calibration_offset_ignored
        )
        valve_write = declared.valve_write and (
            valve_entity or not declared.valve_needs_entity
        )

        # An unreported mode list counts as no-off: BT then sends min temperature
        # instead of an OFF the device may not support. The cached list holds
        # the device's own spelling, so membership is decided on the normalized
        # list, like every other capability check.
        no_off = (
            self.hvac_modes is None
            or not device_offers_mode(self.hvac_modes, HVACMode.OFF)
            or advanced_flag(self.advanced, CONF_NO_OFF_SYSTEM_MODE)
        )

        # RAMSES RF always supports explicit OFF through its zone setpoint.
        if self.integration == "ramses_cc":
            no_off = False

        return TrvCapabilities(
            supports_offset_write=offset_write,
            supports_valve_write=valve_write or quirk_valve,
            supports_off_mode=not no_off,
        )

    @property
    def uses_valve_only_control(self) -> bool:
        """Whether this device's configured actuator is solely its adopted valve.

        A temporarily unavailable valve keeps its identity and this policy;
        an outage must not switch the device back to thermostat commands.
        Adapters decide which devices' valve entities they adopt.
        """
        declared = self.adapter.CAPABILITIES if self.adapter is not None else None
        return bool(
            declared is not None
            and declared.valve_only
            and self.valve_position_entity
            and self.valve_position_writable
            and configured_calibration_output(self.advanced)
            == CalibrationOutput.DIRECT_VALVE_BASED
        )
