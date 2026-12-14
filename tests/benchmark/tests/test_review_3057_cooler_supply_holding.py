"""The holding state of one radiator whose supply is colder than the room.

The integrator lets water colder than the radiator take heat out of it
(``plant.TwoStatePlant.step``), so a room that gains more than it loses can
be held by an open valve.
"""

from __future__ import annotations

import pytest

from tests.benchmark.plant import PlantParams, TwoStatePlant, holding_state

_ROOM = PlantParams()
_OUTDOOR = 10.0
#: Gains worth 12 K at rest against a 10 K loss to outdoor at 20 °C.
_GAINS_K_PER_MIN = 0.05


def test_a_supply_colder_than_the_radiator_holds_a_room_that_gains_too_much() -> None:
    """A valve half open to 10 °C water keeps the radiator at 18 °C and the room at 20 °C."""
    state, u = holding_state(
        _ROOM, 20.0, _OUTDOOR, flow_temperature=10.0, Q_K_per_min=_GAINS_K_PER_MIN
    )

    assert u == pytest.approx(0.5)
    assert state.T_room == 20.0
    assert state.T_rad == pytest.approx(18.0)
    plant = TwoStatePlant(_ROOM, state)
    for _ in range(240):
        plant.step(
            30.0, u, _OUTDOOR, Q_K_per_min=_GAINS_K_PER_MIN, flow_temperature=10.0
        )
    assert plant.state.T_room == pytest.approx(20.0, abs=1e-9)
    assert plant.state.T_rad == pytest.approx(18.0, abs=1e-9)


def test_gains_the_open_valve_cannot_remove_leave_the_room_above_the_target() -> None:
    """Where the fully open valve cools too little, the room starts where it leaves it."""
    state, u = holding_state(
        _ROOM, 20.0, _OUTDOOR, flow_temperature=10.0, Q_K_per_min=0.08
    )

    assert u == 1.0
    assert 20.0 < state.T_room < _OUTDOOR + 0.08 * _ROOM.tau_room_min


def test_a_supply_colder_than_the_resting_room_keeps_the_valve_shut() -> None:
    """Below a target neither end reaches, the room starts at the nearer end: the closed valve."""
    state, u = holding_state(_ROOM, 20.0, _OUTDOOR, flow_temperature=5.0)

    assert u == 0.0
    assert state.T_room == pytest.approx(_OUTDOOR)


def test_a_radiator_that_would_sit_at_the_flow_temperature_gets_the_open_valve() -> (
    None
):
    """No valve fraction keeps a radiator at the flow temperature while it heats the room."""
    state, u = holding_state(_ROOM, 20.0, _OUTDOOR, flow_temperature=30.0)

    assert u == 1.0
    assert _OUTDOOR < state.T_room < 20.0


def test_a_room_at_rest_with_water_at_its_temperature_is_held() -> None:
    """Room, outdoor and water at one temperature are a steady state at the target."""
    state, u = holding_state(_ROOM, 20.0, 20.0, flow_temperature=20.0)

    assert u == 0.0
    assert (state.T_room, state.T_rad) == (20.0, 20.0)
