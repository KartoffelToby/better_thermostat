"""Feeds the airing region with what the thermostat observes.

The window contact starts and ends an airing the moment it reports, ahead of
the window delays. One that stops answering says nothing about the window, so
the airing then ends with the window region, whose close delay covers a short
dropout. Every other observation only tells how the airing goes on.
The room's temperature is the room sensor's own: a TRV sits below the window
and says little about the room while the window is open.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from custom_components.better_thermostat.calibration import (
    _get_current_outdoor_temperature,
)
from custom_components.better_thermostat.core.fsm.airing import (
    AiringObservation,
    AiringParams,
    step as airing_step,
)
from custom_components.better_thermostat.core.snapshot import HvacMode
from custom_components.better_thermostat.utils.watcher import room_sensor_reading

if TYPE_CHECKING:
    from custom_components.better_thermostat.climate import BetterThermostat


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


def step_airing(
    self: BetterThermostat,
    *,
    window_open: bool | None = None,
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
    readings_belong_together : bool
        False when a report of the room temperature is the occasion, whose
        humidity may still be on its way.

    Returns
    -------
    bool
        Whether the phase changed, so the caller has a state to publish.
        Without a window sensor there is no airing and nothing to publish.
    """
    if self.window_sensor_entity_id is None:
        return False
    before = self.kernel_state.airing
    airing = airing_step(
        before,
        AiringObservation(
            now=self.clock.utcnow(),
            now_monotonic=self.clock.monotonic(),
            window_open=window_open,
            would_heat=(
                self.call_for_heat and self.kernel_state.mode.hvac_mode != HvacMode.OFF
            ),
            room_temperature=room_sensor_reading(
                self, self.hass.states.get(self.sensor_entity_id)
            ),
            relative_humidity=_relative_humidity(self),
            humidity_reported_at=_humidity_reported_at(self),
            outdoor_temperature=_get_current_outdoor_temperature(self),
            readings_belong_together=readings_belong_together,
        ),
        AiringParams(temperature_drop_kelvin=self.airing_temperature_drop_kelvin),
    )
    self.kernel_state = replace(self.kernel_state, airing=airing)
    return airing.phase is not before.phase
