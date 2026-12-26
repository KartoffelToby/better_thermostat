"""Lower a room while nobody is there, and give it its setting back.

The presence region decides whether the room is away. This module reads the
sources for it, and turns its phases into presets: Away at the start of an
absence, the setting to return to at its end. That setting is a preset, or
the user's own targets, which the preset manager and the thermostat keep
while a preset replaces them.

What happens here is the thermostat's own doing. It answers no call, counts
as no change by the user and switches no room on or off.

During an absence a user and an automation are told apart. What a user sets
applies and holds until the presence changes. What an automation sets is what
the room returns to.

The absences the thermostat learned from are private, and so are the names of
the persons. Neither appears in a log line or an attribute.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Final

from homeassistant.components.climate.const import (
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_NONE,
    HVACMode,
)
from homeassistant.const import STATE_HOME, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from ..core.expected_return import (
    AbsenceSample,
    expected_return,
    kept_samples,
    sample_of,
)
from ..core.fsm.control_mode import ControlMode
from ..core.fsm.presence import (
    PresenceParams,
    PresencePhase,
    PresenceState,
    advance,
    hold,
    observe,
    release,
    warm_up,
)
from ..core.target_change import ChangeActor, ChangeCause, actor_of
from .const import SIGNAL_PRESENCE_CHANGED
from .presence_memory import PresenceMemory
from .stored_values import is_json_object

if TYPE_CHECKING:
    from ..climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# A Boost is over once somebody left, and an automation's Away answers the
# same absence, so neither is a setting to return to.
_NOT_RETURNED_TO: Final = (PRESET_AWAY, PRESET_BOOST)


@dataclass
class RoomAbsence:
    """What a thermostat knows about the presence in its room.

    The region is kept here and not among the kernel's regions: the flight
    recorder exports those with every decision, and the region names the
    persons of the home.

    Attributes
    ----------
    region : PresenceState
        The presence region.
    return_preset : str
        The preset the running absence returns to, ``PRESET_NONE`` for the
        user's own targets.
    replaced_preset : str | None
        The preset to return to in place of the selected one, while that is a
        Boost, or an Away an automation selected when nobody was there.
        ``None`` while the selected preset counts itself.
    lowers_after_boost : bool
        Whether the setting a user holds is a Boost that interrupted the
        lowered room or its warm-up, so that its end lowers the room again.
    learning : bool
        Whether the user lets the thermostat learn when somebody returns.
    samples : tuple[AbsenceSample, ...]
        The past absences it learns from, oldest first.
    announced_return : datetime | None
        The expected return the thermostat's entities were told last.
    last_shown : Mapping[str, object] | None
        What :func:`saved_absence` returned when the thermostat published its
        last available state, ``None`` before there was one.
    """

    region: PresenceState = field(default_factory=PresenceState)
    return_preset: str = PRESET_NONE
    replaced_preset: str | None = None
    lowers_after_boost: bool = False
    learning: bool = False
    samples: tuple[AbsenceSample, ...] = ()
    announced_return: datetime | None = None
    last_shown: Mapping[str, object] | None = None


def saved_absence(self: BetterThermostat) -> dict[str, object]:
    """Return what is saved next to the thermostat's state.

    It belongs to the preset and the targets saved there: all of them are
    written at the same moment. The setting to return to is saved only while
    an absence holds the room in Away, so it marks an Away as not the user's,
    and during a Boost whose end puts the room back into that Away.
    The times and the persons go into the runtime store instead.
    """
    region = self.absence.region
    return {
        "phase": region.phase.value,
        "held": region.held,
        "return_preset": (
            self.absence.return_preset
            if is_lowered(self) or self.absence.lowers_after_boost
            else None
        ),
        "replaced_preset": self.absence.replaced_preset,
        "lowers_after_boost": self.absence.lowers_after_boost,
        "gave_up": region.gave_up,
        "learning": self.absence.learning,
    }


def absence_to_save(self: BetterThermostat) -> dict[str, object]:
    """Return the absence that belongs to the state a restart restores.

    A thermostat without an available TRV has its last available state saved.
    Somebody can return meanwhile, and that state would come back in Away with
    no absence left to end it. So the absence of that state is saved with it.
    The learning switch is no part of the absence and is saved as it is now.
    """
    shown = self.absence.last_shown
    if self.available or shown is None:
        return saved_absence(self)
    return {**shown, "learning": self.absence.learning}


def restore_absence(
    self: BetterThermostat, saved: object, saved_preset: object, memory: PresenceMemory
) -> None:
    """Take the presence back up where the previous run left it.

    Nothing here is trusted to be well-formed. A room comes back lowered only
    in the Away preset, and an Away that belongs to an absence is one even if
    its phase was lost, so the return ends it. A sample grows too old between
    two absences and not during one, so a restart moves no expectation.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat that starts.
    saved : object
        What :func:`saved_absence` returned to the previous run.
    saved_preset : object
        The preset the previous run left the room in.
    memory : PresenceMemory
        The times and answers of the runtime store.
    """
    record = saved if is_json_object(saved) else {}
    return_preset = _offered_preset(self, record.get("return_preset"))
    held = record.get("held") is True
    lost_absence = record.get("return_preset") is not None or memory.absence_ran
    try:
        phase = PresencePhase(str(record.get("phase")))
    except ValueError:
        phase = PresencePhase.AWAY if lost_absence else PresencePhase.PRESENT
    if phase is PresencePhase.AWAY and not held and saved_preset != PRESET_AWAY:
        phase = PresencePhase.PRESENT
    is_absent = phase is not PresencePhase.PRESENT
    self.absence.return_preset = return_preset or PRESET_NONE
    self.absence.replaced_preset = _offered_preset(self, record.get("replaced_preset"))
    self.absence.lowers_after_boost = (
        record.get("lowers_after_boost") is True and held and is_absent
    )
    self.absence.region = PresenceState(
        phase=phase,
        persons={
            person: memory.answers.get(person) for person in self.person_entity_ids
        },
        sensors={
            sensor: memory.answers.get(sensor)
            for sensor in self.presence_sensor_entity_ids
        },
        persons_gone_since=memory.persons_gone_since,
        room_empty_since=memory.room_empty_since,
        person_returned_at=memory.person_returned_at,
        started_at=memory.started_at if is_absent else None,
        held=held and is_absent,
        gave_up=record.get("gave_up") is True and is_absent,
    )
    self.absence.learning = record.get("learning") is True
    self.absence.last_shown = record or None
    self.absence.samples = kept_samples(
        memory.samples,
        dt_util.as_local(self.absence.region.started_at or self.clock.utcnow()),
    )


def _offered_preset(self: BetterThermostat, saved: object) -> str | None:
    """Return a saved preset the thermostat still offers, else ``None``."""
    if isinstance(saved, str) and saved in self.preset_mgr.available_modes:
        return saved
    return None


def presence_memory(self: BetterThermostat) -> PresenceMemory:
    """Return what the runtime store keeps of the presence."""
    region = self.absence.region
    return PresenceMemory(
        absence_ran=region.phase is not PresencePhase.PRESENT,
        started_at=region.started_at,
        persons_gone_since=region.persons_gone_since,
        room_empty_since=region.room_empty_since,
        person_returned_at=region.person_returned_at,
        answers={
            source: answer
            for source, answer in (*region.persons.items(), *region.sensors.items())
            if answer is not None
        },
        samples=self.absence.samples,
    )


def has_presence_source(self: BetterThermostat) -> bool:
    """Return whether anything tells this thermostat who is there."""
    return bool(self.person_entity_ids or self.presence_sensor_entity_ids)


def is_lowered(self: BetterThermostat) -> bool:
    """Return whether an absence holds the room in Away."""
    region = self.absence.region
    return region.phase is PresencePhase.AWAY and not region.held


@callback
def on_presence_source(
    self: BetterThermostat, _event: Event[EventStateChangedData]
) -> None:
    """Look at the sources again when one of them reports."""
    step_presence(self)


@callback
def step_presence(self: BetterThermostat) -> None:
    """Read the sources, and lower the room or give it its setting back.

    The source events, the one-minute tick and the end of a control cycle ask
    this. A report a control cycle holds back can be a turn at a TRV, which
    outranks a preset the thermostat selects on its own, so the phase stays
    until the cycle has read it. What the sources report meanwhile is kept.
    """
    if not has_presence_source(self) and (
        self.absence.region.phase is PresencePhase.PRESENT
    ):
        return
    now = self.clock.utcnow()
    before = observe(
        self.absence.region,
        persons=_answers(self.hass, self.person_entity_ids),
        sensors=_answers(self.hass, self.presence_sensor_entity_ids),
        now=now,
    )
    if before != self.absence.region:
        self.schedule_save_state()
    self.absence.region = before
    if self.startup_running or any(
        trv.report_unread for trv in self.real_trvs.values()
    ):
        return
    after = advance(
        before,
        now=now,
        params=PresenceParams(
            person_delay_seconds=self.person_delay_seconds,
            room_delay_seconds=self.room_delay_seconds,
        ),
    )
    after = warm_up(
        after,
        now=now,
        expected=_warm_up_for(self, after),
        lead=_warm_up_lead(self, _setting_to_return_to(self)),
    )
    if after.phase is not before.phase:
        _change_phase(self, before, after)
        if after.phase is PresencePhase.PRESENT:
            _learn_absence(self, before, now)
    self.absence.region = after
    if after.phase is PresencePhase.PRESENT and not after.nobody_there:
        self.absence.samples = kept_samples(self.absence.samples, dt_util.as_local(now))
    if (
        after.phase is not before.phase
        or expected_return_of(self) != self.absence.announced_return
    ):
        _announce(self)


def _change_phase(
    self: BetterThermostat, before: PresenceState, after: PresenceState
) -> None:
    """Select the preset the new phase asks for."""
    _LOGGER.debug(
        "better_thermostat %s: the room counts as %s", self.device_name, after.phase
    )
    if after.phase is not PresencePhase.PRESENT:
        self.absence.return_preset = _setting_to_return_to(self)
        self.absence.replaced_preset = None
    self.absence.lowers_after_boost = False
    self.absence.region = after
    if after.phase is PresencePhase.PRESENT:
        _end_shown_hold(self)
    if after.phase is PresencePhase.AWAY:
        self.select_own_preset(PRESET_AWAY, ChangeCause.ABSENCE)
    elif after.phase is PresencePhase.PREHEATING:
        if self.preset_mgr.mode != self.absence.return_preset:
            _select_return_preset(self, ChangeCause.PREHEATING)
    elif before.phase is PresencePhase.AWAY and not before.held:
        _select_return_preset(self, ChangeCause.RETURN)


def _end_shown_hold(self: BetterThermostat) -> None:
    """Take the hold out of what is saved, now that its absence is over.

    A thermostat without an available TRV goes on saving the state it showed
    before. The setting a user held then stays in it, but as an ordinary one:
    a restart must not carry the hold into the next absence.
    """
    shown = self.absence.last_shown
    if shown is None or shown.get("held") is not True:
        return
    self.absence.last_shown = {
        **shown,
        "phase": PresencePhase.PRESENT.value,
        "held": False,
        "return_preset": None,
        "lowers_after_boost": False,
    }


def set_learning(self: BetterThermostat, learning: bool) -> None:
    """Let the thermostat learn return times and act on them, or stop it.

    What was recorded stays, and is used again once learning is back on.
    """
    self.absence.learning = learning
    step_presence(self)


def _learn_absence(
    self: BetterThermostat, ended: PresenceState, ended_at: datetime
) -> None:
    """Record an absence that somebody's return just ended.

    A return nobody saw teaches nothing: the source was silent before, or Home
    Assistant was down, and the return can be hours old.
    """
    if (
        ended.started_at is None
        or not ended.return_seen
        or not self.absence.learning
        or not has_presence_source(self)
    ):
        return
    sample = sample_of(dt_util.as_local(ended.started_at), dt_util.as_local(ended_at))
    if sample is not None:
        self.absence.samples = (*self.absence.samples, sample)


def expected_return_of(self: BetterThermostat) -> datetime | None:
    """Return when somebody is expected back from the running absence."""
    return _expected_return(self, self.absence.region)


def _expected_return(self: BetterThermostat, region: PresenceState) -> datetime | None:
    """Return the expected return from the absence ``region`` is in."""
    if (
        not self.absence.learning
        or region.phase is PresencePhase.PRESENT
        or region.started_at is None
    ):
        return None
    return expected_return(
        self.absence.samples,
        dt_util.as_local(region.started_at),
        dt_util.as_local(self.clock.utcnow()),
    )


def _warm_up_for(self: BetterThermostat, region: PresenceState) -> datetime | None:
    """Return the return to warm up for, ``None`` for a room that is off."""
    if self.bt_hvac_mode == HVACMode.OFF:
        return None
    return _expected_return(self, region)


def _warm_up_lead(self: BetterThermostat, preset: str) -> timedelta | None:
    """Return how long the room takes to warm up to the target of ``preset``.

    Only the room sensor says how warm the room is: on the lower rungs of the
    control mode ladder the room temperature may be that of a TRV on a hot
    radiator, and then there is no answer.
    """
    room_temperature = self.native_current_temperature
    if (
        room_temperature is None
        or self.kernel_state.control_mode.mode is not ControlMode.OPTIMAL
    ):
        return None
    heat, _ = self.targets_of_preset(preset)
    target = self.heat_target_temperature if heat is None else heat
    return timedelta(minutes=(target - room_temperature) / self.heating_power)


def _answers(hass: HomeAssistant, entity_ids: Iterable[str]) -> dict[str, bool | None]:
    """Return whether each source reports somebody, ``None`` without a state."""
    answers: dict[str, bool | None] = {}
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            answers[entity_id] = None
        else:
            answers[entity_id] = state.state in (STATE_HOME, STATE_ON)
    return answers


def _announce(self: BetterThermostat) -> None:
    """Save the presence and tell the thermostat's entities that it changed."""
    self.absence.announced_return = expected_return_of(self)
    self.schedule_save_state()
    async_dispatcher_send(self.hass, SIGNAL_PRESENCE_CHANGED.format(self.unique_id))


