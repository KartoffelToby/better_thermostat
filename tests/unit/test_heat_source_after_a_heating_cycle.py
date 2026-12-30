"""The radiator's own last heat is no additional heat source.

A radiator warms the room for an hour or more after its valve shut, and the
observer reads that heat as a gain. The numbers follow a heating cycle of the
measured room C: the valve shut at 20.5 °C, the room stood at 20.9 °C 80
minutes later, and the disturbance climbed to +0.0373 K/min. After its peak the
room falls as it does by itself.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatSourceStrength,
    SourceReading,
)
from tests.measured_room import Series, ramp, stepped
from tests.snapshot_source import SnapshotSource

TRVS = ("climate.trv1", "climate.trv2")
CYCLE_MINUTES = 5
HEATING_MINUTES = 120
PASSIVE_KELVIN_PER_MIN = 0.0024
BASELINE_KELVIN_PER_MIN = 0.0021
DISTURBANCE_AFTER_SHUTTING = ((0, 0.0051), (20, 0.0192), (50, 0.0308), (80, 0.0373))


def _disturbance(minute: float) -> float:
    """Return what the observer read of room C ``minute`` minutes after the valve shut."""
    if minute < 0:
        return -0.0122
    reading = 0.0
    for since, value in DISTURBANCE_AFTER_SHUTTING:
        if minute >= since:
            reading = value
    return reading


def _shown(room: Series, *, until_minute: int) -> dict[int, HeatSourceStrength]:
    """Return what the sensor shows per minute since the valve shut at minute 0.

    The room heats for two hours before. Its TRVs read the room's own
    temperature, so nothing but the clock tells that the radiators are warm.
    """
    tracker = AnomalyEvidenceTracker()
    thermostat = SnapshotSource(TRVS, tracker=tracker)
    shown: dict[int, HeatSourceStrength] = {}
    for minute in range(-HEATING_MINUTES, until_minute + 1, CYCLE_MINUTES):
        now = (minute + HEATING_MINUTES + CYCLE_MINUTES) * 60.0
        room_temperature = stepped(room(minute), 0.1)
        snapshot = thermostat.snapshot(
            now_monotonic=now,
            target=20.5,
            room_temperature=room_temperature,
            heat_loss_rate=PASSIVE_KELVIN_PER_MIN,
            cooling_time_constant_minutes=2000.0,
            trv_temperatures=dict.fromkeys(TRVS, room_temperature),
            valve_percent=44.0 if minute < 0 else 0.0,
            outdoor_temperature=5.0,
        )
        tracker.commit_cycle(snapshot, AnomalyState(), addressed_trvs=TRVS)
        tracker.record_mpc_v2_diagnostics(
            now_monotonic=now,
            room_temperature_hat=room_temperature,
            radiator_temperature_hat=room_temperature,
            disturbance_kelvin_per_min=_disturbance(minute) - BASELINE_KELVIN_PER_MIN,
            disturbance_at_bound=False,
            normalised_innovation=0.0,
            room_time_constant_minutes=480.0,
            k_rad_room_per_min=0.001,
            k_loss_per_min=1.0 / 480.0,
            learning_held=True,
            commanded_valve_percent=44.0 if minute < 0 else 0.0,
            room_temperature=room_temperature,
        )
        shown[minute] = tracker.heat_source_strength
        if tracker.heat_source_reading is SourceReading.HELD:
            assert shown[minute] is shown.get(
                minute - CYCLE_MINUTES, HeatSourceStrength.NONE
            )
    return shown


def _room_c(peak_minute: int) -> Series:
    """Return a room that rises by 0.4 K until ``peak_minute`` and then falls by itself."""

    def temperature(minute: float) -> float:
        if minute < 0:
            return ramp(20.0, 20.5, HEATING_MINUTES)(minute + HEATING_MINUTES)
        return ramp(20.5, 20.9, peak_minute)(minute) - PASSIVE_KELVIN_PER_MIN * max(
            0.0, minute - peak_minute
        )

    return temperature


@pytest.mark.parametrize("peak_minute", [40, 60, 80, 90, 100, 110, 120])
def test_the_rise_after_a_heating_cycle_shows_no_source(peak_minute: int) -> None:
    """The room peaks sooner or later, and the sensor shows none for 8 hours."""
    shown = _shown(_room_c(peak_minute), until_minute=480)

    assert set(shown.values()) == {HeatSourceStrength.NONE}


@pytest.mark.parametrize("source_starts", [180, 240, 360])
def test_a_source_in_the_resting_room_is_still_found_within_half_an_hour(
    source_starts: int,
) -> None:
    """The room falls by itself until it rises by 2 K in an hour."""
    cooling = _room_c(80)
    shown = _shown(
        lambda minute: cooling(minute) + max(0.0, minute - source_starts) / 30.0,
        until_minute=source_starts + 60,
    )

    found = next(
        minute
        for minute, strength in shown.items()
        if strength is not HeatSourceStrength.NONE
    )
    assert source_starts < found <= source_starts + 30
