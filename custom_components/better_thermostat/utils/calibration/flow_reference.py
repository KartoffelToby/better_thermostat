"""The flow temperature MPC v2 models, read off a flow temperature sensor.

The valve opening that holds a room depends on the radiator's size relative
to the flow temperature, and Better Thermostat does not know the size. The
radiators of a heating system are sized for the flow temperature it usually
runs, so the reading is taken relative to its own running mean: water at the
mean is the :data:`~.plant_preset.DEFAULT_FLOW_TEMPERATURE` source MPC v2
models without a sensor, and warmer or colder water raises or lowers the
modelled temperature in proportion to its excess over the room.

A burner that cycles swings the reading by several kelvin within minutes.
The radiator averages such swings out, and a valve that followed them would
never rest, so the reading is smoothed before MPC v2 sees it.

This module imports nothing from Home Assistant.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Final, NamedTuple, TypeIs

from .plant_preset import DEFAULT_FLOW_TEMPERATURE

# Room temperature the excess of the water is measured against, in °C.
_ROOM_TEMPERATURE: Final = 21.0

# Readings outside this range are a faulty sensor, not heating water, in °C.
MIN_PLAUSIBLE_FLOW_TEMPERATURE: Final = 5.0
MAX_PLAUSIBLE_FLOW_TEMPERATURE: Final = 95.0

# Water colder than this is standing in the pipe of a heat source that is
# switched off, in °C. It is not part of what the radiators are sized for.
_MIN_HEATING_FLOW_TEMPERATURE: Final = 25.0

# Time constant of the running mean, in seconds: long against the daily night
# setback, short against the seasons a heating curve follows.
_MEAN_TIME_CONSTANT_S: Final = 3 * 86400.0

# Longest interval one reading stands for in the mean, in seconds, so that the
# first reading after an outage does not outweigh the days before it.
_MAX_INTERVAL_S: Final = 3600.0

# Time constant of each of the two smoothing stages, in seconds. Two short
# stages take out a burner cycle of 10 to 20 min better than one long stage
# with the same lag.
_SMOOTHING_TIME_CONSTANT_S: Final = 900.0

# How long the last usable reading stands in for a missing one, in seconds.
_HOLD_S: Final = 3600.0

# Bounds of the reading's excess over the room relative to the mean's.
_MIN_RATIO: Final = 0.25
_MAX_RATIO: Final = 2.0


def is_plausible(flow_temperature: float | None) -> TypeIs[float]:
    """Return whether a reading can be the temperature of heating water."""
    return (
        flow_temperature is not None
        and math.isfinite(flow_temperature)
        and MIN_PLAUSIBLE_FLOW_TEMPERATURE
        <= flow_temperature
        <= MAX_PLAUSIBLE_FLOW_TEMPERATURE
    )


class _Smoothed(NamedTuple):
    """The two smoothing stages in °C, and when the last reading came in."""

    first: float
    second: float
    read_at: float


@dataclass
class FlowReference:
    """Turns the readings of a flow sensor into the flow temperature to model.

    The mean, the time it covers and the sensor they come from are stored. A
    restart smooths from its first reading.

    Attributes
    ----------
    mean : float | None
        Running mean of the readings in °C; ``None`` before the first one
        warm enough to heat.
    observed_seconds : float
        Seconds of heating the mean covers, up to its time constant. Until it
        reaches that, every second counts the same.
    source : str | None
        The sensor the mean was read from; ``None`` before one is named.
    """

    mean: float | None = None
    observed_seconds: float = 0.0
    source: str | None = None
    _smoothed: _Smoothed | None = None

    @classmethod
    def from_stored(
        cls,
        mean: float | None,
        observed_seconds: float | None,
        source: str | None = None,
    ) -> FlowReference:
        """Return the reference as stored, or an empty one if it is unusable."""
        if (
            not is_plausible(mean)
            or mean < _MIN_HEATING_FLOW_TEMPERATURE
            or observed_seconds is None
        ):
            return cls()
        return cls(mean, min(max(0.0, observed_seconds), _MEAN_TIME_CONSTANT_S), source)

    def read_from(self, source: str) -> None:
        """Name the sensor the next readings come from.

        The mean of another sensor says nothing about this one, which can sit
        on another heating circuit, so the reference starts over with it.
        """
        if self.source not in (None, source):
            self.mean = None
            self.observed_seconds = 0.0
            self._smoothed = None
        self.source = source

    def update(self, flow_temperature: float | None, now: float) -> float:
        """Take a reading in and return the flow temperature to model, in °C.

        Parameters
        ----------
        flow_temperature : float | None
            The sensor's reading in °C, ``None`` while it reports no number.
            An implausible number counts as none.
        now : float
            Time of the reading, in seconds.

        Returns
        -------
        float
            :data:`~.plant_preset.DEFAULT_FLOW_TEMPERATURE` for water at the
            mean, while no mean is known, and once the sensor has been
            without a usable reading for an hour.
        """
        if is_plausible(flow_temperature):
            interval_s = (
                max(0.0, now - self._smoothed.read_at)
                if self._smoothed is not None
                else 0.0
            )
            self._smooth(flow_temperature, interval_s, now)
            self._average(flow_temperature, min(interval_s, _MAX_INTERVAL_S))
        elif self._smoothed is not None and now - self._smoothed.read_at > _HOLD_S:
            self._smoothed = None
        return self._modelled()

    def _smooth(self, flow_temperature: float, interval_s: float, now: float) -> None:
        """Advance the two smoothing stages by ``interval_s``."""
        if self._smoothed is None:
            self._smoothed = _Smoothed(flow_temperature, flow_temperature, now)
            return
        share = 1.0 - math.exp(-interval_s / _SMOOTHING_TIME_CONSTANT_S)
        first, second, _ = self._smoothed
        first += (flow_temperature - first) * share
        second += (first - second) * share
        self._smoothed = _Smoothed(first, second, now)

    def _average(self, flow_temperature: float, interval_s: float) -> None:
        """Take a reading that stands for ``interval_s`` into the mean."""
        if flow_temperature < _MIN_HEATING_FLOW_TEMPERATURE:
            return
        if self.mean is None:
            self.mean = flow_temperature
        elif interval_s > 0.0:
            self.observed_seconds = min(
                self.observed_seconds + interval_s, _MEAN_TIME_CONSTANT_S
            )
            self.mean += (
                (flow_temperature - self.mean) * interval_s / self.observed_seconds
            )

    def _modelled(self) -> float:
        """Return the flow temperature to model for the smoothed reading."""
        if self.mean is None or self._smoothed is None:
            return DEFAULT_FLOW_TEMPERATURE
        ratio = (self._smoothed.second - _ROOM_TEMPERATURE) / (
            self.mean - _ROOM_TEMPERATURE
        )
        return _ROOM_TEMPERATURE + min(max(ratio, _MIN_RATIO), _MAX_RATIO) * (
            DEFAULT_FLOW_TEMPERATURE - _ROOM_TEMPERATURE
        )
