"""A heated room whose control cycles run through the evidence tracker and the kernel.

The tests of a loss the heating makes up for feed the observer's
disturbance and the room's true temperature cycle by cycle, as a control
cycle hands them over: the observer step with the valve opening the
controller commanded, then the snapshot, the anomaly region's step and the
commit. The room sensor reports whole tenths of a kelvin.

The observer's disturbance at a step describes the interval that just
ended, so it carries the valve opening that was in effect over that
interval: the one commanded at the step before.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import math

from custom_components.better_thermostat.core.desired import AnomalyCode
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
TARGET = 20.5
TRVS = ("climate.trv1", "climate.trv2")
PASSIVE_KELVIN_PER_MIN = -0.0023
HEAT_LOSS_RATE_KELVIN_PER_HOUR_PER_KELVIN = (
    -PASSIVE_KELVIN_PER_MIN * 60.0 / (TARGET - OUTDOOR_TEMPERATURE)
)
REST_KELVIN_PER_MIN = 0.0025
SHORTFALL_KELVIN_PER_MIN = -0.03
RADIATOR_EXCESS_KELVIN = 10.0
LEARNING_OPENINGS_PERCENT = (80.0, 44.0, 25.0, 100.0, 60.0, 12.0)

Watch = an.ParasiticLossWatch


def sensor_reading(true_temperature: float) -> float:
    """Return what a sensor reporting whole tenths of a kelvin shows."""
    return round(
        math.floor(true_temperature / SENSOR_STEP_KELVIN + 0.5) * SENSOR_STEP_KELVIN, 1
    )


@dataclass
class HeatedRoom:
    """A room whose control cycles run through the tracker and the kernel.

    The observer reads ``rest_kelvin_per_min`` plus the heating shortfall
    times the opening in effect, plus whatever extra loss a cycle names.
    """

    rest_kelvin_per_min: float = REST_KELVIN_PER_MIN
    shortfall_kelvin_per_min: float = SHORTFALL_KELVIN_PER_MIN
    room_temperature: float = TARGET
    now: float = 0.0
    valve_percent: float = 0.0
    tracker: AnomalyEvidenceTracker = field(default_factory=AnomalyEvidenceTracker)
    state: an.AnomalyState = field(default_factory=an.AnomalyState)
    watches: list[Watch] = field(default_factory=list)
    learning_held: list[bool] = field(default_factory=list)
    shortfalls: list[float] = field(default_factory=list)
    source_flags: list[bool] = field(default_factory=list)

    def disturbance(self, extra_kelvin_per_min: float = 0.0) -> float:
        """Return what the observer reads over the interval that just ended."""
        return (
            self.rest_kelvin_per_min
            + self.shortfall_kelvin_per_min * self.valve_percent / 100.0
            + extra_kelvin_per_min
        )

    def cycle(
        self,
        *,
        valve_percent: float,
        room_temperature: float | None = None,
        extra_kelvin_per_min: float = 0.0,
        disturbance_kelvin_per_min: float | None = None,
        radiator_hot: bool | None = None,
        anomaly_state: an.AnomalyState | None = None,
    ) -> Watch:
        """Run one control cycle that commands ``valve_percent``.

        The room stands at ``room_temperature`` (where it stood before when
        ``None``). The observer reads ``disturbance_kelvin_per_min``, or the
        room's own disturbance with ``extra_kelvin_per_min`` on top. The
        radiators read hot above the room while the opening in effect is
        above 0 %, unless ``radiator_hot`` says otherwise. An
        ``anomaly_state`` stands in for what the anomaly region decides on
        the cycle.
        """
        self.now += CYCLE_SECONDS
        if room_temperature is not None:
            self.room_temperature = room_temperature
        room = sensor_reading(self.room_temperature)
        disturbance = (
            self.disturbance(extra_kelvin_per_min)
            if disturbance_kelvin_per_min is None
            else disturbance_kelvin_per_min
        )
        hot = self.valve_percent > 0.0 if radiator_hot is None else radiator_hot
        self.tracker.record_mpc_v2_diagnostics(
            now_monotonic=self.now - 1.0,
            room_temperature_hat=room,
            radiator_temperature_hat=room + RADIATOR_EXCESS_KELVIN,
            disturbance_kelvin_per_min=disturbance,
            disturbance_at_bound=False,
            normalised_innovation=0.0,
            room_time_constant_minutes=900.0,
            k_rad_room_per_min=0.001,
            k_loss_per_min=1.0 / 900.0,
            learning_held=bool(an.gating_codes(self.state, self.now)),
            commanded_valve_percent=valve_percent,
            room_temperature=room,
        )
        self.valve_percent = valve_percent
        trv_temperature = room + (RADIATOR_EXCESS_KELVIN if hot else 0.0)
        evidence, trv_slopes = self.tracker.observe_snapshot(
            now_monotonic=self.now,
            room_temperature=room,
            room_temperature_filtered=room,
            outdoor_temperature=OUTDOOR_TEMPERATURE,
            temperature_slope_kelvin_per_min=None,
            heat_loss_rate_kelvin_per_hour_per_kelvin=(
                HEAT_LOSS_RATE_KELVIN_PER_HOUR_PER_KELVIN
            ),
            trv_raw_temperatures=dict.fromkeys(TRVS, trv_temperature),
        )
        snapshot = make_snapshot(
            now_monotonic=self.now,
            heat_target_temperature=TARGET,
            room_temperature=room,
            room_temperature_filtered=room,
            outdoor_temperature=OUTDOOR_TEMPERATURE,
            temperature_slope=None,
            trvs={
                entity_id: TrvReported(
                    entity_id=entity_id,
                    valve_percent=valve_percent,
                    raw_temperature=trv_temperature,
                    raw_temperature_slope_kelvin_per_min=trv_slopes[entity_id],
                )
                for entity_id in TRVS
            },
            thermal_evidence=evidence,
        )
        self.state = (
            an.step(
                self.state,
                snapshot,
                control_mode=ControlMode.OPTIMAL,
                heating_blocked_by=None,
                contact_open=False,
                addressed_trvs=TRVS,
            )
            if anomaly_state is None
            else anomaly_state
        )
        self.tracker.commit_cycle(
            snapshot,
            self.state,
            addressed_trvs=TRVS,
            anomaly_detection=True,
            control_mode=ControlMode.OPTIMAL,
            learning_held=bool(an.gating_codes(self.state, self.now)),
        )
        watch = self.tracker.parasitic_loss_watch
        assert watch is not None
        self.watches.append(watch)
        self.learning_held.append(
            AnomalyCode.SUSTAINED_PARASITIC_LOSS
            in an.gating_codes(self.state, self.now)
        )
        self.shortfalls.append(self.tracker.heating_shortfall_kelvin_per_min)
        self.source_flags.append(
            self.tracker.heat_source_active or self.tracker.cool_source_active
        )
        return watch

    def run(
        self,
        hours: float,
        *,
        valve_percent: Callable[[float], float],
        room_temperature: Callable[[float], float],
        extra_kelvin_per_min: Callable[[float], float] = lambda _: 0.0,
    ) -> list[Watch]:
        """Run ``hours`` of cycles whose inputs are functions of the minutes elapsed."""
        watches: list[Watch] = []
        for index in range(1, round(hours * 3600.0 / CYCLE_SECONDS) + 1):
            minutes = index * CYCLE_SECONDS / 60.0
            watches.append(
                self.cycle(
                    valve_percent=valve_percent(minutes),
                    room_temperature=room_temperature(minutes),
                    extra_kelvin_per_min=extra_kelvin_per_min(minutes),
                )
            )
        return watches

    def heat_and_rest(self, hours: float, openings: tuple[float, ...]) -> None:
        """Alternate 2 hours of heating and 2 hours of rest for ``hours``.

        The heating holds the room at its target and steps through
        ``openings`` every 20 minutes. At rest the room cools at its
        passive rate and warms back while the valve opens again.
        """
        for start in range(0, round(hours * 60.0), 240):
            self.run(
                2.0,
                valve_percent=lambda minutes, s=start: openings[
                    (s // 20 + int(minutes - 5.0) // 20) % len(openings)
                ],
                room_temperature=lambda _: TARGET,
            )
            self.run(
                2.0,
                valve_percent=lambda _: 0.0,
                room_temperature=lambda minutes: (
                    TARGET + PASSIVE_KELVIN_PER_MIN * minutes
                ),
            )

    def learn(self) -> HeatedRoom:
        """Run 16 hours of heating and rest, past the learning phase."""
        self.heat_and_rest(16.0, LEARNING_OPENINGS_PERCENT)
        assert self.tracker.heating_reference_learned
        return self

    def restart(self) -> None:
        """Restart Home Assistant: only the stored heating shortfall survives.

        The kernel's anomaly state and the rest of the tracker live in RAM.
        """
        stored = self.tracker.heating_shortfall
        self.tracker = AnomalyEvidenceTracker()
        self.tracker.restore_heating_shortfall(stored)
        self.state = an.AnomalyState()


def entries(watches: list[Watch], watch: Watch) -> int:
    """Count the times ``watches`` turns to ``watch``."""
    return sum(
        1
        for before, now in zip([None, *watches], watches, strict=False)
        if now is watch and before is not watch
    )