def _setting_to_return_to(self: BetterThermostat) -> str:
    """Return the preset that is to come back after an absence or a Boost."""
    selected = self.preset_mgr.mode
    if is_lowered(self):
        return self.absence.return_preset
    if selected not in _NOT_RETURNED_TO:
        return selected
    if self.absence.replaced_preset is not None:
        return self.absence.replaced_preset
    return PRESET_NONE if selected == PRESET_BOOST else selected


def _select_return_preset(self: BetterThermostat, cause: ChangeCause) -> None:
    """Select the setting to return to; a preset no longer offered is none.

    The user's own target that was saved can be lost. The one they set last
    then takes its place, because the Away target is none of theirs.
    """
    preset = self.absence.return_preset
    if preset not in self.preset_mgr.available_modes:
        preset = PRESET_NONE
    own_heat, own_cool = self.targets_of_preset(PRESET_NONE)
    if own_heat is None:
        own_heat = self.preset_mgr.get_temperature(PRESET_NONE)
    if preset == PRESET_NONE:
        self.save_own_targets(own_heat, own_cool)
    self.select_own_preset(preset, cause)


def _lowered_targets(self: BetterThermostat) -> tuple[float, float | None]:
    """Return the targets an absence holds the room at.

    An absence saves energy, so it never asks for more than the setting the
    room returns to: the heating target is the lower one of Away and that
    setting, and the cooling target the higher one.
    """
    away_heat, away_cool = self.targets_of_preset(PRESET_AWAY)
    heat, cool = self.targets_of_preset(self.absence.return_preset)
    heats = [target for target in (away_heat, heat) if target is not None]
    cools = [target for target in (away_cool, cool) if target is not None]
    return (
        min(heats, default=self.heat_target_temperature),
        max(cools) if cools and self.cooler_entity_id is not None else None,
    )


