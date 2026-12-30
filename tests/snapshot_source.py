"""The part of a thermostat ``build_snapshot`` reads, set cycle by cycle.

A test that hands its values to the evidence tracker itself skips the way they
take in Home Assistant. A learned rate that was rounded away on that way
passed every such test. The simulated rooms therefore set what the entity
holds and take their snapshots from the product's own ``build_snapshot``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from homeassistant.components.climate.const import HVACMode
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.snapshot import build_snapshot
from tests.factories import trv_record

if TYPE_CHECKING:
    from custom_components.better_thermostat.climate import BetterThermostat
    from custom_components.better_thermostat.core.snapshot import WorldSnapshot

OUTDOOR_SENSOR = "sensor.outdoor_temperature"
WINDOW_SENSOR = "binary_sensor.window"
WEATHER = "weather.home"
SUN = "sun.sun"

_NOTHING: Mapping[str, object] = {}


class _States:
    """The state machine of a Home Assistant that holds a handful of states."""

    def __init__(self) -> None:
        self._states: dict[str, State] = {}

    def get(self, entity_id: str) -> State | None:
        """Return the state held of an entity."""
        return self._states.get(entity_id)

    def set(
        self, entity_id: str, state: str, attributes: Mapping[str, object] = _NOTHING
    ) -> None:
        """Take a state, and keep the one held when it says the same."""
        known = self._states.get(entity_id)
        if known is None or (known.state, known.attributes) != (state, attributes):
            self._states[entity_id] = State(entity_id, state, attributes)


class _HassWithoutEntities:
    """A Home Assistant whose entity registry knows no entity."""

    def __init__(self) -> None:
        self.states = _States()
        registry = SimpleNamespace(async_get=lambda _entity_id: None)
        self.data = {er.DATA_REGISTRY: registry}


class SnapshotSource:
    """A thermostat that heats a room with the TRVs named, as far as a snapshot reads it.

    ``anomaly_evidence`` is the tracker the snapshot asks for its evidence.
    A test replaces it to restart the thermostat.
    """

    device_name = "Observed Room"
    cool_target_temperature: float | None = None
    bt_hvac_mode = HVACMode.HEAT
    preset_mode: str | None = None
    call_for_heat = True
    devices_released = False
    released_trvs: frozenset[str] = frozenset()
    tolerance = 0.0
    sleep_valve_tolerance_kelvin = 1.0
    bt_min_temp = 5.0
    bt_max_temp = 30.0
    weather_entity_id = WEATHER
    outdoor_sensor_entity_id = OUTDOOR_SENSOR
    window_sensor_entity_id = WINDOW_SENSOR

    def __init__(
        self, trv_ids: tuple[str, ...], *, tracker: AnomalyEvidenceTracker | None = None
    ) -> None:
        self.hass = _HassWithoutEntities()
        self.anomaly_evidence = tracker or AnomalyEvidenceTracker()
        self.real_trvs = {
            entity_id: trv_record(entity_id=entity_id, hvac_mode=HVACMode.HEAT)
            for entity_id in trv_ids
        }
        for entity_id in trv_ids:
            self.hass.states.set(entity_id, HVACMode.HEAT.value)
        self.clock = FakeClock()
        self.heat_target_temperature = 0.0
        self.native_current_temperature: float | None = None
        self.room_temperature_filtered: float | None = None
        self.temperature_slope: float | None = None
        self.heat_loss_rate = 0.0
        self.cooling_time_constant_minutes: float | None = None

    def snapshot(
        self,
        *,
        now_monotonic: float,
        target: float,
        room_temperature: float | None,
        heat_loss_rate: float,
        trv_temperatures: Mapping[str, float],
        valve_percent: float | None,
        room_temperature_filtered: float | None = None,
        temperature_slope: float | None = None,
        cooling_time_constant_minutes: float | None = None,
        outdoor_temperature: float | None = None,
        window_open: bool = False,
        solar_intensity: float = 0.0,
    ) -> WorldSnapshot:
        """Return the product's snapshot of a thermostat that holds these values.

        The filtered temperature is the room temperature unless it is given.
        ``solar_intensity`` is the clear part of the sky in daylight, and 0 at
        night.
        """
        self.clock.monotonic_value = now_monotonic
        self.clock.now_value = datetime.fromtimestamp(now_monotonic, tz=UTC)
        self.heat_target_temperature = target
        self.native_current_temperature = room_temperature
        self.room_temperature_filtered = (
            room_temperature
            if room_temperature_filtered is None
            else room_temperature_filtered
        )
        self.temperature_slope = temperature_slope
        self.heat_loss_rate = heat_loss_rate
        self.cooling_time_constant_minutes = cooling_time_constant_minutes
        self.hass.states.set(
            OUTDOOR_SENSOR,
            "unknown" if outdoor_temperature is None else str(outdoor_temperature),
            {"unit_of_measurement": "°C"},
        )
        self.hass.states.set(WINDOW_SENSOR, "on" if window_open else "off")
        self.hass.states.set(
            SUN, "above_horizon" if solar_intensity > 0.0 else "below_horizon"
        )
        self.hass.states.set(
            WEATHER, "cloudy", {"cloud_coverage": 100.0 * (1.0 - solar_intensity)}
        )
        for entity_id, temperature in trv_temperatures.items():
            trv = self.real_trvs[entity_id]
            trv.current_temperature = temperature
            trv.commanded_setpoint = target
            trv.valve_position = valve_percent
        return build_snapshot(cast("BetterThermostat", self))
