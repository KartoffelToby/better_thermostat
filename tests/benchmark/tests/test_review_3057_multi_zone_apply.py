"""A multi-zone run checks its per-TRV commands before it moves a valve."""

from __future__ import annotations

import pytest

from tests.benchmark.multi_zone_plant import MultiZonePlant, MultiZonePlantState
from tests.benchmark.multi_zone_runner import ZoneCase, _MultiZoneFacade


def _run() -> _MultiZoneFacade:
    case = ZoneCase(
        cold_loss_share=0.8,
        air_exchange=1.0,
        cold_rad_fraction=0.0,
        warm_rad_fraction=0.0,
        sensor_cold_weight=0.5,
        cold_trv_bias_K=0.0,
    )
    plant = MultiZonePlant(case.plant, MultiZonePlantState([19.0, 21.0], [30.0, 30.0]))
    return _MultiZoneFacade(plant, case, split=True)


def test_a_wrong_number_of_commands_moves_no_valve() -> None:
    """One command for two TRVs is rejected with every valve where it stood."""
    run = _run()
    run.apply(30.0, 20.0, 5.0, 0.0, None, True, valve_percent_per_trv=[20.0, 20.0])
    before = [actuator.applied_percent for actuator in run._actuators]

    with pytest.raises(ValueError, match="1 commands for 2 TRVs"):
        run.apply(30.0, 0.0, 5.0, 0.0, None, True, valve_percent_per_trv=[50.0])

    assert [actuator.applied_percent for actuator in run._actuators] == before
    assert len(run.valve_samples) == 1


def test_a_call_without_per_trv_commands_splits_the_groups_command() -> None:
    """Without an override the colder zone's TRV gets more of the command than the warmer one's."""
    run = _run()
    split = _run().valve_percents(40.0)

    run.apply(30.0, 40.0, 5.0, 0.0, None, True)

    assert [actuator.applied_percent for actuator in run._actuators] == split
    assert split[0] > split[1]
