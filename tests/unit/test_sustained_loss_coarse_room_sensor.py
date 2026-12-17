"""Sustained heat loss read through the evidence tracker from a coarse room sensor.

The room sensors in the measured home report 0.1 K steps, about 50 minutes
apart while the room cools at its passive rate. A slope over three minutes is
0 on each plateau and steep at each step, so it neither holds a loss nor
tells a passive fall from a loss. These tests feed the tracker the sensor's
steps and let the tracker form the evidence the kernel reads, as a control
cycle does.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.snapshot import TrvReported
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from tests.factories import make_snapshot

CYCLE_SECONDS = 300.0
SENSOR_STEP_KELVIN = 0.1
OUTDOOR_TEMPERATURE = 5.0
TARGET = 21.5
START_TEMPERATURE = 21.15
TRVS = ("climate.trv1", "climate.trv2")
PASSIVE_KELVIN_PER_MIN = -0.0023
HEAT_LOSS_RATE_KELVIN_PER_HOUR_PER_KELVIN = (
    -PASSIVE_KELVIN_PER_MIN * 60.0 / (START_TEMPERATURE - OUTDOOR_TEMPERATURE)
)
LOSS_THRESHOLD_KELVIN_PER_MIN = an.DEFAULT_ANOMALY_PARAMS.parasitic_loss_kelvin_per_min
OBSERVER_LOSS_KELVIN_PER_MIN = -0.03


def _sensor_reading(true_temperature: float) -> float:
    """Return what a sensor reporting whole tenths of a kelvin shows."""
    return round(
        math.floor(true_temperature / SENSOR_STEP_KELVIN + 0.5) * SENSOR_STEP_KELVIN, 1
    )


@dataclass
class CoarseSensorRoom:
    """A room whose control cycles run through the tracker and the kernel."""

    valve_percent: float = 0.0
    tracker: AnomalyEvidenceTracker = field(default_factory=AnomalyEvidenceTracker)
    state: an.AnomalyState = field(default_factory=an.AnomalyState)

    def run(
        self, fall_kelvin_per_min: float, hours: float
    ) -> tuple[list[an.ParasiticLossWatch], float]:
        """Let the room fall steadily for ``hours`` and return each cycle's watch.

        The observer reads a loss on every cycle; the room's own cooling
        decides. The radiators stay cold, whatever their valves.
        """
        watches: list[an.ParasiticLossWatch] = []
        readings: list[float] = []
        cycles = round(hours * 3600.0 / CYCLE_SECONDS)
        for index in range(1, cycles + 1):
            now = index * CYCLE_SECONDS
            room = _sensor_reading(START_TEMPERATURE + fall_kelvin_per_min * now / 60.0)
            readings.append(room)
            watches.append(self._cycle(now, room, fall_kelvin_per_min))
        return watches, _interval_between_steps_minutes(readings)

    def _cycle(
        self, now: float, room: float, fall_kelvin_per_min: float
    ) -> an.ParasiticLossWatch:
        self.tracker.record_mpc_v2_diagnostics(
            now_monotonic=now - 1.0,
            room_temperature_hat=room,
            radiator_temperature_hat=room + 20.0,
            disturbance_kelvin_per_min=OBSERVER_LOSS_KELVIN_PER_MIN,
            disturbance_at_bound=False,
            normalised_innovation=0.0,
            room_time_constant_minutes=900.0,
            k_rad_room_per_min=0.001,
            k_loss_per_min=1.0 / 900.0,
            learning_held=True,
            commanded_valve_percent=self.valve_percent,
            room_temperature=room,
        )
        trv_readings = dict.fromkeys(TRVS, room)
        evidence, trv_slopes = self.tracker.observe_snapshot(
            now_monotonic=now,
            room_temperature=room,
            room_temperature_filtered=room,
            outdoor_temperature=OUTDOOR_TEMPERATURE,
            temperature_slope_kelvin_per_min=fall_kelvin_per_min,
            heat_loss_rate_kelvin_per_hour_per_kelvin=(
                HEAT_LOSS_RATE_KELVIN_PER_HOUR_PER_KELVIN
            ),
            trv_raw_temperatures=trv_readings,
        )
        snapshot = make_snapshot(
            now_monotonic=now,
            heat_target_temperature=TARGET,
            room_temperature=room,
            room_temperature_filtered=room,
            outdoor_temperature=OUTDOOR_TEMPERATURE,
            temperature_slope=fall_kelvin_per_min,
            trvs={
                entity_id: TrvReported(
                    entity_id=entity_id,
                    valve_percent=self.valve_percent,
                    raw_temperature=room,
                    raw_temperature_slope_kelvin_per_min=trv_slopes[entity_id],
                )
                for entity_id in TRVS
            },
            thermal_evidence=evidence,
        )
        self.state = an.step(
            self.state,
            snapshot,
            control_mode=ControlMode.OPTIMAL,
            heating_blocked_by=None,
            contact_open=False,
            addressed_trvs=TRVS,
        )
        self.tracker.commit_cycle(
            snapshot,
            self.state,
            addressed_trvs=TRVS,
            anomaly_detection=True,
            control_mode=ControlMode.OPTIMAL,
            learning_held=True,
        )
        watch = self.tracker.parasitic_loss_watch
        assert watch is not None
        return watch


def _interval_between_steps_minutes(readings: list[float]) -> float:
    """Return the mean time between two changes of the sensor's reading."""
    changes = sum(1 for a, b in zip(readings, readings[1:], strict=False) if a != b)
    return len(readings) * CYCLE_SECONDS / 60.0 / max(changes, 1)


