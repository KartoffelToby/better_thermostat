"""The ESPHome adapter adopts a valve number only where its zone is certain.

The author of an ESPHome node names its entities and may put several heating
zones on one device. The registry entries below carry what Home Assistant's
ESPHome integration registers: no translation key, and the name from the
node's configuration as the original name.
"""

import importlib
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.adapters import delegate, esphome
from custom_components.better_thermostat.adapters.base import DeviceChannels
from custom_components.better_thermostat.utils.const import CalibrationOutput
from tests.factories import (
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    trv_record,
)

ENTITY_ID = "climate.node_zone_1"
OTHER_CLIMATE = "climate.node_zone_2"
VALVE = "number.node_valve_position"
NODE = "node_device"
SUB_DEVICE = "node_sub_device"


def _entry(entity_id, name=None, **fields):
    """Return a registry entry as the ESPHome integration registers it."""
    return make_registry_entry(
        entity_id,
        platform=fields.pop("platform", "esphome"),
        device_id=fields.pop("device_id", NODE),
        original_name=name,
        **fields,
    )


CLIMATE_ENTRY = _entry(ENTITY_ID, "Zone 1")
VALVE_ENTRY = _entry(VALVE, "Valve position", unit_of_measurement="%")
OTHER_CLIMATE_ENTRY = _entry(OTHER_CLIMATE, "Zone 2")


@pytest.fixture
def registered():
    """Return a function that puts entries into the patched registries."""
    entity_registry = MagicMock()
    device_registry = MagicMock()
    device_registry.async_get.return_value = None
    with (
        patch.object(er, "async_get", side_effect=lambda _hass: entity_registry()),
        patch(
            "custom_components.better_thermostat.utils.helpers.dr.async_get",
            return_value=device_registry,
        ),
    ):

        def register(*entries):
            registry = make_entity_registry(*entries)
            entity_registry.return_value = registry

        yield register


def _host(calibration=CalibrationOutput.DIRECT_VALVE_BASED):
    """Build a thermostat holding one TRV served by the ESPHome adapter."""
    host = ThermostatStandIn()
    host.device_name = "Test BT"
    host.context = None
    host.hass = MagicMock()
    host.hass.services.async_call = AsyncMock(return_value=None)
    trv = trv_record(entity_id=ENTITY_ID, adapter=esphome)
    trv.calibration = calibration
    host.real_trvs = {ENTITY_ID: trv}
    return host


async def test_a_single_zone_offers_and_adopts_its_valve(registered):
    """One climate entity and one valve number belong together."""
    registered(CLIMATE_ENTRY, VALVE_ENTRY)
    host = _host()

    assert await esphome.get_info(host, ENTITY_ID) == DeviceChannels(
        offset_write=False, valve_write=True
    )
    await esphome.init(host, ENTITY_ID)

    trv = host.real_trvs[ENTITY_ID]
    assert trv.valve_position_entity == VALVE
    assert trv.capabilities().supports_valve_write is True


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(OTHER_CLIMATE_ENTRY, id="second climate"),
        pytest.param(
            _entry(OTHER_CLIMATE, "Zone 2", disabled_by=er.RegistryEntryDisabler.USER),
            id="second climate disabled",
        ),
        pytest.param(_entry("number.node_valve_2", "Valve position 2"), id="valve"),
    ],
)
@pytest.mark.parametrize(
    ("calibration", "level"),
    [
        (CalibrationOutput.DIRECT_VALVE_BASED, logging.WARNING),
        (CalibrationOutput.TARGET_TEMP_BASED, logging.DEBUG),
    ],
)
async def test_an_uncertain_zone_gets_no_valve(
    registered, caplog, extra, calibration, level
):
    """Several climates or valves on a device leave the valve untouched."""
    registered(CLIMATE_ENTRY, VALVE_ENTRY, extra)
    host = _host(calibration)
    caplog.set_level(logging.DEBUG)

    assert (await esphome.get_info(host, ENTITY_ID)).valve_write is False
    caplog.clear()
    await esphome.init(host, ENTITY_ID)

    assert host.real_trvs[ENTITY_ID].valve_position_entity is None
    refusals = [r for r in caplog.records if "cannot tell which valve" in r.message]
    assert [r.levelno for r in refusals] == [level]


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param(
            (CLIMATE_ENTRY, VALVE_ENTRY, OTHER_CLIMATE_ENTRY), id="second climate"
        ),
        pytest.param((CLIMATE_ENTRY,), id="valve removed"),
    ],
)
async def test_a_repeated_init_lets_go_of_a_valve_no_longer_certain(
    registered, entries
):
    """The entities present at the latest init decide on the valve channel."""
    registered(CLIMATE_ENTRY, VALVE_ENTRY)
    host = _host()
    await esphome.init(host, ENTITY_ID)
    trv = host.real_trvs[ENTITY_ID]
    assert trv.valve_position_entity == VALVE

    registered(*entries)
    await esphome.init(host, ENTITY_ID)

    assert trv.valve_position_entity is None
    assert trv.valve_position_writable is None
    assert trv.capabilities().supports_valve_write is False


