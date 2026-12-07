"""Drift guards binding the cold-start MPC v2 row to the shipped prior.

Production resolves the MPC v2 plant prior on the AUTO preset by passing the
entity's learned heating power and heat-loss rate to ``make_plant_prior``.
Before anything is learned those are the trackers' initial values. The
``mpc_v2+cold_start`` row reads the same initial values, so these tests fail
when the entity stops starting from the tracker defaults or when the prior
starts to depend on an input the row does not follow.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from homeassistant.const import UnitOfTemperature

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.containers import BtConfig
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2PlantPreset,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.state_manager import StateManager
from custom_components.better_thermostat.utils.thermal_learning import (
    HeatingPowerTracker,
    HeatLossTracker,
)
from tests.benchmark.adapters.mpc_v2_adapter import MpcV2Adapter
from tests.benchmark.runner import ADAPTER_FACTORIES

_SHIPPED_COLD_START_TAU_ROOM_MINUTES = 1500.0


def _fresh_thermostat() -> BetterThermostat:
    """Build a thermostat the way the integration does, before it learns."""
    return BetterThermostat(
        config=BtConfig(sensor_entity_id="sensor.room_temperature"),
        trv_configs=[],
        min_target_temperature=None,
        max_target_temperature=None,
        target_temperature_step=None,
        enabled_presets=None,
        unit=UnitOfTemperature.CELSIUS,
        unique_id="prior_drift",
        state_mgr=StateManager(MagicMock(), "prior_drift"),
        device_class=None,
        state_class=None,
    )


def test_cold_start_row_uses_the_shipped_auto_prior():
    """The row's plant is the AUTO prior built from the tracker defaults."""
    adapter = ADAPTER_FACTORIES["mpc_v2+cold_start"]()
    assert isinstance(adapter, MpcV2Adapter)

    expected = make_plant_prior(
        heating_power=HeatingPowerTracker().heating_power,
        heat_loss_rate=HeatLossTracker().heat_loss_rate,
        preset=MpcV2PlantPreset.AUTO,
    )

    assert adapter.name == "mpc_v2+cold_start"
    assert adapter._params.plant == expected
    assert adapter._params.plant.tau_room_min == _SHIPPED_COLD_START_TAU_ROOM_MINUTES


def test_fresh_thermostat_starts_from_the_tracker_defaults():
    """A new entity hands the prior the trackers' initial learned values."""
    thermostat = _fresh_thermostat()

    assert thermostat.heat_loss_rate == HeatLossTracker().heat_loss_rate
    assert thermostat.heating_power == HeatingPowerTracker().heating_power


def test_plant_prior_ignores_heating_power():
    """The prior depends on the heat-loss rate only.

    The cold-start row passes the heating-power default without following
    it further. If the prior starts to use heating power, this fails and the
    row has to follow the learned value as well.
    """
    heat_loss_rate = HeatLossTracker().heat_loss_rate

    low = make_plant_prior(
        heating_power=0.005, heat_loss_rate=heat_loss_rate, preset=MpcV2PlantPreset.AUTO
    )
    high = make_plant_prior(
        heating_power=0.05, heat_loss_rate=heat_loss_rate, preset=MpcV2PlantPreset.AUTO
    )

    assert low == high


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
