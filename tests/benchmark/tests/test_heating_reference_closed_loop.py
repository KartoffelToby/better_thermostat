"""Sustained heat loss against the learned heating reference, in a closed loop.

A door the heating makes up for leaves the room at its target: only the
observer reads it, as a disturbance below what the room usually reads at
the valve opening. A radiator that delivers less than the controller's model
expects reads the same way while it heats, and the old detector reported
such a room's heating cycles as losses. The anomaly evidence tracker learns
that heating shortfall in a learning phase, and the detector reads the
disturbance against it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from unittest.mock import patch

from custom_components.better_thermostat.core.desired import AnomalyCode
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)

from ..adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from ..runner import run_scenario_with_series
from ..scenarios import (
    S15_DAILY_CYCLE,
    S42_DOOR_OPENS_S,
    S42_OPEN_INTERIOR_DOOR,
    ScenarioConfig,
)

DAY_S = 24 * 3600.0


@dataclass(frozen=True)
class _Cycle:
    """What one committed control cycle of the scored run showed."""

    t_s: float
    loss_found: bool
    learning_held: bool
    reference_learned: bool


def _cycles_of_the_run(scenario: ScenarioConfig) -> list[_Cycle]:
    """Run ``scenario`` and return each committed cycle of the scored run.

    The day of holding before the run has a tracker of its own; the list
    keeps the cycles of the scored run only.
    """
    cycles: list[_Cycle] = []
    commit = AnomalyEvidenceTracker.commit_cycle

    def _spy(tracker, snapshot, anomaly_state, **readings):
        commit(tracker, snapshot, anomaly_state, **readings)
        if cycles and snapshot.now_monotonic < cycles[-1].t_s:
            cycles.clear()
        cycles.append(
            _Cycle(
                t_s=snapshot.now_monotonic,
                loss_found=anomaly_state.parasitic_loss.is_visible,
                learning_held=readings["learning_held"],
                reference_learned=tracker.heating_reference_learned,
            )
        )

    with patch.object(AnomalyEvidenceTracker, "commit_cycle", _spy):
        _, series = run_scenario_with_series(MpcV2ProductionAdapter(), scenario)
    assert series is not None
    assert not any(
        AnomalyCode.UNEXPECTED_RAPID_LOSS.value in codes for codes in series.anomalies
    )
    return cycles


def _entries(flags: Iterable[bool]) -> int:
    """Count the times ``flags`` turns from false to true."""
    count = 0
    before = False
    for flag in flags:
        if flag and not before:
            count += 1
        before = flag
    return count


def test_s42_a_door_the_heating_makes_up_for_is_found_once_and_holds_learning() -> None:
    """After the learning phase the door opens and stays open for 4 hours.

    The loss is found once, and from then on it holds learning for as long
    as the door is open.
    """
    cycles = _cycles_of_the_run(S42_OPEN_INTERIOR_DOOR)
    before_door = [cycle for cycle in cycles if cycle.t_s < S42_DOOR_OPENS_S]
    door_open = [cycle for cycle in cycles if cycle.t_s >= S42_DOOR_OPENS_S]

    assert before_door[-1].reference_learned
    assert not any(cycle.loss_found for cycle in before_door)
    assert _entries(cycle.loss_found for cycle in door_open) == 1
    first_found = next(
        index for index, cycle in enumerate(door_open) if cycle.loss_found
    )
    assert all(cycle.learning_held for cycle in door_open[first_found:])


def _weak_radiator_days(days: float) -> ScenarioConfig:
    """Return the daily cycle of S15, repeated, in a room with a weak radiator.

    The radiator gives the room 35 % less heat than the controller's model
    of the room expects. Nothing else takes heat from the room.
    """
    plant = S42_OPEN_INTERIOR_DOOR.plant
    return replace(
        S15_DAILY_CYCLE,
        name="weak_radiator_daily_cycle",
        duration_minutes=round(days * 24 * 60),
        plant=replace(plant, coupling_rad_room=0.65 * plant.coupling_rad_room),
        setpoint_schedule=lambda t: S15_DAILY_CYCLE.setpoint_schedule(t % DAY_S),
        outdoor_schedule=lambda t: S15_DAILY_CYCLE.outdoor_schedule(t % DAY_S),
        anomaly_detection=True,
    )


def test_a_radiator_weaker_than_the_model_gives_no_loss_after_learning() -> None:
    """Heating cycles of a weak radiator read their usual shortfall, not a loss.

    The setpoints of a day move the valve between shut and fully open. The
    run lasts the learning phase and 24 hours after it.
    """
    cycles = _cycles_of_the_run(_weak_radiator_days(34 / 24))
    learned_from = next(cycle.t_s for cycle in cycles if cycle.reference_learned)

    assert cycles[-1].t_s - learned_from >= DAY_S
    assert not any(cycle.loss_found for cycle in cycles)
