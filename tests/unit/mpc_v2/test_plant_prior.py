"""Tests for the plant prior each MPC v2 room size runs."""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import PLANT_PRESETS
from custom_components.better_thermostat.utils.calibration.mpc_v2.params import (
    AUTO_ROOM_SIZE,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    DEFAULT_FLOW_TEMPERATURE,
    MpcV2PlantPreset,
)


@pytest.mark.parametrize("preset", [MpcV2PlantPreset.AUTO, None])
def test_auto_runs_the_medium_room_model(preset: MpcV2PlantPreset | None) -> None:
    plant = make_plant_prior(preset)

    assert AUTO_ROOM_SIZE == MpcV2PlantPreset.MEDIUM_ROOM
    assert plant == PLANT_PRESETS[MpcV2PlantPreset.MEDIUM_ROOM]
    assert plant.tau_room_min == 480.0
    assert plant.T_water == DEFAULT_FLOW_TEMPERATURE


@pytest.mark.parametrize("preset", [*PLANT_PRESETS, MpcV2PlantPreset.AUTO])
def test_each_prior_is_an_independent_copy(preset: MpcV2PlantPreset) -> None:
    plant = make_plant_prior(preset)
    plant.tau_room_min = 1.0

    assert make_plant_prior(preset).tau_room_min != 1.0


@pytest.mark.parametrize("preset", list(PLANT_PRESETS))
def test_a_room_size_runs_its_own_prior(preset: MpcV2PlantPreset) -> None:
    assert make_plant_prior(preset) == PLANT_PRESETS[preset]
