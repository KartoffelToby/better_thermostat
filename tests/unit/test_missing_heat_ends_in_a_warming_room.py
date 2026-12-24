"""A room that has warmed ends the pause for missing heat, whatever its TRVs read.

A wall thermostat reads the room, and some TRVs read less than the room. Next
to them no TRV ever shows that heat is back. The room itself does: over the
60 to 90 minutes of the cooling window it cannot warm without heat.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    WorldSnapshot,
)
from tests.factories import LOSS_ROOM_TARGET, make_loss_room_snapshot, step_loss_watch

CYCLE_SECONDS = 300.0
HOUR_SECONDS = 3600.0
PAUSED = an.AnomalyState(
    missing_heat=an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=0.0)
)


@dataclass(frozen=True)
class _Reading:
    """What one cycle reads of a room 0.8 K below its target with an open valve."""

    window_slope: float
    slope: float | None = 0.0
    trv_offset: float = 0.0
    trv_drop: float | None = 0.0
    passive_slope: float = -0.0024
    disturbance: float = -0.015
    valve_percent: float = 60.0


def _snapshot(now_monotonic: float, reading: _Reading) -> WorldSnapshot:
    """Return the snapshot of a room whose TRVs stand still ``trv_offset`` off it."""
    room_temperature = LOSS_ROOM_TARGET - 0.8
    room = make_loss_room_snapshot(
        now_monotonic=now_monotonic,
        disturbance_shift_kelvin_per_min=reading.disturbance,
        cooling_residual_kelvin_per_min=reading.window_slope - reading.passive_slope,
        room_temperature=room_temperature,
    )
    evidence = room.thermal_evidence
    assert evidence is not None
    assert evidence.observer is not None
    reference = HeatingReference(
        disturbance_kelvin_per_min=0.0,
        heating_shortfall_kelvin_per_min=0.0,
        commanded_valve_percent=reading.valve_percent,
        learned=True,
    )
    return replace(
        room,
        temperature_slope=reading.slope,
        trvs={
            entity_id: replace(
                trv,
                valve_percent=reading.valve_percent,
                raw_temperature=room_temperature + reading.trv_offset,
                raw_temperature_drop_kelvin=reading.trv_drop,
            )
            for entity_id, trv in room.trvs.items()
        },
        thermal_evidence=replace(
            evidence,
            expected_passive_slope_kelvin_per_min=reading.passive_slope,
            cooling_window_slope_kelvin_per_min=reading.window_slope,
            observer=replace(evidence.observer, heating_reference=reference),
        ),
    )


def _pauses(reading: Callable[[int], _Reading], cycles: int) -> list[bool]:
    """Return per cycle whether the pause that began at 0 is still there."""
    state = PAUSED
    pauses: list[bool] = []
    for index in range(1, cycles + 1):
        state, _ = step_loss_watch(
            state, _snapshot(index * CYCLE_SECONDS, reading(index - 1))
        )
        pauses.append(state.missing_heat.phase is not an.FaultPhase.CLEAR)
    return pauses


warming_rooms = st.lists(
    st.builds(
        _Reading,
        window_slope=st.floats(0.005, 0.05),
        slope=st.none() | st.floats(0.0, 0.05),
        trv_offset=st.floats(-6.0, 6.0),
        trv_drop=st.none() | st.floats(0.0, 0.9),
        passive_slope=st.floats(-0.03, -0.0005),
        disturbance=st.floats(-0.05, 0.05),
        valve_percent=st.floats(1.0, 100.0),
    ),
    min_size=24,
    max_size=24,
)


@settings(max_examples=200, deadline=None)
@given(readings=warming_rooms)
def test_no_pause_outlasts_an_hour_in_a_room_that_has_warmed(
    readings: list[_Reading],
) -> None:
    """Two hours of cycles, each with a warming room and any TRV that holds its reading.

    The pause ends within the first hour, and none starts in the second one.
    """
    pauses = _pauses(lambda index: readings[index], len(readings))

    within_the_hour = round(HOUR_SECONDS / CYCLE_SECONDS)
    assert not any(pauses[within_the_hour - 1 :])


@pytest.mark.parametrize("window_slope", [0.003, 0.004])
def test_a_slowly_warming_room_ends_the_pause_as_well(window_slope: float) -> None:
    """Floor heating raises the room by 0.7 K at no more than 0.005 K/min."""
    assert not _pauses(lambda _: _Reading(window_slope), 12)[-1]


@pytest.mark.parametrize("window_slope", [-0.001, 0.0, 0.0011])
def test_a_room_that_only_holds_does_not_end_the_pause(window_slope: float) -> None:
    """One 0.1 K sensor step over the window is no warm-up."""
    assert all(_pauses(lambda _: _Reading(window_slope), 24))


def test_a_rise_from_before_the_outage_does_not_end_the_pause() -> None:
    """The window still holds the warm-up while the room already falls."""
    assert all(_pauses(lambda _: _Reading(0.01, slope=-0.008), 24))


def test_a_rise_next_to_a_radiator_that_went_cold_does_not_end_the_pause() -> None:
    """The room lives on stored heat, and its sensor has not stepped down yet."""
    assert all(_pauses(lambda _: _Reading(0.01, trv_offset=1.5, trv_drop=3.0), 24))


def test_the_pause_does_not_start_again_while_a_tight_room_warms() -> None:
    """The room warms by less than the margin over its passive rate of 0.0013 K/min."""
    pauses = _pauses(lambda _: _Reading(0.003, passive_slope=-0.0013), 48)

    ended = pauses.index(False)
    assert ended < 12
    assert not any(pauses[ended:])
