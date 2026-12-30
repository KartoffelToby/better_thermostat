"""The binary sensors are the room's findings, and they are primary entities.

A finding is what a user acts on, so it is listed under the device's sensors
and not among its diagnostics. The observer's momentary readings are no
findings and have no binary sensor; the sustained heat loss is one sensor
on the sensor platform that also says why its detector is silent.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from custom_components.better_thermostat import binary_sensor as binary_sensor_platform
from custom_components.better_thermostat.binary_sensor import (
    BetterThermostatNoHeatDeliveryBinarySensor,
    BetterThermostatSuspectedOpenWindowBinarySensor,
    BetterThermostatValveStuckOpenBinarySensor,
    async_setup_entry,
)
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION_MODE,
    CalibrationMode,
)
from tests.factories import ThermostatStandIn, trv_record

FINDINGS = [
    BetterThermostatSuspectedOpenWindowBinarySensor,
    BetterThermostatNoHeatDeliveryBinarySensor,
    BetterThermostatValveStuckOpenBinarySensor,
]


def _climate(*modes: CalibrationMode | None) -> ThermostatStandIn:
    """Build a thermostat stand-in whose TRVs run the given calibration modes."""
    bt = ThermostatStandIn()
    bt.unique_id = "bt_1"
    bt.real_trvs = {
        f"climate.trv_{index}": trv_record(
            entity_id=f"climate.trv_{index}", advanced={CONF_CALIBRATION_MODE: mode}
        )
        for index, mode in enumerate(modes)
    }
    bt.device_info = dict[str, str]()
    bt._available = True
    bt.preset_modes = ["none", "eco"]
    bt.clock = MagicMock(monotonic=lambda: 1000.0)
    return bt


async def _set_up(bt: ThermostatStandIn) -> tuple[list[object], list[str]]:
    """Run the platform setup and return the sensors and the claimed unique ids."""
    entry = MagicMock()
    entry.runtime_data.climate = bt
    add_entities = MagicMock()
    claimed: list[str] = []

    def _claim(_registry, _entry, _platform, unique_ids, _bt) -> None:
        claimed.extend(unique_ids)

    with (
        patch.object(binary_sensor_platform.er, "async_get", MagicMock()),
        patch.object(
            binary_sensor_platform, "remove_unclaimed_registry_entries", _claim
        ),
        patch.object(binary_sensor_platform, "async_normalize_bt_entity_ids"),
    ):
        await async_setup_entry(MagicMock(), entry, add_entities)
    return list(add_entities.call_args.args[0]), claimed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "modes",
    [(CalibrationMode.MPC_V2_CALIBRATION,), (CalibrationMode.PID_CALIBRATION,), ()],
    ids=["mpc_v2", "pid", "no_trv"],
)
async def test_every_room_gets_the_three_findings_and_nothing_else(modes) -> None:
    """A room on MPC v2 gets no observer binary sensors on top of the findings.

    The registry entries of the removed observer sensors are not claimed, so
    an installation that had them loses them on its next start.
    """
    sensors, claimed = await _set_up(_climate(*modes))

    assert [type(sensor) for sensor in sensors] == FINDINGS
    assert claimed == [
        "bt_1_suspected_open_window",
        "bt_1_no_heat_delivery",
        "bt_1_valve_stuck_open",
    ]


@pytest.mark.parametrize("finding", FINDINGS)
def test_a_finding_is_a_primary_entity(finding) -> None:
    """A finding is listed with the device's sensors, not with its diagnostics."""
    assert finding(_climate()).entity_category is None
