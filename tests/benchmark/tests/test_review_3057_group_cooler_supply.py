"""The holding state of a TRV group whose supply is colder than the room.

As for one radiator (``plant.holding_state``): water colder than the
radiators takes heat out of them, so opening the valves cools a room that
gains more than it loses.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.benchmark.actuator import ActuatorParams
from tests.benchmark.multi_trv_plant import (
    MultiTrvPlant,
    MultiTrvPlantParams,
    TrvGroup,
    group_holding_state,
)

#: Three equal radiators with a coupling of 1 in total.
_GROUP = TrvGroup(
    MultiTrvPlantParams(
        n_trvs=3,
        tau_room_min=240.0,
        tau_rad_min=15.0,
        gain_heaters=[0.5, 0.5, 0.5],
        coupling_rad_room=[1 / 3, 1 / 3, 1 / 3],
    ),
    (ActuatorParams(), ActuatorParams(), ActuatorParams()),
)
_OUTDOOR = 10.0
#: Gains worth 12 K at rest against a 10 K loss to outdoor at 20 °C.
_GAINS_K_PER_MIN = 0.05


def test_a_shared_command_to_colder_water_holds_a_room_that_gains_too_much() -> None:
    """Every TRV half open to 10 °C water keeps the radiators at 18 °C and the room at 20 °C."""
    state, commands = group_holding_state(
        _GROUP, 20.0, _OUTDOOR, flow_temperature=10.0, Q_K_per_min=_GAINS_K_PER_MIN
    )

    assert commands == pytest.approx((50.0, 50.0, 50.0))
    assert state.T_room == 20.0
    assert state.T_rads == pytest.approx([18.0, 18.0, 18.0])
    plant = MultiTrvPlant(_GROUP.plant, replace(state, T_rads=list(state.T_rads)))
    for _ in range(240):
        plant.step(
            30.0,
            [command / 100.0 for command in commands],
            _OUTDOOR,
            Q_K_per_min=_GAINS_K_PER_MIN,
            flow_temperature=10.0,
        )
    assert plant.state.T_room == pytest.approx(20.0, abs=1e-9)
    assert plant.state.T_rads == pytest.approx([18.0, 18.0, 18.0], abs=1e-9)


def test_gains_the_open_valves_cannot_remove_leave_the_room_above_the_target() -> None:
    """Where the fully open valves cool too little, the room starts where they leave it."""
    state, commands = group_holding_state(
        _GROUP, 20.0, _OUTDOOR, flow_temperature=10.0, Q_K_per_min=0.08
    )

    assert commands == (100.0, 100.0, 100.0)
    assert 20.0 < state.T_room < _OUTDOOR + 0.08 * _GROUP.plant.tau_room_min


def test_a_supply_colder_than_the_resting_room_keeps_the_valves_shut() -> None:
    """Below a target neither end reaches, the room starts at the nearer end: the closed valves."""
    state, commands = group_holding_state(_GROUP, 20.0, _OUTDOOR, flow_temperature=5.0)

    assert commands == (0.0, 0.0, 0.0)
    assert state.T_room == pytest.approx(_OUTDOOR)
