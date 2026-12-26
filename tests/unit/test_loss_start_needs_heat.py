"""With an open valve a sustained loss starts only when heat demonstrably arrives.

Both false losses in six days of a measured home came at the start of the
night setback: the valve opened, the boiler delivered nothing, and the
observer read the missing heat as a loss. An open valve alone says nothing
about heat. A TRV that warms or is hot does, and so does a room that falls
slower than it does by itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import (
    HeatingReference,
    WorldSnapshot,
)
from tests.factories import LOSS_ROOM_TARGET, make_loss_room_snapshot, step_loss_watch

CYCLE_SECONDS = 300.0
LEAKY_KELVIN_PER_MIN = -0.010
TIGHT_KELVIN_PER_MIN = -0.002
SHIFT_KELVIN_PER_MIN = -0.015
COLD = 0.5
HOT = 3.5
STEADY = 0.0
WARMING = 0.05
FAST_FALL = {"room_slope": -0.016, "cooling_residual": -0.006}
HELD = {"room_slope": 0.0, "cooling_residual": 0.002}

Watch = an.ParasiticLossWatch


def _room(
    now_monotonic: float,
    *,
    valve_percent: float | None,
    room_slope: float,
    cooling_residual: float,
    trv_excess: float = COLD,
    trv_slope: float = STEADY,
    trv_drop: float | None = 0.0,
    passive_slope: float = TIGHT_KELVIN_PER_MIN,
) -> WorldSnapshot:
    """Return a room 0.3 K below its target whose observer reads a loss.

    ``valve_percent`` is the opening in effect of the learned heating
    reference. Both TRVs stand ``trv_excess`` above the room, move at
    ``trv_slope`` and read ``trv_drop`` below their highest reading of the
    last hour.
    """
    room_temperature = LOSS_ROOM_TARGET - 0.3
    snapshot = make_loss_room_snapshot(
        now_monotonic=now_monotonic,
        disturbance_shift_kelvin_per_min=SHIFT_KELVIN_PER_MIN,
        cooling_residual_kelvin_per_min=cooling_residual,
        room_temperature=room_temperature,
    )
    evidence = snapshot.thermal_evidence
    assert evidence is not None
    assert evidence.observer is not None
    return replace(
        snapshot,
        temperature_slope=room_slope,
        trvs={
            entity_id: replace(
                trv,
                valve_percent=valve_percent,
                raw_temperature=room_temperature + trv_excess,
                raw_temperature_slope_kelvin_per_min=trv_slope,
                raw_temperature_drop_kelvin=trv_drop,
            )
            for entity_id, trv in snapshot.trvs.items()
        },
        thermal_evidence=replace(
            evidence,
            expected_passive_slope_kelvin_per_min=passive_slope,
            cooling_window_slope_kelvin_per_min=room_slope,
            observer=replace(
                evidence.observer,
                heating_reference=HeatingReference(
                    disturbance_kelvin_per_min=0.0,
                    heating_shortfall_kelvin_per_min=0.0,
                    commanded_valve_percent=valve_percent,
                    learned=True,
                ),
            ),
        ),
    )


def _watches(room_at: Callable[[float], WorldSnapshot]) -> list[Watch]:
    """Step the anomaly region through 30 minutes of one constant room."""
    state = an.AnomalyState()
    watches: list[Watch] = []
    for index in range(1, 7):
        state, watch = step_loss_watch(state, room_at(index * CYCLE_SECONDS))
        watches.append(watch)
    return watches


@pytest.mark.parametrize("signature", [FAST_FALL, HELD], ids=["falls", "held"])
def test_an_open_valve_without_a_sign_of_heat_starts_no_loss(
    signature: dict[str, float],
) -> None:
    """Neither signature starts a loss, and the watch says it does not judge."""
    assert set(_watches(partial(_room, valve_percent=60.0, **signature))) == {
        Watch.PAUSED
    }


@pytest.mark.parametrize("signature", [FAST_FALL, HELD], ids=["falls", "held"])
@pytest.mark.parametrize(
    "sign", [{"trv_slope": WARMING}, {"trv_excess": HOT}], ids=["warming", "hot"]
)
def test_a_radiator_that_gives_off_heat_lets_a_loss_start(
    signature: dict[str, float], sign: dict[str, float]
) -> None:
    """One sign of heat is enough: the same room is checked and found."""
    watches = _watches(partial(_room, valve_percent=60.0, **signature, **sign))

    assert watches[0] is Watch.CHECKING
    assert watches[-1] is Watch.DETECTED


def test_a_room_that_falls_slower_than_by_itself_lets_a_loss_start() -> None:
    """A TRV can read a hot radiator as cold; the held room proves the heat."""
    watches = _watches(
        partial(_room, valve_percent=60.0, passive_slope=LEAKY_KELVIN_PER_MIN, **HELD)
    )

    assert watches[0] is Watch.CHECKING
    assert watches[-1] is Watch.DETECTED


STANDING_SIGNS = [
    pytest.param({"trv_excess": HOT}, id="hot"),
    pytest.param({"passive_slope": LEAKY_KELVIN_PER_MIN}, id="falls_slower"),
]


@pytest.mark.parametrize("sign", STANDING_SIGNS)
def test_a_radiator_that_has_cooled_down_starts_no_loss(sign: dict[str, float]) -> None:
    """What still stands hot, or fell slowly over the last hour, is stored heat."""
    watches = _watches(partial(_room, valve_percent=60.0, trv_drop=1.0, **HELD, **sign))

    assert set(watches) == {Watch.PAUSED}


@pytest.mark.parametrize("sign", STANDING_SIGNS)
@pytest.mark.parametrize("trv_drop", [0.6, None], ids=["one_step", "unknown"])
def test_one_step_of_a_coarse_trv_hides_no_loss(
    sign: dict[str, float], trv_drop: float | None
) -> None:
    """The measured TRVs report 0.6 K steps, and one step down is no cooling."""
    watches = _watches(
        partial(_room, valve_percent=60.0, trv_drop=trv_drop, **HELD, **sign)
    )

    assert watches[-1] is Watch.DETECTED


def test_a_radiator_that_warms_again_after_it_cooled_lets_a_loss_start() -> None:
    """The heat that arrives now counts, whatever the radiator did before."""
    watches = _watches(
        partial(_room, valve_percent=60.0, trv_drop=5.0, trv_slope=WARMING, **HELD)
    )

    assert watches[-1] is Watch.DETECTED


def test_one_radiator_that_stays_hot_next_to_one_that_cooled_is_heat() -> None:
    """The room gets heat from the other radiator."""

    def _room_with_one_cooled_trv(now_monotonic: float) -> WorldSnapshot:
        room = _room(now_monotonic, valve_percent=60.0, trv_excess=HOT, **HELD)
        trvs = dict(room.trvs)
        first = next(iter(trvs))
        trvs[first] = replace(trvs[first], raw_temperature_drop_kelvin=3.0)
        return replace(room, trvs=trvs)

    assert _watches(_room_with_one_cooled_trv)[-1] is Watch.DETECTED


@pytest.mark.parametrize("valve_percent", [0.0, None], ids=["shut", "unknown"])
def test_without_an_open_valve_a_fast_fall_is_found_with_cold_radiators(
    valve_percent: float | None,
) -> None:
    """Nobody asked for heat, so none is missing: the room's own fall decides."""
    watches = _watches(partial(_room, valve_percent=valve_percent, **FAST_FALL))

    assert watches[0] is Watch.CHECKING
    assert watches[-1] is Watch.DETECTED


@settings(max_examples=100, deadline=None)
@given(
    excesses=st.lists(
        st.floats(min_value=2.0, max_value=4.0), min_size=12, max_size=60
    ),
    signature=st.sampled_from([FAST_FALL, HELD]),
)
def test_a_found_loss_ignores_a_reading_that_wavers_around_hot(
    excesses: list[float], signature: dict[str, float]
) -> None:
    """The rule gates the start: a found loss ends by its own evidence only."""
    state = an.AnomalyState(
        parasitic_loss=an.FaultSlot(phase=an.FaultPhase.ACTIVE, active_since=0.0)
    )
    for index, excess in enumerate(excesses, start=1):
        state, watch = step_loss_watch(
            state,
            _room(
                index * CYCLE_SECONDS,
                valve_percent=60.0,
                trv_excess=excess,
                **signature,
            ),
        )
        assert watch is Watch.DETECTED
        assert state.parasitic_loss.phase is an.FaultPhase.ACTIVE
