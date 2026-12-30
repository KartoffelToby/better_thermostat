"""What each TRV holds while the valve rests on a setting of the Sleep preset.

The quiet valve region of the kernel says when the valve is set and which way
it may move (``core/fsm/quiet_valve.py``). This module keeps the answer the
calibration gave at that moment, per TRV, and hands it out again on every
control cycle until the region makes a new setting. The writers compare it
with what the device reports as they do with any other command, so a TRV that
lost its command gets the same one again.

A TRV that Better Thermostat drives by its valve holds the opening. Its
setpoint goes on following the TRV's own reading, because that is what keeps
the TRV's own regulator from moving the valve. Any other TRV holds the setpoint
and the offset themselves.

The room's heating action and the sensor for the resting valve read the
commands held, not the region: a room whose TRVs are all left to themselves
has a setting and nothing that rests on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from statistics import fmean
from typing import TYPE_CHECKING

from homeassistant.components.climate.const import PRESET_SLEEP, HVACAction

from ..core.fsm.quiet_valve import QuietValve, ValveCorrection
from ..entity import announce_learned_state
from ..model_fixes.model_quirks import local_calibration_shifts_setpoint
from ..trv import RestingCommand, Trv
from .calibration.pid import resolve_unique_id
from .calibration.state_key import GROUP_KEY_SEGMENT, StateKey, bucket_tag_of
from .const import VALVE_CALIBRATION_MODES, CalibrationMode, CalibrationOutput
from .helpers import (
    Rounding,
    configured_calibration_mode,
    configured_calibration_output,
    defers_to_bound_sensor,
    device_released,
    dual_role_entity_id,
    normalize_step,
    published_setpoint_grid,
    regulation_target,
    regulation_target_for,
    round_by_step,
    supports_direct_valve_control,
)
from .watcher import is_trv_available

if TYPE_CHECKING:
    from ..climate import BetterThermostat


def _setting_for(self: BetterThermostat, entity_id: str) -> QuietValve | None:
    """Return the setting the TRV rests on, ``None`` when it does not rest.

    A cooler that runs has the radiators closed, a device that carries both
    roles has no radiator valve, and a TRV Better Thermostat does not
    calibrate, or that regulates on the room sensor itself, is sent the
    target alone.
    """
    setting = self.kernel_state.quiet_valve
    if setting is None or self.hvac_action == HVACAction.COOLING:
        return None
    if (
        entity_id == dual_role_entity_id(self)
        or defers_to_bound_sensor(self.hass, entity_id)
        or configured_calibration_mode(self.real_trvs[entity_id].advanced)
        is CalibrationMode.NO_CALIBRATION
    ):
        return None
    return setting


def _within_cap(trv: Trv, command: RestingCommand) -> RestingCommand:
    """Return the command as the cap on the TRV's valve lets it out.

    The user can move the cap while the valve rests. The command itself stays,
    so a cap raised again gives its opening back.
    """
    if command.valve_percent is None or not _drives_valve(trv):
        return command
    opening = min(command.valve_percent, trv.valve_max_opening)
    if opening == command.valve_percent:
        return command
    return replace(command, valve_percent=opening, closed=round(opening) == 0)


def resting_command(self: BetterThermostat, entity_id: str) -> RestingCommand | None:
    """Return the command the TRV rests on, ``None`` when it takes a new one.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat the TRV belongs to.
    entity_id : str
        The TRV.

    Returns
    -------
    RestingCommand | None
        The command given for the setting in force, within the valve's cap.
    """
    trv = self.real_trvs[entity_id]
    command = trv.resting_command
    if command is None or command.setting != _setting_for(self, entity_id):
        return None
    return _within_cap(trv, command)


def awaits_setting(self: BetterThermostat, entity_id: str) -> bool:
    """Return whether the TRV is to rest on the answer of this cycle.

    The controllers answer such a cycle for the hours to come instead of for
    the minutes until the next one.
    """
    return (
        _setting_for(self, entity_id) is not None
        and resting_command(self, entity_id) is None
    )


def _resting_trvs(self: BetterThermostat) -> dict[str, RestingCommand]:
    """Return the command of each TRV that rests on the setting in force.

    A TRV the user has released is theirs, whatever it rested on before.
    """
    setting = self.kernel_state.quiet_valve
    if setting is None:
        return {}
    return {
        entity_id: _within_cap(trv, trv.resting_command)
        for entity_id, trv in self.real_trvs.items()
        if trv.resting_command is not None
        and trv.resting_command.setting == setting
        and not device_released(self, entity_id)
    }


def resting_commands(self: BetterThermostat) -> Sequence[RestingCommand]:
    """Return the commands the room's TRVs rest on, each within its valve's cap."""
    return list(_resting_trvs(self).values())


def resting_valve_heats(self: BetterThermostat) -> bool | None:
    """Return whether the resting valves heat the room.

    ``None`` when they do not settle it: none rests, or those that do are
    closed and another TRV Better Thermostat drives follows the room.
    """
    resting = _resting_trvs(self)
    if not resting:
        return None
    if any(not command.closed for command in resting.values()):
        return True
    all_rest = all(
        entity_id in resting
        or device_released(self, entity_id)
        or not is_trv_available(self, entity_id)
        for entity_id in self.real_trvs
    )
    return False if all_rest else None


def mean_resting_percent(self: BetterThermostat) -> float | None:
    """Return the opening the room's valves rest on, on average.

    A group shares one controller, which knows a single opening for the room.
    ``None`` when no TRV rests on an opening.
    """
    openings = [
        command.valve_percent
        for command in resting_commands(self)
        if command.valve_percent is not None
    ]
    return fmean(openings) if openings else None


def learned_sleep_correction(self: BetterThermostat) -> float | None:
    """Return what past nights taught MPC v2 about the Sleep opening, in K/min.

    A positive value means that the nights ended too warm, so the valve opens
    less, a negative one that they ended too cold. Each target temperature has
    a controller of its own; this reads the one of the Sleep temperature,
    which also is there while the room is at another target.

    ``None`` without the Sleep preset and before a first night with MPC v2.
    """
    sleep = self.preset_mgr.get_temperature(PRESET_SLEEP)
    if (
        sleep is None
        or PRESET_SLEEP not in self.preset_modes
        or not self.real_trvs
        or not self.state_loaded
    ):
        return None
    segment = (
        GROUP_KEY_SEGMENT if len(self.real_trvs) > 1 else next(iter(self.real_trvs))
    )
    return self.state_mgr.rest_correction(
        str(
            StateKey(
                resolve_unique_id(self),
                segment,
                bucket_tag_of(regulation_target_for(self, sleep)),
            )
        )
    )


def _drives_valve(trv: Trv) -> bool:
    """Return whether Better Thermostat writes the TRV's valve.

    The calibration type alone does not say so: a mode that only sends
    setpoints can be combined with it, and the TRV can lack the channel.
    """
    return configured_calibration_mode(
        trv.advanced
    ) in VALVE_CALIBRATION_MODES and supports_direct_valve_control(trv)


def _offered_opening(trv: Trv) -> float | None:
    """Return the opening the calibration asks for, within the TRV's cap."""
    balance = trv.calibration_balance
    if balance is None:
        return None
    return min(float(balance["valve_percent"]), trv.valve_max_opening)