def test_a_fall_faster_than_the_passive_rate_is_found_and_held() -> None:
    """The watch checks, finds the loss and keeps it for as long as the room falls.

    The room falls faster than its passive rate by the loss threshold, which
    a 0.1 K sensor shows as a step about every 11 minutes. At the passive
    rate the same sensor steps about every 45 minutes.
    """
    fall = PASSIVE_KELVIN_PER_MIN - LOSS_THRESHOLD_KELVIN_PER_MIN
    watches, step_minutes = CoarseSensorRoom().run(fall, hours=6.0)

    assert 10.0 <= step_minutes <= 12.0
    first_checking = watches.index(an.ParasiticLossWatch.CHECKING)
    first_detected = watches.index(an.ParasiticLossWatch.DETECTED)
    assert first_checking < first_detected
    assert watches[0] is an.ParasiticLossWatch.PAUSED
    assert set(watches[:first_checking]) <= {
        an.ParasiticLossWatch.PAUSED,
        an.ParasiticLossWatch.MONITORING,
    }
    assert set(watches[first_checking:first_detected]) == {
        an.ParasiticLossWatch.CHECKING
    }
    assert set(watches[first_detected:]) == {an.ParasiticLossWatch.DETECTED}


def test_a_room_read_for_less_than_an_hour_starts_no_loss() -> None:
    """The room's cooling is not known before the tracker read it for an hour.

    The watch shows that the detector cannot judge the room yet.
    """
    fall = PASSIVE_KELVIN_PER_MIN - 2 * LOSS_THRESHOLD_KELVIN_PER_MIN
    watches, _ = CoarseSensorRoom().run(fall, hours=55 / 60)

    assert set(watches) == {an.ParasiticLossWatch.PAUSED}


def test_a_fall_at_the_passive_rate_gives_no_detected_in_12_hours() -> None:
    """Steps about 45 minutes apart at the passive rate are no loss."""
    watches, step_minutes = CoarseSensorRoom().run(PASSIVE_KELVIN_PER_MIN, hours=12.0)

    assert 40.0 <= step_minutes <= 50.0
    assert an.ParasiticLossWatch.DETECTED not in watches


def test_the_measured_night_without_heat_gives_no_detected() -> None:
    """Valve fully open, no heat, the room cools at its passive rate for 5 hours.

    Measured in room A: from 21.1 °C at 01:08 to 20.4 °C, one 0.1 K step
    about every 45 minutes. "Sustained heat loss" read "Detected" eight
    times that night.
    """
    room = CoarseSensorRoom(valve_percent=100.0)
    watches, step_minutes = room.run(-SENSOR_STEP_KELVIN / 45.0, hours=5.0)

    assert 40.0 <= step_minutes <= 50.0
    assert an.ParasiticLossWatch.DETECTED not in watches