def limit_to_return_setting(self: BetterThermostat) -> None:
    """Keep the Away of an absence from heating or cooling more than before."""
    if is_lowered(self) and self.preset_mgr.mode == PRESET_AWAY:
        self.heat_target_temperature, self.cool_target_temperature = _lowered_targets(
            self
        )


def _follow_return_setting(
    self: BetterThermostat, cause: ChangeCause, origin: Context | None
) -> None:
    """Move the targets of a lowered room along with what they depend on."""
    if _lowered_targets(self) != (
        self.heat_target_temperature,
        self.cool_target_temperature,
    ):
        self.reapply_preset(cause, origin)


def actor_behind(origin: Context | None, *, device_report: bool = False) -> ChangeActor:
    """Return who stands behind a call or a report with the context ``origin``."""
    return actor_of(
        user_id=None if origin is None else origin.user_id,
        parent_id=None if origin is None else origin.parent_id,
        device_report=device_report,
    )


def _is_the_users(actor: ChangeActor) -> bool:
    """Return whether a user, or a hand at a device, stands behind a change."""
    return actor in (ChangeActor.USER, ChangeActor.DEVICE)


def hold_setting(
    self: BetterThermostat, actor: ChangeActor, *, is_boost: bool = False
) -> None:
    """Keep what a user sets during an absence until the presence changes.

    A Boost ends by itself, and then the setting before it counts again. If
    that is the lowered room or its warm-up, no setting of the user is left.
    What the warm-up had come to is then what the lowered room returns to.
    """
    region = self.absence.region
    if region.phase is PresencePhase.PRESENT or not _is_the_users(actor):
        return
    if is_boost and region.phase is PresencePhase.PREHEATING:
        self.absence.return_preset = _setting_to_return_to(self)
    self.absence.lowers_after_boost = is_boost and (
        self.absence.lowers_after_boost or not region.held
    )
    self.absence.region = hold(region)
    _announce(self)