def _answer(
    self: BetterThermostat,
    entity_id: str,
    setting: QuietValve,
    temperature: float | None,
    calibration_offset: float | None,
) -> RestingCommand | None:
    """Return the calibration's answer as a command to rest on.

    ``None`` while the calibration has none, as for a TRV that has not
    reported its temperature yet: the next cycle asks again.
    """
    trv = self.real_trvs[entity_id]
    opening = _offered_opening(trv)
    shut = setting.correction is ValveCorrection.SHUT
    if opening is not None and shut:
        opening = 0.0
    if _drives_valve(trv):
        if opening is None:
            return None
        return RestingCommand(
            setting, self.clock.now(), opening, closed=round(opening) == 0
        )
    if temperature is None or (
        calibration_offset is None
        and configured_calibration_output(trv.advanced) == CalibrationOutput.LOCAL_BASED
    ):
        return None
    closed = shut or (
        self.hvac_action != HVACAction.HEATING
        if opening is None
        else round(opening) == 0
    )
    return RestingCommand(
        setting, self.clock.now(), opening, temperature, calibration_offset, closed
    )


def resting_setpoint(
    self: BetterThermostat, entity_id: str, command: RestingCommand
) -> float | None:
    """Return the setpoint that keeps the TRV on its command.

    The regulator of a TRV with a closed valve opens it once its own reading
    falls below the setpoint, and the setpoint that closed the valve in a warm
    room is one the room cools down to within the hour. Such a TRV therefore
    holds a setpoint no higher than the target less the tolerance, where the
    room is to be heated again anyway. It is rounded down onto the TRV's step:
    to the nearest one, a coarse step would lead back to the target.
    """
    if command.temperature is None or not command.closed:
        return command.temperature
    step = published_setpoint_grid(
        normalize_step(self.real_trvs[entity_id].target_temp_step),
        self.hass.states.get(entity_id),
        self.hass.config.units.temperature_unit,
    )
    return min(
        command.temperature,
        round_by_step(
            regulation_target(self) - self.sleep_valve_tolerance_kelvin,
            step,
            Rounding.down,
        ),
    )


