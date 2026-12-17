"""A sustained loss is heat leaving the room, not a gain that fades.

The disturbance baseline follows the room over twelve hours. A gain the
observer reads after a start, or after a change it is still converging on,
fades faster than that, and its fading shifts the disturbance below the
baseline although the observer reads heat entering the room throughout. A
loss is suspected only while the observer reads heat leaving the room.
Every reading here stands in a room that cools faster than its passive rate.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.snapshot import (
    ObserverReading,
    ThermalEvidence,
)
from tests.factories import make_snapshot


def _reading(disturbance: float, baseline: float, *, at_bound: bool = False):
    return make_snapshot(
        now_monotonic=3000.0,
        temperature_slope=0.0,
        thermal_evidence=ThermalEvidence(
            cooling_residual_kelvin_per_min=-0.01,
            observer=ObserverReading(
                age_seconds=30.0,
                normalised_innovation=0.0,
                disturbance_kelvin_per_min=disturbance,
                disturbance_at_bound=at_bound,
                room_time_constant_minutes=600.0,
                disturbance_baseline_kelvin_per_min=baseline,
            ),
        ),
    )


def _suspected(snapshot) -> bool:
    stepped = an.step(
        an.AnomalyState(),
        snapshot,
        control_mode=ControlMode.OPTIMAL,
        heating_blocked_by=None,
        contact_open=False,
        addressed_trvs=("climate.trv1",),
    )
    return stepped.parasitic_loss.phase is an.FaultPhase.SUSPECT


def test_a_fading_gain_is_no_loss():
    """The observer reads heat entering the room, only less than it used to."""
    assert not _suspected(_reading(0.013, 0.0205))


@pytest.mark.parametrize(
    ("disturbance", "baseline"), [(-0.0101, 0.0004), (-0.006, 0.009), (-0.008, 0.0)]
)
def test_heat_leaving_the_room_beyond_its_usual_is_a_loss(disturbance, baseline):
    """A door to a colder room turns the reading negative, wherever it stood."""
    assert _suspected(_reading(disturbance, baseline))


def test_a_reading_at_its_bound_counts_only_when_it_is_a_loss():
    """An estimate stuck at its bound counts as a loss while it is negative."""
    assert _suspected(_reading(-0.002, 0.0, at_bound=True))
    assert not _suspected(_reading(0.002, 0.02, at_bound=True))