async def test_each_sub_device_keeps_its_own_valve(registered):
    """Zones on sub-devices of one node are told apart by their device."""
    other_valve = "number.node_zone_2_valve"
    registered(
        CLIMATE_ENTRY,
        VALVE_ENTRY,
        _entry(OTHER_CLIMATE, "Zone 2", device_id=SUB_DEVICE),
        _entry(other_valve, "Valve position", device_id=SUB_DEVICE),
    )
    host = _host()
    host.real_trvs[OTHER_CLIMATE] = trv_record(entity_id=OTHER_CLIMATE, adapter=esphome)

    await esphome.init(host, ENTITY_ID)
    await esphome.init(host, OTHER_CLIMATE)

    assert host.real_trvs[ENTITY_ID].valve_position_entity == VALVE
    assert host.real_trvs[OTHER_CLIMATE].valve_position_entity == other_valve


async def test_a_climate_of_another_integration_does_not_count(registered):
    """A Better Thermostat entity shown on the node is no second zone."""
    registered(
        CLIMATE_ENTRY,
        VALVE_ENTRY,
        _entry("climate.bt", "BT", platform="better_thermostat"),
    )
    assert (await esphome.get_info(_host(), ENTITY_ID)).valve_write is True


async def test_a_setting_beside_the_valve_is_not_mistaken_for_it(registered):
    """The limit of the travel is passed over, whichever comes first."""
    registered(
        CLIMATE_ENTRY, _entry("number.node_max", "Max valve position"), VALVE_ENTRY
    )
    host = _host()
    await esphome.init(host, ENTITY_ID)
    assert host.real_trvs[ENTITY_ID].valve_position_entity == VALVE


@pytest.mark.parametrize(
    ("name", "unit", "expected"),
    [
        ("Valve position", "%", True),
        ("valve_opening", None, True),
        ("Valve Opening Degree 2", "", True),
        ("Valve 1 position percent", "%", True),
        ("Max valve position", "%", False),
        ("Valve closing degree", "%", False),
        ("Valve opening time", "s", False),
        ("Valve position", "mm", False),
        ("Blind position", "%", False),
        ("Percent", "%", False),
        (None, "%", False),
    ],
)
async def test_the_name_and_unit_decide_what_is_a_valve(
    registered, name, unit, expected
):
    """Only a number named for the opening itself is a valve channel."""
    registered(CLIMATE_ENTRY, _entry("number.node_n", name, unit_of_measurement=unit))
    channels = await esphome.get_info(_host(), ENTITY_ID)
    assert channels.valve_write is expected


async def test_a_valve_sensor_is_no_valve_channel(registered):
    """A sensor reports the opening and takes no writes."""
    registered(CLIMATE_ENTRY, _entry("sensor.node_valve", "Valve position"))
    assert (await esphome.get_info(_host(), ENTITY_ID)).valve_write is False


async def test_a_disabled_valve_number_is_named_in_the_log(registered, caplog):
    """The only valve number being disabled is reported, not passed over."""
    registered(
        CLIMATE_ENTRY,
        _entry(VALVE, "Valve position", disabled_by=er.RegistryEntryDisabler.USER),
    )
    host = _host()
    await esphome.init(host, ENTITY_ID)
    assert host.real_trvs[ENTITY_ID].valve_position_entity is None
    assert f"{VALVE}, the valve position entity" in caplog.text


@pytest.mark.parametrize(
    "entries", [(), (_entry(ENTITY_ID, "Zone 1", device_id=None), VALVE_ENTRY)]
)
async def test_a_climate_without_a_device_offers_nothing(registered, entries):
    """Without a device there is nothing the climate shares with a valve."""
    registered(*entries)
    assert await esphome.get_info(_host(), ENTITY_ID) == DeviceChannels(
        offset_write=False, valve_write=False
    )


async def test_the_offset_number_is_offered_and_adopted(registered):
    """A calibration number on the device is the offset channel."""
    calibration_number = "number.node_temperature_offset"
    registered(CLIMATE_ENTRY, _entry(calibration_number, "Temperature offset"))
    host = _host()

    assert (await esphome.get_info(host, ENTITY_ID)).offset_write is True
    await esphome.init(host, ENTITY_ID)

    trv = host.real_trvs[ENTITY_ID]
    assert trv.local_temperature_calibration_entity == calibration_number


async def test_the_position_is_scaled_onto_the_range_of_the_number(registered):
    """A number from 0 to 1 takes 40 % as 0.4."""
    registered(CLIMATE_ENTRY, VALVE_ENTRY)
    host = _host()
    await esphome.init(host, ENTITY_ID)
    host.hass.states.get = MagicMock(
        return_value=State(VALVE, "0", {"min": 0, "max": 1, "step": 0.01})
    )

    await esphome.set_valve(host, ENTITY_ID, 40)

    domain, service, data = host.hass.services.async_call.call_args.args
    assert (domain, service) == ("number", "set_value")
    assert data == {"entity_id": VALVE, "value": pytest.approx(0.4)}


async def test_the_loader_picks_this_adapter():
    """The integration name is the adapter module's name."""
    thermostat = ThermostatStandIn()
    thermostat.device_name = "Test BT"
    imports = AsyncMock(side_effect=lambda _hass, name: importlib.import_module(name))
    with patch.object(delegate, "async_import_module", imports):
        adapter = await delegate.load_adapter(thermostat, "esphome", ENTITY_ID)
    assert adapter is esphome
