"""Series of a measured room, read cycle by cycle through the tracker and the kernel.

A series is a function of the minute. The room sensor reports 0.1 K steps and
the TRVs 0.6 K steps, as in the measured home, unless a test says otherwise.
"""

from __future__ import annotations

from collections.abc import Callable
import math

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.utils.anomaly_evidence import (
    HEATING_REFERENCE_LEARNING_SECONDS,
    AnomalyEvidenceTracker,
    HeatingShortfall,
)
from tests.snapshot_source import SnapshotSource

CYCLE_MINUTES = 5
BEFORE_MINUTES = 180
OUTDOOR_TEMPERATURE = 5.0
PASSIVE_KELVIN_PER_MIN = 0.0025
TRVS = ("climate.trv1", "climate.trv2")

Watch = an.ParasiticLossWatch
Series = Callable[[float], float]


def stepped(value: float, step: float) -> float:
    """Return what a sensor reporting whole steps of ``step`` shows."""
    return round(math.floor(value / step + 0.5) * step, 2)


def ramp(start: float, end: float, minutes: float) -> Series:
    """Return a value that moves from ``start`` to ``end`` and stays there."""
    return lambda minute: (
        start + (end - start) * min(max(minute, 0.0), minutes) / minutes
    )


def loss_watches(
    *,
    minutes: int,
    room: Series,
    trvs: tuple[Series, ...],
    disturbance: Series,
    valve_percent: Series,
    target: Series,
    heat_loss_rate: float = PASSIVE_KELVIN_PER_MIN,
    cooling_time_constant_minutes: float | None = 2000.0,
    trv_step: float = 0.6,
) -> dict[int, Watch]:
    """Return the watch of each cycle from minute 0 on.

    The series are functions of the minute. The tracker reads the room for
    three hours before minute 0, with a learned heating reference. The rate,
    the time constant and the outdoor temperature are what the thermostat
    holds; each snapshot is the product's own ``build_snapshot``.
    """
    tracker = AnomalyEvidenceTracker()
    tracker.restore_heating_shortfall(
        HeatingShortfall(
            kelvin_per_min=0.0, heating_seconds=HEATING_REFERENCE_LEARNING_SECONDS
        )
    )
    thermostat = SnapshotSource(TRVS[: len(trvs)], tracker=tracker)
    state = an.AnomalyState()
    watches: dict[int, Watch] = {}
    for minute in range(-BEFORE_MINUTES, minutes + 1, CYCLE_MINUTES):
        now = (minute + BEFORE_MINUTES + CYCLE_MINUTES) * 60.0
        room_temperature = stepped(room(minute), 0.1)
        tracker.record_mpc_v2_diagnostics(
            now_monotonic=now - 1.0,
            room_temperature_hat=room_temperature,
            radiator_temperature_hat=room_temperature,
            disturbance_kelvin_per_min=disturbance(minute),
            disturbance_at_bound=False,
            normalised_innovation=0.0,
            room_time_constant_minutes=2000.0,
            k_rad_room_per_min=0.001,
            k_loss_per_min=1.0 / 2000.0,
            learning_held=bool(an.gating_codes(state, now)),
            commanded_valve_percent=valve_percent(minute),
            room_temperature=room_temperature,
        )
        trv_temperatures = {
            entity_id: stepped(series(minute), trv_step)
            for entity_id, series in zip(TRVS, trvs, strict=False)
        }
        snapshot = thermostat.snapshot(
            now_monotonic=now,
            target=target(minute),
            room_temperature=room_temperature,
            heat_loss_rate=heat_loss_rate,
            cooling_time_constant_minutes=cooling_time_constant_minutes,
            trv_temperatures=trv_temperatures,
            valve_percent=valve_percent(minute),
            outdoor_temperature=OUTDOOR_TEMPERATURE,
        )
        state = an.step(
            state,
            snapshot,
            control_mode=ControlMode.OPTIMAL,
            heating_blocked_by=None,
            contact_open=False,
            addressed_trvs=tuple(trv_temperatures),
        )
        tracker.commit_cycle(
            snapshot,
            state,
            addressed_trvs=tuple(trv_temperatures),
            anomaly_detection=True,
            control_mode=ControlMode.OPTIMAL,
            learning_held=bool(an.gating_codes(state, now)),
        )
        watch = tracker.parasitic_loss_watch
        assert watch is not None
        if minute >= 0:
            watches[minute] = watch
    return watches
