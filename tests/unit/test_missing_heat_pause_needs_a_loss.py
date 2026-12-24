"""The watch pauses for missing heat only when the rule holds back a loss.

At each heating start the valve is open for some minutes before the radiator
warms. A pause shown for every one of them gave 7 to 18 pauses in a day
without a single loss. The rule holds back the start of a loss, so the watch
shows it only on a cycle whose loss would otherwise count.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    WorldSnapshot,
)
from tests.factories import LOSS_ROOM_TARGET, make_loss_room_snapshot, step_loss_watch

NOW = 9000.0
LOSS_SHIFT = -0.015
NO_LOSS_SHIFT = -0.002

Watch = an.ParasiticLossWatch


def _cold_radiators_under_an_open_valve(
    *,
    shift: float = LOSS_SHIFT,
    room_excess: float = -0.3,
    room_rise: float | None = None,
    temperature_slope: float = 0.0,
    room_slope: float = 0.0,
    cooling_residual: float = 0.002,
) -> WorldSnapshot:
    """Return a tight room whose TRVs stand cold and steady under an open valve."""
    room_temperature = LOSS_ROOM_TARGET + room_excess
    snapshot = make_loss_room_snapshot(
        now_monotonic=NOW,
        disturbance_shift_kelvin_per_min=shift,
        cooling_residual_kelvin_per_min=cooling_residual,
        room_temperature=room_temperature,
    )
    evidence = snapshot.thermal_evidence
    assert evidence is not None
    assert evidence.observer is not None
    return replace(
        snapshot,
        temperature_slope=temperature_slope,
        trvs={
            entity_id: replace(
                trv,
                valve_percent=60.0,
                raw_temperature=room_temperature,
                raw_temperature_slope_kelvin_per_min=0.0,
                raw_temperature_drop_kelvin=0.0,
            )
            for entity_id, trv in snapshot.trvs.items()
        },
        thermal_evidence=replace(
            evidence,
            expected_passive_slope_kelvin_per_min=-0.002,
            cooling_window_slope_kelvin_per_min=room_slope,
            room_rise_kelvin=room_rise,
            observer=replace(
                evidence.observer,
                heating_reference=HeatingReference(
                    disturbance_kelvin_per_min=0.0,
                    heating_shortfall_kelvin_per_min=0.0,
                    commanded_valve_percent=60.0,
                    learned=True,
                ),
            ),
        ),
    )


def _read(snapshot: WorldSnapshot) -> Watch:
    """Return the watch of one cycle, which starts no loss."""
    state, watch = step_loss_watch(an.AnomalyState(), snapshot)
    assert state.parasitic_loss == an.FaultSlot()
    return watch


def test_a_loss_the_rule_holds_back_pauses_the_watch() -> None:
    """The observer and the held room read a loss, and no heat arrives."""
    assert _read(_cold_radiators_under_an_open_valve()) is Watch.PAUSED


@pytest.mark.parametrize(
    "reading",
    [{"shift": NO_LOSS_SHIFT}, {"room_slope": -0.003}],
    ids=["observer_reads_no_loss", "room_shows_no_loss"],
)
def test_a_heating_start_without_a_loss_leaves_the_watch_monitoring(
    reading: dict[str, float],
) -> None:
    """The radiator is still cold, but there is no loss to hold back."""
    assert _read(_cold_radiators_under_an_open_valve(**reading)) is Watch.MONITORING


@pytest.mark.parametrize(
    ("reading", "watch"),
    [
        ({"room_excess": 0.2, "cooling_residual": -0.006}, Watch.LOSS_ABOVE_TARGET),
        ({"room_rise": 0.5}, Watch.LOSS_AFTER_WARM_UP),
        ({"temperature_slope": 0.006}, Watch.MONITORING),
    ],
    ids=["above_target", "after_warm_up", "room_warms"],
)
def test_a_loss_that_would_not_count_anyway_keeps_its_own_reason(
    reading: dict[str, float], watch: Watch
) -> None:
    """Another limit holds the loss off already, so missing heat changes nothing."""
    assert _read(_cold_radiators_under_an_open_valve(**reading)) is watch
