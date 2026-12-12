"""Sanity tests for the plant model."""

from __future__ import annotations

import math

import pytest

from tests.benchmark.plant import (
    PlantParams,
    PlantState,
    TwoStatePlant,
    heat_to_hold_warmer_K,
    holding_state,
    steady_loss_rate_per_min,
    wall_temperature_at_rest,
)

# An RC2 room with a time constant of 480 min.
_RC2_ROOM = PlantParams(
    tau_room_min=480.0,
    tau_rad_min=15.0,
    gain_heater=2.0,
    coupling_rad_room=1.0,
    T_water=65.0,
)


def test_plant_warms_with_full_valve():
    """A fully open valve heats both radiator and room over 30 min."""
    plant = TwoStatePlant(_RC2_ROOM, PlantState(T_room=18.0, T_rad=18.0))
    # Run 30 minutes at fully open valve, mild outdoor.
    for _ in range(60):
        plant.step(dt_s=30.0, u=1.0, T_outdoor=5.0)
    assert plant.state.T_room > 18.5, (
        f"Room should warm with full valve, got {plant.state.T_room:.3f}"
    )
    assert plant.state.T_rad > plant.state.T_room, (
        "Radiator should be hotter than room when heating"
    )


def test_plant_cools_without_heat():
    """Without heat input the room cools toward the outdoor temperature."""
    plant = TwoStatePlant(_RC2_ROOM, PlantState(T_room=22.0, T_rad=22.0))
    for _ in range(120):  # 1 h
        plant.step(dt_s=30.0, u=0.0, T_outdoor=0.0)
    assert plant.state.T_room < 22.0, (
        f"Room should cool without heat input, got {plant.state.T_room:.3f}"
    )


def test_plant_settles_at_outdoor_without_heat():
    """After many time constants, the room equilibrates to outdoor."""
    plant = TwoStatePlant(_RC2_ROOM, PlantState(T_room=22.0, T_rad=22.0))
    # Run many time constants without heat — should approach outdoor.
    # tau_room is 480 min, so ~5 e-folds in 40 h to be safe.
    for _ in range(5000):  # ~42 h with 30s steps
        plant.step(dt_s=30.0, u=0.0, T_outdoor=5.0)
    assert abs(plant.state.T_room - 5.0) < 1.0, (
        f"After long cooling room should approach outdoor=5C, got {plant.state.T_room:.3f}"
    )


def test_plant_zero_dt_is_noop():
    """A step with ``dt_s == 0`` must leave state unchanged."""
    plant = TwoStatePlant(_RC2_ROOM, PlantState(T_room=20.0, T_rad=20.0))
    before = (plant.state.T_room, plant.state.T_rad)
    plant.step(dt_s=0.0, u=1.0, T_outdoor=0.0)
    assert (plant.state.T_room, plant.state.T_rad) == before


def test_plant_params_reject_non_positive_gain_and_coupling():
    """Zero or negative heater gain / radiator coupling fail at construction."""
    with pytest.raises(ValueError):
        PlantParams(gain_heater=0.0)
    with pytest.raises(ValueError):
        PlantParams(coupling_rad_room=-1.0)


def test_plant_params_reject_non_finite_values():
    """NaN or infinite parameters fail at construction."""
    with pytest.raises(ValueError):
        PlantParams(gain_heater=float("nan"))
    with pytest.raises(ValueError):
        PlantParams(tau_room_min=float("inf"))


def test_plant_params_reject_non_positive_wall_coupling_in_rc3():
    """RC3 mode requires a positive room-wall coupling."""
    with pytest.raises(ValueError):
        PlantParams(tau_wall_min=900.0, r_room_wall=0.0)


def test_heat_to_room_is_the_radiator_term_of_the_room_balance():
    """The reported heat rate is coupling × (T_rad − T_room) / tau_room."""
    params = PlantParams(tau_room_min=200.0, coupling_rad_room=0.8)
    plant = TwoStatePlant(params, PlantState(T_room=20.0, T_rad=45.0))
    assert plant.heat_to_room_K_per_min == pytest.approx(0.8 * 25.0 / 200.0)


