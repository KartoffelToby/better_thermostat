"""A room that falls clearly slower than it does by itself gets heat.

A door lets a room dip before the heating holds it again, and a calm valve
lets it dip for an hour. The room is then neither held nor falling faster
than its passive rate, so neither signature read the loss. What it does show
is that its radiators warm it: by itself it would fall much faster.

The same reading answers the no-heat detector's suspicion. A TRV that reads
its radiator as lukewarm raises that suspicion in a heated room; a room that
falls slower than by itself proves that heat arrives.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    ThermalEvidence,
    WorldSnapshot,
)
from tests.factories import LOSS_ROOM_TARGET, make_loss_room_snapshot, step_loss_watch

CYCLE_SECONDS = 300.0
LEAKY_KELVIN_PER_MIN = -0.010
TIGHT_KELVIN_PER_MIN = -0.002
SHIFT_KELVIN_PER_MIN = -0.015

Watch = an.ParasiticLossWatch


def _heated_room(
    now_monotonic: float,
    *,
    room_slope: float,
    passive_slope: float,
    room_temperature: float = LOSS_ROOM_TARGET - 0.3,
    suspicious_radiator: bool = False,
) -> WorldSnapshot:
    """Return a room below its target whose open valve and observer read a loss.

    With ``suspicious_radiator`` the TRVs read cold radiators under a fully
    open valve, which is what the no-heat detector suspects.
    """
    snapshot = make_loss_room_snapshot(
        now_monotonic=now_monotonic,
        disturbance_shift_kelvin_per_min=SHIFT_KELVIN_PER_MIN,
        cooling_residual_kelvin_per_min=room_slope - passive_slope,
        room_temperature=room_temperature,
        demand=suspicious_radiator,
    )
    evidence = snapshot.thermal_evidence
    assert isinstance(evidence, ThermalEvidence)
    assert evidence.observer is not None
    return replace(
        snapshot,
        temperature_slope=room_slope,
        thermal_evidence=replace(
            evidence,
            expected_passive_slope_kelvin_per_min=passive_slope,
            cooling_window_slope_kelvin_per_min=room_slope,
            observer=replace(
                evidence.observer,
                heating_reference=HeatingReference(
                    disturbance_kelvin_per_min=0.0,
                    heating_shortfall_kelvin_per_min=0.0,
                    commanded_valve_percent=50.0,
                    learned=True,
                ),
            ),
        ),
    )


def _watches_for_half_an_hour(room_slope: float, passive_slope: float) -> list[Watch]:
    """Step the anomaly region through 30 minutes of one constant room."""
    state = an.AnomalyState()
    watches: list[Watch] = []
    for index in range(1, 7):
        state, watch = step_loss_watch(
            state,
            _heated_room(
                index * CYCLE_SECONDS,
                room_slope=room_slope,
                passive_slope=passive_slope,
            ),
        )
        watches.append(watch)
    return watches


def test_a_loss_is_found_while_the_room_still_dips() -> None:
    """The room falls at a third of its passive rate: the heating makes up for most of it."""
    watches = _watches_for_half_an_hour(-0.0033, LEAKY_KELVIN_PER_MIN)

    assert watches[0] is Watch.CHECKING
    assert watches[-1] is Watch.DETECTED


def test_a_room_that_falls_at_its_passive_rate_gets_no_heat() -> None:
    """An open valve that warms nothing is the no-heat detector's case."""
    assert set(_watches_for_half_an_hour(-0.0095, LEAKY_KELVIN_PER_MIN)) == {
        Watch.MONITORING
    }


@pytest.mark.parametrize("room_slope", [-0.0021, -0.0033])
def test_a_tight_room_that_falls_shows_no_heat(room_slope: float) -> None:
    """Its passive fall is within the steps of the sensor, so a slow fall proves nothing."""
    assert set(_watches_for_half_an_hour(room_slope, TIGHT_KELVIN_PER_MIN)) == {
        Watch.MONITORING
    }


def _suspected_supply(loss: an.FaultSlot) -> an.AnomalyState:
    """Return a state whose no-heat detector has suspected a fault for a minute."""
    return an.AnomalyState(
        parasitic_loss=loss,
        no_heat_delivery=an.FaultSlot(phase=an.FaultPhase.SUSPECT, since=NOW - 60.0),
    )


NOW = 9000.0
FOUND = an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=NOW - 1800.0)
NOT_FOUND = an.FaultSlot()


@pytest.mark.parametrize(
    ("loss", "room_slope", "watch"),
    [
        (NOT_FOUND, -0.0045, Watch.CHECKING),
        (NOT_FOUND, -0.0065, Watch.PAUSED),
        (FOUND, -0.0065, Watch.DETECTED),
        (FOUND, -0.0085, Watch.PAUSED),
    ],
)
def test_a_suspected_supply_pauses_only_a_room_that_shows_no_heat(
    loss: an.FaultSlot, room_slope: float, watch: Watch
) -> None:
    """The room falls by 0.01 K/min by itself; a found loss holds on a smaller margin."""
    stepped, read = step_loss_watch(
        _suspected_supply(loss),
        _heated_room(
            NOW,
            room_slope=room_slope,
            passive_slope=LEAKY_KELVIN_PER_MIN,
            room_temperature=LOSS_ROOM_TARGET - 0.6,
            suspicious_radiator=True,
        ),
    )

    assert stepped.no_heat_delivery.phase is an.FaultPhase.SUSPECT
    assert read is watch


@pytest.mark.parametrize("room_slope", [0.0, -0.002])
def test_a_suspected_supply_clears_a_loss_found_in_a_tight_room(
    room_slope: float,
) -> None:
    """The night setback of a tight room: it barely falls, heated or not."""
    stepped, read = step_loss_watch(
        _suspected_supply(FOUND),
        _heated_room(
            NOW,
            room_slope=room_slope,
            passive_slope=TIGHT_KELVIN_PER_MIN,
            room_temperature=LOSS_ROOM_TARGET - 0.6,
            suspicious_radiator=True,
        ),
    )

    assert stepped.parasitic_loss == NOT_FOUND
    assert read is Watch.PAUSED


@pytest.mark.parametrize("phase", [an.FaultPhase.ACTIVE, an.FaultPhase.RECOVERING])
def test_a_found_supply_fault_pauses_the_watch_whatever_the_room_shows(
    phase: an.FaultPhase,
) -> None:
    """The no-heat detector has judged the room: its finding stands."""
    supply = an.FaultSlot(
        phase=phase,
        since=NOW - 60.0 if phase is an.FaultPhase.RECOVERING else None,
        active_since=NOW - 1800.0,
    )
    stepped, read = step_loss_watch(
        an.AnomalyState(parasitic_loss=FOUND, no_heat_delivery=supply),
        _heated_room(
            NOW,
            room_slope=-0.001,
            passive_slope=LEAKY_KELVIN_PER_MIN,
            room_temperature=LOSS_ROOM_TARGET - 0.6,
            suspicious_radiator=True,
        ),
    )

    assert stepped.parasitic_loss == NOT_FOUND
    assert read is Watch.PAUSED
