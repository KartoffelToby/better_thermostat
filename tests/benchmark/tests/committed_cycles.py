"""What each committed control cycle of a closed-loop run showed the anomaly region.

The runner commits one anomaly cycle per control cycle. The helpers here
record what the sustained loss detector and the evidence tracker read on
each of them, so a test can count entries into a finding and the time
learning was held.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from unittest.mock import patch

from custom_components.better_thermostat.core.fsm.anomaly import (
    FaultPhase,
    ParasiticLossWatch,
)
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)

from ..adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from ..runner import run_scenario
from ..scenarios import ScenarioConfig


@dataclass(frozen=True)
class CommittedCycle:
    """What one committed control cycle of the scored run showed."""

    t_s: float
    room_temperature: float | None
    loss_found: bool
    learning_held: bool
    reference_learned: bool
    watch: ParasiticLossWatch | None
    heating_shortfall_kelvin_per_min: float
    no_heat_in_question: bool
    no_heat_found: bool


def committed_cycles(scenario: ScenarioConfig) -> list[CommittedCycle]:
    """Run ``scenario`` with MPC v2 and return each committed cycle of the scored run.

    The day of holding before the run has a tracker of its own; the list
    keeps the cycles of the scored run only. A restart in the run keeps
    them all.
    """
    cycles: list[CommittedCycle] = []
    commit = AnomalyEvidenceTracker.commit_cycle

    def _spy(tracker, snapshot, anomaly_state, **readings):
        commit(tracker, snapshot, anomaly_state, **readings)
        if cycles and snapshot.now_monotonic < cycles[-1].t_s:
            cycles.clear()
        cycles.append(
            CommittedCycle(
                t_s=snapshot.now_monotonic,
                room_temperature=snapshot.room_temperature,
                loss_found=anomaly_state.parasitic_loss.is_visible,
                learning_held=readings["learning_held"],
                reference_learned=tracker.heating_reference_learned,
                watch=tracker.parasitic_loss_watch,
                heating_shortfall_kelvin_per_min=(
                    tracker.heating_shortfall_kelvin_per_min
                ),
                no_heat_in_question=(
                    anomaly_state.no_heat_delivery.phase is not FaultPhase.CLEAR
                ),
                no_heat_found=anomaly_state.no_heat_delivery.is_visible,
            )
        )

    with patch.object(AnomalyEvidenceTracker, "commit_cycle", _spy):
        run_scenario(MpcV2ProductionAdapter(), scenario)
    return cycles


def entries(flags: Iterable[bool]) -> int:
    """Count the times ``flags`` turns from false to true."""
    count = 0
    before = False
    for flag in flags:
        if flag and not before:
            count += 1
        before = flag
    return count


def held_share(cycles: Sequence[CommittedCycle], until_s: float) -> float:
    """Return the share of the time from the first cycle to ``until_s`` with learning held.

    Each cycle stands for the time until the next one, the last one for
    the time until ``until_s``.
    """
    ends = [cycle.t_s for cycle in cycles[1:]] + [until_s]
    total = until_s - cycles[0].t_s
    held = sum(
        end - cycle.t_s
        for cycle, end in zip(cycles, ends, strict=True)
        if cycle.learning_held
    )
    return held / total