def test_a_room_its_radiator_cannot_hold_starts_where_the_open_valve_leaves_it() -> (
    None
):
    """Where holding would need the radiator above the flow, the valve is open and the room cooler."""
    params = PlantParams(
        tau_room_min=600.0,
        tau_rad_min=25.0,
        gain_heater=9.0,
        coupling_rad_room=0.3,
        T_water=45.0,
        tau_wall_min=4000.0,
        r_room_wall=6.0,
    )
    state, u = holding_state(params, 21.0, -5.0)
    assert u == 1.0
    assert state.T_room < 21.0
    assert state.T_rad < params.T_water
    plant = TwoStatePlant(params, state)
    after = plant.step(30.0, 1.0, -5.0)
    assert after.T_room == pytest.approx(state.T_room, abs=1e-9)
    assert after.T_rad == pytest.approx(state.T_rad, abs=1e-9)


_WALLED_ROOM = PlantParams(tau_room_min=200.0, r_room_wall=0.8, tau_wall_min=3000.0)
_BARE_ROOM = PlantParams(tau_room_min=200.0, tau_wall_min=0.0)


@pytest.mark.parametrize("room", [_WALLED_ROOM, _BARE_ROOM], ids=["rc3", "rc2"])
def test_the_steady_loss_rate_holds_the_room_where_the_wall_rests(
    room: PlantParams,
) -> None:
    """The steady loss per K is what the room passes on with the wall at rest."""
    T_room, T_outdoor = 21.0, 1.0
    if room.tau_wall_min > 0.0:
        T_wall = wall_temperature_at_rest(room.r_room_wall, T_room, T_outdoor)
        loss = room.r_room_wall * (T_room - T_wall) / room.tau_room_min
    else:
        loss = (T_room - T_outdoor) / room.tau_room_min
    assert steady_loss_rate_per_min(room) * (T_room - T_outdoor) == pytest.approx(loss)


@pytest.mark.parametrize("room", [_WALLED_ROOM, _BARE_ROOM], ids=["rc3", "rc2"])
@pytest.mark.parametrize("duration_min", [60.0, 1440.0, 10080.0])
def test_the_heat_to_hold_a_room_warmer_charges_the_wall(
    room: PlantParams, duration_min: float
) -> None:
    """The yardstick is the air's kelvin plus the room's extra loss with the wall following.

    The room is held 1 K above a state at rest, and the wall's excess
    follows it in small steps of the plant's own wall equation.
    """
    step_min = 0.25
    heat, wall_excess = 1.0, 0.0
    for _ in range(int(duration_min / step_min)):
        if room.tau_wall_min > 0.0:
            heat += (
                room.r_room_wall * (1.0 - wall_excess) / room.tau_room_min * step_min
            )
            wall_excess += (
                (room.r_room_wall * (1.0 - wall_excess) - wall_excess)
                / room.tau_wall_min
                * step_min
            )
        else:
            heat += step_min / room.tau_room_min
    assert heat_to_hold_warmer_K(room, duration_min) == pytest.approx(heat, rel=1e-3)


def test_the_heat_to_hold_a_room_warmer_tends_to_the_steady_loss() -> None:
    """Once the wall has followed, each further minute costs the steady loss rate."""
    late = heat_to_hold_warmer_K(_WALLED_ROOM, 2e6 + 1.0) - heat_to_hold_warmer_K(
        _WALLED_ROOM, 2e6
    )
    assert late == pytest.approx(steady_loss_rate_per_min(_WALLED_ROOM))
    assert heat_to_hold_warmer_K(_WALLED_ROOM, 0.0) == 1.0
    assert math.isclose(heat_to_hold_warmer_K(_BARE_ROOM, 200.0), 2.0, rel_tol=1e-12)
