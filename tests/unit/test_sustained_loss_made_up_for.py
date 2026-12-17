"""A sustained heat loss the heating makes up for, read through the tracker and the kernel.

An open door the heating makes up for does not cool the room: the valve
opens further and the room is held. The observer reads the loss as a
disturbance below what the room usually reads at that opening. While the
room heats, that is the heating reference the tracker learns, not the
baseline alone: in the measured room with two TRVs each heating cycle reads
about -0.03 K/min per full opening below the baseline, and the old detector
reported 30 losses in 4 days while the room heated normally.

The rooms here run their control cycles through the evidence tracker and
the anomaly region, as a control cycle does, with a room sensor that
reports 0.1 K steps. The observer's disturbance at a step describes the
interval that just ended, so it reads the valve opening in effect over it:
the one commanded at the step before.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from hypothesis import given, settings, strategies as st
import pytest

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
BASELINE_KELVIN_PER_MIN = 0.0025
SHORTFALL_KELVIN_PER_MIN = -0.03
DOOR_KELVIN_PER_MIN = -0.015
RADIATOR_EXCESS_KELVIN = 10.0

Watch = an.ParasiticLossWatch


def _sensor_reading(true_temperature: float) -> float:
    """Return what a sensor reporting whole tenths of a kelvin shows."""
    return round(
        math.floor(true_temperature / SENSOR_STEP_KELVIN + 0.5) * SENSOR_STEP_KELVIN, 1
    )


def heating_disturbance(
    valve_percent: float, extra_kelvin_per_min: float = 0.0
) -> float:
    """Return what the observer reads in a room that heats at ``valve_percent``."""
    return (
        BASELINE_KELVIN_PER_MIN
        + SHORTFALL_KELVIN_PER_MIN * valve_percent / 100.0
        + extra_kelvin_per_min
    )


@dataclass
class HeatedRoom:
    """A room whose control cycles run through the tracker and the kernel."""

    room_temperature: float = TARGET
    now: float = 0.0
    valve_percent_in_effect: float = 0.0
    tracker: AnomalyEvidenceTracker = field(default_factory=AnomalyEvidenceTracker)
    state: an.AnomalyState = field(default_factory=an.AnomalyState)
    watches: list[Watch] = field(default_factory=list)
    learning_held: list[bool] = field(default_factory=list)

    def cycle(
        self,
        *,
        valve_percent: float,
        slope_kelvin_per_min: float,
        disturbance_kelvin_per_min: float,
        radiator_hot: bool | None = None,
    ) -> Watch:
        """Run one control cycle after the room moved at ``slope_kelvin_per_min``.

        The radiators read hot above the room while their valves are open,
        unless ``radiator_hot`` says otherwise.
        """
        self.now += CYCLE_SECONDS
        self.room_temperature += slope_kelvin_per_min * CYCLE_SECONDS / 60.0
        room = _sensor_reading(self.room_temperature)
        hot = valve_percent > 0.0 if radiator_hot is None else radiator_hot
        held = bool(an.gating_codes(self.state, self.now))
        self.tracker.record_mpc_v2_diagnostics(
            now_monotonic=self.now - 1.0,
            room_temperature_hat=room,
            radiator_temperature_hat=room + RADIATOR_EXCESS_KELVIN,
            disturbance_kelvin_per_min=disturbance_kelvin_per_min,
            disturbance_at_bound=False,
            normalised_innovation=0.0,
            room_time_constant_minutes=900.0,
            k_rad_room_per_min=0.001,
            k_loss_per_min=1.0 / 900.0,
            learning_held=held,
            commanded_valve_percent=valve_percent,
            room_temperature=room,
        )
        self.valve_percent_in_effect = valve_percent
        trv_temperature = room + (RADIATOR_EXCESS_KELVIN if hot else 0.0)
        evidence, trv_slopes = self.tracker.observe_snapshot(
            now_monotonic=self.now,
            room_temperature=room,
            room_temperature_filtered=room,
            outdoor_temperature=OUTDOOR_TEMPERATURE,
            temperature_slope_kelvin_per_min=slope_kelvin_per_min,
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
            temperature_slope=slope_kelvin_per_min,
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
        self.state = an.step(
            self.state,
            snapshot,
            control_mode=ControlMode.OPTIMAL,
            heating_blocked_by=None,
            contact_open=False,
            addressed_trvs=TRVS,
        )
        held = bool(an.gating_codes(self.state, self.now))
        self.tracker.commit_cycle(
            snapshot,
            self.state,
            addressed_trvs=TRVS,
            anomaly_detection=True,
            control_mode=ControlMode.OPTIMAL,
            learning_held=held,
        )
        watch = self.tracker.parasitic_loss_watch
        assert watch is not None
        self.watches.append(watch)
        self.learning_held.append(
            AnomalyCode.SUSTAINED_PARASITIC_LOSS
            in an.gating_codes(self.state, self.now)
        )
        return watch

    def heating_cycles(self, hours: float) -> list[Watch]:
        """Run cycles shaped like room C of the measured home for ``hours``.

        The valve opens at 80 %, 44 % and 12 % while the room rises to its
        target and is held, then shuts while the room cools at its passive
        rate. The observer reads the shortfall of the opening in effect, and
        the radiator's heat it does not model once the shut valve is in
        effect.
        """
        phases = [(80.0, 30, 0.004), (44.0, 30, 0.0025), (12.0, 40, 0.0)]
        start = len(self.watches)
        cycles = round(hours * 3600.0 / CYCLE_SECONDS)
        while len(self.watches) - start < cycles:
            for valve_percent, minutes, slope in phases:
                for _ in range(minutes // 5):
                    self.cycle(
                        valve_percent=valve_percent,
                        slope_kelvin_per_min=slope,
                        disturbance_kelvin_per_min=heating_disturbance(
                            self.valve_percent_in_effect
                        ),
                    )
            for minute in range(0, 85, 5):
                self.cycle(
                    valve_percent=0.0,
                    slope_kelvin_per_min=PASSIVE_KELVIN_PER_MIN,
                    disturbance_kelvin_per_min=(
                        heating_disturbance(self.valve_percent_in_effect)
                        if self.valve_percent_in_effect > 0.0
                        else BASELINE_KELVIN_PER_MIN + 0.03 * min(minute, 80) / 80.0
                    ),
                )
        return self.watches[start : start + cycles]

    def held(
        self, hours: float, valve_percent: float, extra_kelvin_per_min: float = 0.0
    ) -> list[Watch]:
        """Hold the room at its target with the valve at ``valve_percent``."""
        return [
            self.cycle(
                valve_percent=valve_percent,
                slope_kelvin_per_min=0.0,
                disturbance_kelvin_per_min=heating_disturbance(
                    self.valve_percent_in_effect, extra_kelvin_per_min
                ),
            )
            for _ in range(round(hours * 3600.0 / CYCLE_SECONDS))
        ]


def _learned_room() -> HeatedRoom:
    """Return a room after the heating cycles of the learning phase."""
    room = HeatedRoom()
    room.heating_cycles(hours=12.0)
    assert room.tracker.heating_reference_learned
    room.room_temperature = TARGET
    room.held(hours=2.0, valve_percent=44.0)
    return room


def _entries(watches: list[Watch], watch: Watch) -> int:
    """Count the times ``watches`` turns to ``watch``."""
    return sum(
        1
        for before, now in zip([None, *watches], watches, strict=False)
        if now is watch and before is not watch
    )


def test_a_loss_the_heating_makes_up_for_is_found_once_and_held() -> None:
    """The door opens, the valve opens further and the room is held at its target.

    The watch checks, finds the loss once, keeps it while the door is open,
    and the found loss holds learning.
    """
    room = _learned_room()
    assert room.watches[-1] is Watch.MONITORING

    watches = room.held(
        hours=4.0, valve_percent=70.0, extra_kelvin_per_min=DOOR_KELVIN_PER_MIN
    )

    first_detected = watches.index(Watch.DETECTED)
    assert set(watches[:first_detected]) == {Watch.CHECKING}
    assert set(watches[first_detected:]) == {Watch.DETECTED}
    assert all(room.learning_held[-len(watches) + first_detected :])


def test_the_loss_ends_and_the_watch_returns_to_monitoring_once() -> None:
    """The door shuts, the valve goes back, and the watch reads the room again."""
    room = _learned_room()
    room.held(hours=3.0, valve_percent=70.0, extra_kelvin_per_min=DOOR_KELVIN_PER_MIN)
    assert room.watches[-1] is Watch.DETECTED

    watches = room.held(hours=2.0, valve_percent=44.0)

    assert _entries(watches, Watch.MONITORING) == 1
    assert watches[-1] is Watch.MONITORING
    assert Watch.CHECKING not in watches


def test_while_learning_a_held_room_with_a_loss_gives_no_detected() -> None:
    """Short of 6 hours of heating steps, a loss the heating makes up for is not judged.

    The room's cooling still decides, and a held room does not cool.
    """
    room = HeatedRoom()

    watches = room.held(
        hours=5.5, valve_percent=70.0, extra_kelvin_per_min=DOOR_KELVIN_PER_MIN
    )

    assert not room.tracker.heating_reference_learned
    assert Watch.DETECTED not in watches
    assert Watch.CHECKING not in watches


def test_a_day_of_heating_cycles_after_learning_gives_no_detected() -> None:
    """Room C heats normally for 24 hours: each cycle reads its usual shortfall."""
    room = _learned_room()

    watches = room.heating_cycles(hours=24.0)

    assert Watch.DETECTED not in watches
    assert Watch.CHECKING not in watches
    assert Watch.MONITORING in watches


@pytest.mark.parametrize("learned", [False, True], ids=["learning", "learned"])
def test_an_open_valve_on_a_room_falling_at_its_passive_rate_gives_no_detected(
    learned: bool,
) -> None:
    """The night of the measured home: valve fully open, no heat, a passive fall.

    The room cools at rest before the target rises and the valve opens
    fully onto a radiator that stays cold. The observer reads the heat the
    radiator model expects as missing, but the room is not held and cools
    no faster than it does by itself.
    """
    room = _learned_room() if learned else HeatedRoom()
    for _ in range(round(2 * 3600.0 / CYCLE_SECONDS)):
        room.cycle(
            valve_percent=0.0,
            slope_kelvin_per_min=PASSIVE_KELVIN_PER_MIN,
            disturbance_kelvin_per_min=BASELINE_KELVIN_PER_MIN,
        )

    watches = [
        room.cycle(
            valve_percent=100.0,
            slope_kelvin_per_min=PASSIVE_KELVIN_PER_MIN,
            disturbance_kelvin_per_min=-0.04,
            radiator_hot=False,
        )
        for _ in range(round(5 * 3600.0 / CYCLE_SECONDS))
    ]

    assert room.tracker.heating_reference_learned is learned
    assert Watch.DETECTED not in watches
    assert Watch.MONITORING in watches


@settings(max_examples=15, deadline=None)
@given(
    loss_kelvin_per_min=st.floats(min_value=-0.03, max_value=-0.01),
    openings=st.lists(
        st.floats(min_value=10.0, max_value=100.0), min_size=2, max_size=8
    ),
    quiet_openings=st.lists(
        st.floats(min_value=10.0, max_value=100.0), min_size=4, max_size=6
    ),
)
def test_one_continuous_loss_enters_detected_at_most_once(
    loss_kelvin_per_min: float, openings: list[float], quiet_openings: list[float]
) -> None:
    """Whatever openings the heating makes up for a loss with, it is found once.

    Each opening holds for 30 minutes. After the loss the watch is back on
    monitoring within two hours: a found loss recovers over the 90 minutes
    of the cooling window.
    """
    room = _learned_room()
    start = len(room.watches)
    for valve_percent in openings:
        room.held(
            hours=0.5,
            valve_percent=valve_percent,
            extra_kelvin_per_min=loss_kelvin_per_min,
        )
    for valve_percent in quiet_openings:
        room.held(hours=0.5, valve_percent=valve_percent)
    watches = room.watches[start:]

    assert _entries(watches, Watch.DETECTED) <= 1
    assert watches[-1] is Watch.MONITORING
