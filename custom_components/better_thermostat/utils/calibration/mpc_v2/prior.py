"""Resolution of the plant prior MPC v2 runs on."""

from __future__ import annotations

from ..mpc_v2_internals.plant import PlantParams
from ..plant_preset import MpcV2PlantPreset
from .params import make_plant_prior
from .reid import MpcV2ReidData


def resolve_mpc_v2_plant_prior(
    preset: MpcV2PlantPreset,
    reid_result: MpcV2ReidData | None,
    *,
    heating_power: float | None,
    heat_loss_rate: float | None,
) -> PlantParams:
    """Return the plant prior for ``preset``.

    An explicit preset always wins. Under AUTO a validated offline
    re-identification result beats the heat-loss heuristic, which remains
    the fallback until the first accepted fit.
    """
    if preset == MpcV2PlantPreset.AUTO and reid_result is not None:
        return PlantParams(
            tau_room_min=reid_result.tau_room_minutes,
            gain_heater=reid_result.gain_heater,
        )
    return make_plant_prior(
        heating_power=heating_power, heat_loss_rate=heat_loss_rate, preset=preset
    )
