"""Resolution of the plant prior MPC v2 runs on."""

from __future__ import annotations

from ..mpc_v2_internals.plant import PlantParams
from ..plant_preset import MpcV2PlantPreset
from .params import AUTO_START_TAU_ROOM_MIN, make_plant_prior
from .reid import MpcV2ReidData


def resolve_mpc_v2_plant_prior(
    preset: MpcV2PlantPreset, reid_result: MpcV2ReidData | None
) -> PlantParams:
    """Return the plant prior for ``preset``.

    An explicit preset always wins. Under AUTO a validated offline
    re-identification result is the room model; until the first one is
    accepted the room time constant is :data:`AUTO_START_TAU_ROOM_MIN`.
    """
    if preset != MpcV2PlantPreset.AUTO:
        return make_plant_prior(preset=preset)
    if reid_result is not None:
        return PlantParams(
            tau_room_min=reid_result.tau_room_minutes,
            gain_heater=reid_result.gain_heater,
        )
    return PlantParams(tau_room_min=AUTO_START_TAU_ROOM_MIN)