def _heat_demand(
    self: BetterThermostat, entity_id: str, command: RestingCommand
) -> float:
    """Return how much heat a command asks its TRV for, to compare two of them.

    A TRV that is not driven by its valve opens it by how far the setpoint
    lies above its reading, and the offset is part of that reading.
    """
    setpoint = resting_setpoint(self, entity_id, command)
    if setpoint is None:
        return command.valve_percent or 0.0
    raises_reading = command.calibration_offset or 0.0
    if local_calibration_shifts_setpoint(self, entity_id):
        raises_reading = -raises_reading
    return setpoint - raises_reading


def _corrects(
    self: BetterThermostat,
    entity_id: str,
    correction: ValveCorrection | None,
    held: RestingCommand,
    answer: RestingCommand,
) -> bool:
    """Return whether ``answer`` moves the valve the way the setting asks for.

    A TRV that reads more than the setpoint that keeps it closed is closed,
    so a lower one would cost a write and move nothing.
    """
    if correction is None or correction is ValveCorrection.SHUT:
        return True
    reading = self.real_trvs[entity_id].current_temperature
    setpoint = resting_setpoint(self, entity_id, held)
    if (
        correction is ValveCorrection.CLOSE
        and held.closed
        and setpoint is not None
        and reading is not None
        and reading > setpoint
    ):
        return False
    more = _heat_demand(self, entity_id, answer) - _heat_demand(self, entity_id, held)
    return more > 0 if correction is ValveCorrection.OPEN else more < 0


def rest_on_setting(
    self: BetterThermostat,
    entity_id: str,
    temperature: float | None,
    calibration_offset: float | None,
) -> tuple[float | None, float | None]:
    """Return the setpoint and the offset for the TRV, resting where it is to.

    A TRV driven by its valve gets the opening it rests on in its
    ``calibration_balance``, which is what the valve write reads.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat the TRV belongs to.
    entity_id : str
        The TRV.
    temperature : float | None
        The setpoint the calibration computed on this cycle.
    calibration_offset : float | None
        The offset the calibration computed on this cycle.

    Returns
    -------
    tuple[float | None, float | None]
        The setpoint and the offset to write. A setpoint of ``None`` is left
        as the device holds it.
    """
    trv = self.real_trvs[entity_id]
    setting = _setting_for(self, entity_id)
    if setting is None:
        trv.resting_command = None
        return temperature, calibration_offset
    command = resting_command(self, entity_id)
    if command is None:
        answer = _answer(self, entity_id, setting, temperature, calibration_offset)
        if answer is None:
            return temperature, calibration_offset
        held = trv.resting_command
        if held is None or _corrects(
            self, entity_id, setting.correction, _within_cap(trv, held), answer
        ):
            command = answer
        else:
            # A TRV that reads colder than the room has opened by itself: the
            # answer that heats asks for no more than it already does.
            closed = held.closed and (
                answer.closed or setting.correction is not ValveCorrection.OPEN
            )
            command = replace(held, setting=setting, closed=closed)
        trv.resting_command = command
        if command is answer:
            # An entity shows that the valve rests and since when.
            announce_learned_state(self.hass, resolve_unique_id(self))
        command = _within_cap(trv, command)
        if _drives_valve(trv) and command.valve_percent != _offered_opening(trv):
            # Computed for the opening that does not go out.
            temperature = None
    if not _drives_valve(trv):
        setpoint = resting_setpoint(self, entity_id, command)
        return setpoint, command.calibration_offset
    if trv.calibration_balance is not None and command.valve_percent is not None:
        trv.calibration_balance["valve_percent"] = command.valve_percent
    return temperature, calibration_offset
