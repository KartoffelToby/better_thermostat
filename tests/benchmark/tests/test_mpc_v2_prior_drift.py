"""Drift guards binding the fixed-prior MPC v2 rows to production.

On the AUTO preset production runs MPC v2 on the prior
``resolve_mpc_v2_plant_prior`` returns without a re-identification result
until a fit is accepted. The ``mpc_v2+cold_start`` row resolves its prior
through the same function, so these tests fail when the row stops following
it.
"""

from __future__ import annotations

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2PlantPreset,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.params import (
    AUTO_START_TAU_ROOM_MIN,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.prior import (
    resolve_mpc_v2_plant_prior,
)
from tests.benchmark.adapters.mpc_v2_adapter import MpcV2Adapter
from tests.benchmark.runner import ADAPTER_FACTORIES


def test_cold_start_row_uses_the_shipped_auto_prior():
    """The row's plant is the AUTO prior without a re-identification."""
    adapter = ADAPTER_FACTORIES["mpc_v2+cold_start"]()
    assert isinstance(adapter, MpcV2Adapter)

    assert adapter.name == "mpc_v2+cold_start"
    assert adapter._params.plant == resolve_mpc_v2_plant_prior(
        MpcV2PlantPreset.AUTO, None
    )
    assert adapter._params.plant.tau_room_min == AUTO_START_TAU_ROOM_MIN


def test_prior480_row_keeps_the_input_free_prior():
    """The ``mpc_v2+prior480`` row starts from ``make_plant_prior()``."""
    adapter = ADAPTER_FACTORIES["mpc_v2+prior480"]()
    assert isinstance(adapter, MpcV2Adapter)

    assert adapter.name == "mpc_v2+prior480"
    assert adapter._params.plant == make_plant_prior()


def test_plant_argument_replaces_the_prior():
    """An explicit plant reaches the controller parameters as a private copy."""
    plant = make_plant_prior(preset=MpcV2PlantPreset.SMALL_ROOM)

    adapter = MpcV2Adapter(plant=plant)

    assert adapter._params.plant == plant
    assert adapter._params.plant is not plant