def preset_before_boost(self: BetterThermostat, selected: str) -> str:
    """Return the preset the end of a Boost brings back.

    That is ``selected``, the one in force when the Boost starts, unless it is
    an Away that only answers an absence. The Boost can outlast the absence.
    """
    if selected == PRESET_AWAY and self.absence.replaced_preset is not None:
        return self.absence.replaced_preset
    return selected


def lower_after_boost(self: BetterThermostat) -> bool:
    """Lower the room again if the Boost that is over interrupted an absence.

    Returns
    -------
    bool
        Whether the end of the Boost is dealt with; ``False`` for one that
        returns to the preset before it.
    """
    if not self.absence.lowers_after_boost:
        return False
    self.absence.lowers_after_boost = False
    self.absence.region = release(self.absence.region)
    self.select_own_preset(PRESET_AWAY, ChangeCause.BOOST_ENDED)
    _announce(self)
    return True


def keep_preset_for_return(
    self: BetterThermostat, preset: str, origin: Context | None
) -> bool:
    """Take a preset that is being selected, if the absence outranks it.

    During an absence an automation decides what the room returns to, and not
    what it does now. An Away or a Boost it selects changes neither. During the
    warm-up the setting to return to is in force, so a new one applies. While a
    setting of the user holds, an automation changes nothing at all.

    Returns
    -------
    bool
        Whether the preset is dealt with; ``False`` for one that applies.
    """
    if preset not in self.preset_mgr.available_modes:
        return False
    region = self.absence.region
    actor = actor_behind(origin)
    if region.phase is PresencePhase.PRESENT or _is_the_users(actor):
        _note_replaced_preset(self, preset, actor)
        hold_setting(self, actor, is_boost=preset == PRESET_BOOST)
        return False
    if region.phase is PresencePhase.PREHEATING and preset not in _NOT_RETURNED_TO:
        return False
    if is_lowered(self) and preset not in _NOT_RETURNED_TO:
        self.absence.return_preset = preset
        self.async_write_ha_state()
        _follow_return_setting(self, ChangeCause.PRESET, origin)
    return True


