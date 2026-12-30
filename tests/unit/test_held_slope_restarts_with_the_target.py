"""A room held at its old target says nothing about how the heating holds the new one.

The valve opens wide when the target rises, and the observer reads the heat
that has not arrived yet as a loss. The slope of the room over the last hour
still stems from the time before the step: a flat hour at the old target made
that look like a loss the heating makes up for, a quarter of an hour after
the step.
"""

from __future__ import annotations

from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.core.snapshot import ThermalEvidence
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from tests.factories import make_snapshot

CYCLE_SECONDS = 300.0
CYCLES_PER_HOUR = 12


class _Room:
    """A room whose cycles run through the tracker at a target the test names."""

    def __init__(self) -> None:
        self.tracker = AnomalyEvidenceTracker()
        self.now = 0.0

    def cycle(self, *, target: float, room_temperature: float) -> ThermalEvidence:
        """Commit one control cycle and return the evidence it was decided on."""
        self.now += CYCLE_SECONDS
        evidence, _ = self.tracker.observe_snapshot(
            now_monotonic=self.now,
            room_temperature=room_temperature,
            room_temperature_filtered=room_temperature,
            outdoor_temperature=5.0,
            temperature_slope_kelvin_per_min=0.0,
            heat_loss_rate_kelvin_per_min=0.01,
            cooling_time_constant_minutes=1300.0,
            trv_raw_temperatures={},
        )
        self.tracker.commit_cycle(
            make_snapshot(
                now_monotonic=self.now,
                heat_target_temperature=target,
                room_temperature=room_temperature,
                room_temperature_filtered=room_temperature,
                thermal_evidence=evidence,
            ),
            AnomalyState(),
            addressed_trvs=(),
        )
        return evidence

    def hours(
        self, hours: float, *, target: float, room_temperature: float
    ) -> list[ThermalEvidence]:
        """Hold the room at one temperature and one target."""
        return [
            self.cycle(target=target, room_temperature=room_temperature)
            for _ in range(round(hours * CYCLES_PER_HOUR))
        ]


def test_the_held_slope_is_unknown_for_an_hour_after_a_target_step() -> None:
    """The room's cooling against its passive rate stays known: no target moves that."""
    room = _Room()
    before = room.hours(2.0, target=18.0, room_temperature=18.0)
    assert before[-1].cooling_window_slope_kelvin_per_min == 0.0

    step = room.cycle(target=21.0, room_temperature=18.0)
    first_hour = room.hours(11 / 12, target=21.0, room_temperature=18.0)
    later = room.hours(0.5, target=21.0, room_temperature=18.1)

    assert {e.cooling_window_slope_kelvin_per_min for e in first_hour} == {None}
    assert None not in {
        e.cooling_residual_kelvin_per_min for e in (step, *first_hour, *later)
    }
    assert later[0].cooling_window_slope_kelvin_per_min is not None
    assert later[0].cooling_window_slope_kelvin_per_min > 0.0


def test_the_held_slope_reads_only_the_room_since_the_step() -> None:
    """A fall before the step is no fall at the new target."""
    room = _Room()
    for index in range(24):
        room.cycle(target=21.0, room_temperature=21.0 - 0.01 * index)
    settled = room.hours(1.25, target=20.0, room_temperature=20.7)

    assert settled[-1].cooling_window_slope_kelvin_per_min == 0.0
