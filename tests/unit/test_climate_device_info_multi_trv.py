"""The device entry of a BT instance that manages more than one TRV.

The via link is single-valued, so it cannot name every valve of a multi-TRV
setup. Every entity of the instance registers the device through
``device_info``; if that info named the first valve, each platform setup would
write the link back after startup cleared it. The info therefore clears the
link explicitly: ``None`` clears it, an omitted value leaves it unchanged.
"""

from unittest.mock import MagicMock, patch

from custom_components.better_thermostat.climate import BetterThermostat
from tests.factories import ThermostatStandIn, make_entity_registry, make_registry_entry

_CLIMATE = "custom_components.better_thermostat.climate"


def _bt(all_trvs):
    bt = ThermostatStandIn()
    bt.unique_id = "bt_uid"
    bt.device_name = "Test BT"
    bt.model = "SEA801-Zigbee/SEA802-Zigbee"
    bt.all_trvs = all_trvs
    bt.hass = MagicMock()
    bt._main_trv_device_id = BetterThermostat._main_trv_device_id.__get__(bt)
    return bt


def _read_device_info(bt):
    er_reg = make_entity_registry(
        make_registry_entry("climate.trv_a", device_id="trv_a_device"),
        make_registry_entry("climate.trv_b", device_id="trv_b_device"),
    )
    device = MagicMock()
    device.id = "trv_a_device"
    device.identifiers = {("mqtt", "0xa")}
    dr_reg = MagicMock()
    dr_reg.async_get.return_value = device
    with (
        patch(f"{_CLIMATE}.er.async_get", return_value=er_reg),
        patch(f"{_CLIMATE}.dr.async_get", return_value=dr_reg),
    ):
        getter = BetterThermostat.device_info.fget
        assert getter is not None
        return getter(bt)


def test_device_info_clears_the_link_for_a_multi_trv_setup():
    """Two valves leave no single device to hang the BT device under."""
    info = _read_device_info(_bt([{"trv": "climate.trv_a"}, {"trv": "climate.trv_b"}]))

    assert info.as_dict()["via_device_id"] is None