def _note_replaced_preset(
    self: BetterThermostat, preset: str, actor: ChangeActor
) -> None:
    """Remember the preset that one no absence returns to is about to replace.

    An Away an automation selects while nobody is there answers the absence
    whose delay still runs here, so it counts as little as one selected later.
    """
    answers_the_absence = (
        preset == PRESET_AWAY
        and not _is_the_users(actor)
        and self.absence.region.nobody_there
    )
    self.absence.replaced_preset = (
        _setting_to_return_to(self)
        if preset == PRESET_BOOST or answers_the_absence
        else None
    )


def keep_targets_for_return(
    self: BetterThermostat,
    *,
    heat: float | None,
    cool: float | None,
    cause: ChangeCause,
    actor: ChangeActor,
    origin: Context | None,
) -> bool:
    """Take targets that are being set, if the absence outranks them.

    They are remembered as the user's own targets, which a return without a
    preset brings back. A target that is not given stays what it is in the
    setting to return to, and yields to a given one it does not fit. Targets
    that are the ones of the remembered preset leave that in place. The state
    is published with them, because a restart reads them from it.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose targets are being set.
    heat, cool : float | None
        The heating and the cooling target, ``None`` for one not given.
    cause : ChangeCause
        What a change of the targets in force is recorded as.
    actor : ChangeActor
        Who sets the targets.
    origin : Context | None
        The context of the call or the report that sets them.

    Returns
    -------
    bool
        Whether the targets are dealt with; ``False`` for ones that apply.
    """
    region = self.absence.region
    if region.phase is not PresencePhase.AWAY or _is_the_users(actor):
        return False
    if region.held:
        return True
    known = self.targets_of_preset(self.absence.return_preset)
    wanted = self.ordered_targets(
        known[0] if heat is None else heat,
        known[1] if cool is None else cool,
        cool_leads=heat is None,
    )
    if wanted != known:
        self.absence.return_preset = PRESET_NONE
        self.save_own_targets(*wanted)
        self.async_write_ha_state()
    _follow_return_setting(self, cause, origin)
    return True


def follow_preset_temperature(
    self: BetterThermostat, preset: str, origin: Context | None
) -> bool:
    """Apply a changed temperature of ``preset`` during an absence.

    The temperature says what the preset stands for and selects nothing, so
    it is neither remembered nor held, whoever changes it.

    Returns
    -------
    bool
        Whether the change is dealt with; ``False`` outside an absence.
    """
    if self.absence.region.phase is PresencePhase.PRESENT or self.startup_running:
        return False
    if is_lowered(self):
        _follow_return_setting(self, ChangeCause.PRESET_TEMPERATURE, origin)
    elif self.preset_mgr.mode == preset:
        self.reapply_preset(ChangeCause.PRESET_TEMPERATURE, origin)
    return True
