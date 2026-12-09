"""Sanity tests for the plant model."""

from __future__ import annotations

import pytest

from tests.benchmark.plant import PlantParams, PlantState, TwoStatePlant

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
