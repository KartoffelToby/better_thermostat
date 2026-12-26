"""Feeds the airing region with what the thermostat observes.

The window contact starts and ends an airing the moment it reports, ahead of
the window delays. One that stops answering says nothing about the window, so
the airing then ends with the window region, whose close delay covers a short
dropout. Every other observation only tells how the airing goes on.

The humidity is taken when an airing starts and on the thermostat's tick. The
opening gives the baseline. A tick can fall between the reports of the two
sensors, so a report that came alone counts from the next tick on.
The room's temperature is the room sensor's own: a TRV sits below the window
and says little about the room while the window is open.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from custom_components.better_thermostat.calibration import (
    _get_current_outdoor_temperature,
)
from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringObservation,
    AiringParams,
    AiringRunning,
    step as airing_step,
)
from custom_components.better_thermostat.core.snapshot import HvacMode
from custom_components.better_thermostat.utils.watcher import room_sensor_reading

if TYPE_CHECKING:
    from homeassistant.core import State

    from custom_components.better_thermostat.climate import BetterThermostat

REPORTS_OF_ONE_MEASUREMENT_WITHIN: Final = timedelta(seconds=15)


def _relative_humidity(self: BetterThermostat) -> float | None:
    """Return the room's humidity in percent, None for one no room can have."""
    humidity = self.current_humidity
    if humidity is None or not 0.0 <= humidity <= 100.0:
        return None
    return humidity


def _humidity_reported_at(self: BetterThermostat) -> datetime | None:
    """Return when the humidity sensor last reported, a repeated value included."""
    if self.humidity_sensor_entity_id is None:
        return None
    state = self.hass.states.get(self.humidity_sensor_entity_id)
    return None if state is None else state.last_reported


def _humidity_pair_is_complete(
    self: BetterThermostat, room_state: State | None
) -> bool:
    """Return whether no report of the room's two sensors seems to be on its way.

    A sensor that measures both values reports them one right after the other.
    So a report that came alone gets that long for the other one to follow. If
    none does, the other value has not changed.
    """
    humidity_reported_at = _humidity_reported_at(self)
    if room_state is None or humidity_reported_at is None:
        return True
    earlier, later = sorted((room_state.last_reported, humidity_reported_at))
    return (
        later - earlier <= REPORTS_OF_ONE_MEASUREMENT_WITHIN
        or self.clock.utcnow() - later > REPORTS_OF_ONE_MEASUREMENT_WITHIN
    )


def is_from_this_airing(self: BetterThermostat, report: State) -> bool:
    """Return whether the report can tell how far the room cooled in this airing.

    Reports are handled in turn, and one that waited behind a slow write to a
    TRV can be older than the airing that runs by then, or older than the
    temperature the airing counts from.
    """
    airing = self.kernel_state.airing
    if not isinstance(airing, AiringRunning) or report.last_updated < airing.started_at:
        return False
    counted_from = airing.start_temperature_reported_at
    return counted_from is None or report.last_updated >= counted_from


def step_airing(
    self: BetterThermostat,
    *,
    window_open: bool | None = None,
    room_report: State | None = None,
    readings_belong_together: bool = True,
) -> bool:
    """Step the airing region on what the thermostat observes now.

    Parameters
    ----------
    self : BetterThermostat
        The thermostat whose room is observed.
    window_open : bool or None
        The reading of the window contact when the contact reported, None
        for every other observation.
    room_report : State or None
        The state the room sensor reported when that report is the occasion.
        Without one the sensor's state of now counts.
    readings_belong_together : bool
        False when the temperature and the humidity may be from different
        moments. A contact that reports during an airing never has them
        together; the one that starts an airing gives the baseline.

    Returns
    -------
    bool
        Whether the phase changed, so the caller has a state to publish.
        Without a window sensor there is no airing and nothing to publish.
    """
    if self.window_sensor_entity_id is None:
        return False
    before = self.kernel_state.airing
    room_state = room_report or self.hass.states.get(self.sensor_entity_id)
    airing = airing_step(
        before,
        AiringObservation(
            now=self.clock.utcnow(),
            now_monotonic=self.clock.monotonic(),
            window_open=window_open,
            would_heat=(
                self.call_for_heat and self.kernel_state.mode.hvac_mode != HvacMode.OFF
            ),
            room_temperature=room_sensor_reading(self, room_state),
            room_temperature_reported_at=(
                None if room_state is None else room_state.last_updated
            ),
            relative_humidity=_relative_humidity(self),
            humidity_reported_at=_humidity_reported_at(self),
            outdoor_temperature=_get_current_outdoor_temperature(self),
            readings_belong_together=readings_belong_together
            and (window_open is None or isinstance(before, AiringClosed)),
            humidity_pair_is_complete=isinstance(before, AiringClosed)
            or _humidity_pair_is_complete(self, room_state),
        ),
        AiringParams(temperature_drop_kelvin=self.airing_temperature_drop_kelvin),
    )
    self.kernel_state = replace(self.kernel_state, airing=airing)
    return airing.phase is not before.phase
