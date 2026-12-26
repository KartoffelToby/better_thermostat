"""Tests for the Sonoff TRV-ZBT (TRV Gen2) quirk.

The TRV-ZBT reports model_id ``TRV-ZBT``. It takes the room temperature
through the same external input and sensor selector as the TRVZB. Its
valve takes the opening the device holds while heating and the one it holds
while idle; Better Thermostat writes its position into both.
"""

import importlib
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest

from custom_components.better_thermostat.calibration import (
    calculate_calibration_setpoint,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.model_fixes import model_quirks as quirks
from custom_components.better_thermostat.model_fixes.types import ModelQuirks
from custom_components.better_thermostat.utils.const import CalibrationMode
from custom_components.better_thermostat.utils.helpers import find_valve_entity
from custom_components.better_thermostat.utils.telemetry import TpiBalance
from tests.factories import (
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    make_state,
    trv_record,
)

TRV_ZBT_MODULE = "custom_components.better_thermostat.model_fixes.TRV-ZBT"
trv_zbt = importlib.import_module(TRV_ZBT_MODULE)
trvzb = importlib.import_module("custom_components.better_thermostat.model_fixes.TRVZB")

ENTITY = "climate.trv1"
DEVICE = "dev1"
HEATING_VALVE = "number.trv1_heating_valve_position"
IDLE_VALVE = "number.trv1_idle_valve_position"
EXTERNAL_INPUT = "number.trv1_external_temperature_input"
SENSOR_SELECT = "select.trv1_temperature_sensor_select"


def _entry(entity_id):
    """A registry entry on the TRV's device, named as Zigbee2MQTT names it.

    Zigbee2MQTT entities reach Home Assistant through MQTT discovery and
    carry no translation key, so only their ids name them.
    """
    return make_registry_entry(entity_id, device_id=DEVICE)


def _trv_zbt_entries():
    """The TRV-ZBT's climate entity and the numbers and selector next to it."""
    return [
        _entry(ENTITY),
        _entry(HEATING_VALVE),
        _entry(IDLE_VALVE),
        _entry(EXTERNAL_INPUT),
        _entry(SENSOR_SELECT),
    ]


def _make_self(selector_state="internal"):
    """A BT stand-in whose only TRV is a TRV-ZBT."""
    mock_self = ThermostatStandIn()
    mock_self.device_name = "test_thermostat"
    mock_self.context = MagicMock()
    mock_self.sensor_entity_id = "sensor.room_temperature"
    mock_self.hass.services.async_call = AsyncMock()
    mock_self.real_trvs = {ENTITY: trv_record(entity_id=ENTITY, model="TRV-ZBT")}
    mock_self._registry = make_entity_registry(*_trv_zbt_entries())

    mock_self.hass.states.get.return_value = State(
        SENSOR_SELECT,
        selector_state,
        {"options": ["internal", "external", "external_2", "external_3"]},
    )
    return mock_self


def _service_payloads(mock_self):
    """Every (domain, service, data) the quirk dispatched, in order."""
    return [
        call.args[:3] for call in mock_self.hass.services.async_call.await_args_list
    ]


class TestModelDetection:
    """The model_id the device registry reports picks the TRV-ZBT module."""

    def test_the_model_names_its_own_module(self):
        """No alias redirects the TRV-ZBT to the TRVZB module."""
        assert quirks.get_model_quirks_name("TRV-ZBT") == "TRV-ZBT"

    @pytest.mark.asyncio
    async def test_the_loader_imports_the_trv_zbt_module(self):
        """The hyphen survives the sanitising and the module imports.

        The import is real, so a file the loader cannot reach would land on
        the default module instead.
        """
        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"

        async def _import(_hass, name):
            return importlib.import_module(name)

        with patch.object(quirks, "async_import_module", side_effect=_import):
            module = await quirks.load_model_quirks(mock_self, "TRV-ZBT", ENTITY)

        assert module is trv_zbt
        assert module.__name__ == TRV_ZBT_MODULE


class TestExternalTemperature:
    """The room temperature reaches the input the TRV-ZBT regulates on."""

    @pytest.mark.asyncio
    async def test_the_room_temperature_is_written_and_the_selector_follows(
        self, monkeypatch
    ):
        """The input gets the value on its 0.1 grid, then the selector is set."""
        mock_self = _make_self(selector_state="internal")
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert await trv_zbt.maybe_set_external_temperature(mock_self, ENTITY, 21.46)

        assert _service_payloads(mock_self) == [
            ("number", "set_value", {"entity_id": EXTERNAL_INPUT, "value": 21.5}),
            (
                "select",
                "select_option",
                {"entity_id": SENSOR_SELECT, "option": "external"},
            ),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("room", "written"), [(-3.0, 0.0), (120.0, 99.9)], ids=["below", "above"]
    )
    async def test_a_value_outside_the_input_range_is_clamped(
        self, monkeypatch, room, written
    ):
        """The input accepts 0 to 99.9 degrees and nothing beyond."""
        mock_self = _make_self(selector_state="external")
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert await trv_zbt.maybe_set_external_temperature(mock_self, ENTITY, room)

        assert _service_payloads(mock_self) == [
            ("number", "set_value", {"entity_id": EXTERNAL_INPUT, "value": written})
        ]


ZHA_OPENING = "number.trv1_valve_opening_degree"
ZHA_CLOSING = "number.trv1_valve_closing_degree"


def _zha_entries():
    """The TRV-ZBT as ZHA registers it: the TRVZB names on both numbers."""
    return [
        _entry(ENTITY),
        make_registry_entry(
            ZHA_OPENING, device_id=DEVICE, translation_key="valve_opening_degree"
        ),
        make_registry_entry(
            ZHA_CLOSING, device_id=DEVICE, translation_key="valve_closing_degree"
        ),
    ]


def _number_writes(mock_self):
    """Every number value the quirk wrote, as (entity_id, value), in order."""
    return [
        (data["entity_id"], data["value"])
        for domain, service, data in _service_payloads(mock_self)
        if (domain, service) == ("number", "set_value")
    ]


class TestValveWrite:
    """The position reaches the heating and the idle opening alike."""

    def test_the_module_is_a_valve_channel(self):
        """The quirk drives the valve, so the adapter offers direct control."""
        assert quirks.quirk_writes_valve(trv_zbt) is True

    @pytest.mark.asyncio
    async def test_zigbee2mqtt_numbers_both_take_the_position(self, monkeypatch):
        """heating_valve_position and idle_valve_position both get 40."""
        mock_self = _make_self()
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert trv_zbt.has_valve_channel(mock_self, ENTITY) is True
        assert await trv_zbt.override_set_valve(mock_self, ENTITY, 40) is True

        assert _number_writes(mock_self) == [(HEATING_VALVE, 40), (IDLE_VALVE, 40)]

    @pytest.mark.asyncio
    async def test_zha_closing_degree_takes_the_position_not_its_complement(
        self, monkeypatch
    ):
        """On the TRV-ZBT the attribute ZHA names closing degree is an opening."""
        mock_self = _make_self()
        mock_self._registry = make_entity_registry(*_zha_entries())
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert await trv_zbt.override_set_valve(mock_self, ENTITY, 40) is True

        assert _number_writes(mock_self) == [(ZHA_OPENING, 40), (ZHA_CLOSING, 40)]

    @pytest.mark.asyncio
    async def test_the_trvzb_keeps_the_complement_on_its_closing_degree(
        self, monkeypatch
    ):
        """The same ZHA numbers on a TRVZB still take 40 and 60."""
        mock_self = _make_self()
        mock_self.real_trvs[ENTITY].model = "TRVZB"
        mock_self._registry = make_entity_registry(*_zha_entries())
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert await trvzb.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 40)

        assert _number_writes(mock_self) == [(ZHA_OPENING, 40), (ZHA_CLOSING, 60)]

    @pytest.mark.asyncio
    async def test_a_close_goes_out_without_the_trvzb_bump(self, monkeypatch):
        """Closing from 60 to 0 writes 0 once, with no opening step before it."""
        mock_self = _make_self()
        mock_self.real_trvs[ENTITY].last_valve_percent = 60
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert await trv_zbt.override_set_valve(mock_self, ENTITY, 0) is True

        assert _number_writes(mock_self) == [(HEATING_VALVE, 0), (IDLE_VALVE, 0)]

    @pytest.mark.asyncio
    async def test_a_close_from_a_reported_opening_leads_with_the_idle_opening(
        self, monkeypatch
    ):
        """The idle opening governs a TRV that idles in a room warm enough."""
        mock_self = _make_self()
        mock_self.real_trvs[ENTITY].last_valve_percent = 60
        mock_self.hass.states.get = {HEATING_VALVE: State(HEATING_VALVE, "60")}.get
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert await trv_zbt.override_set_valve(mock_self, ENTITY, 0) is True

        assert _number_writes(mock_self) == [(IDLE_VALVE, 0), (HEATING_VALVE, 0)]

    def test_the_readings_name_both_numbers(self, monkeypatch):
        """Both numbers are compared against the position that was written."""
        mock_self = _make_self()
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        readings = trv_zbt.valve_readings(mock_self, ENTITY, 35)

        assert [r.expected_value for r in readings] == [35.0, 35.0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model_id", "model", "writable"),
        [
            ("TRV-ZBT", None, False),
            (None, "TRV-ZBT (Thermostatic radiator valve)", False),
            ("OTHER-TRV", None, True),
        ],
    )
    async def test_the_valve_lookup_finds_the_heating_opening(
        self, model_id, model, writable
    ):
        """Direct valve control reads the valve back from the heating opening.

        The idle number is listed first, so a lookup that ranked both as a
        valve position would take it. On the TRV-ZBT the heating opening is
        read-only to the adapter: written alone, it would leave the idle
        opening at its old value.
        """
        bt = ThermostatStandIn()
        device = dr.DeviceEntry(
            config_entry_id="entry",
            model_id=model_id,
            model=model,
            identifiers={("mqtt", DEVICE)},
        )
        registry = make_entity_registry(
            _entry(ENTITY), _entry(IDLE_VALVE), _entry(HEATING_VALVE)
        )

        with (
            patch(
                "custom_components.better_thermostat.utils.helpers.er.async_get",
                return_value=registry,
            ),
            patch(
                "custom_components.better_thermostat.utils.helpers.dr.async_get"
            ) as dev_reg,
        ):
            dev_reg.return_value.async_get.return_value = device
            result = await find_valve_entity(bt, ENTITY)

        assert result is not None
        assert result["entity_id"] == HEATING_VALVE
        assert result["writable"] is writable

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("trv_model", "writable"), [("TRV-ZBT", False), ("OTHER-TRV", True)]
    )
    async def test_a_registry_without_a_model_leaves_the_configured_one(
        self, trv_model, writable
    ):
        """The TRV's own model decides when the device registry names none."""
        bt = ThermostatStandIn()
        device = dr.DeviceEntry(config_entry_id="entry", identifiers={("mqtt", DEVICE)})
        registry = make_entity_registry(_entry(ENTITY), _entry(HEATING_VALVE))

        with (
            patch(
                "custom_components.better_thermostat.utils.helpers.er.async_get",
                return_value=registry,
            ),
            patch(
                "custom_components.better_thermostat.utils.helpers.dr.async_get"
            ) as dev_reg,
        ):
            dev_reg.return_value.async_get.return_value = device
            result = await find_valve_entity(
                bt, ENTITY, trv=trv_record(entity_id=ENTITY, model=trv_model)
            )

        assert result is not None
        assert result["entity_id"] == HEATING_VALVE
        assert result["writable"] is writable


def _disabled(entity_id):
    """A registry entry on the TRV's device that the user disabled."""
    return make_registry_entry(
        entity_id, device_id=DEVICE, disabled_by=er.RegistryEntryDisabler.USER
    )


class TestAnIncompletePair:
    """With one opening missing or disabled, the TRV-ZBT offers no valve."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "numbers",
        [
            pytest.param([_entry(HEATING_VALVE)], id="no-idle"),
            pytest.param([_entry(IDLE_VALVE)], id="no-heating"),
            pytest.param(
                [_entry(HEATING_VALVE), _disabled(IDLE_VALVE)], id="idle-disabled"
            ),
            pytest.param(
                [_disabled(HEATING_VALVE), _entry(IDLE_VALVE)], id="heating-disabled"
            ),
        ],
    )
    async def test_no_position_goes_out(self, monkeypatch, numbers):
        """No channel, no write and nothing to read back."""
        mock_self = _make_self()
        mock_self._registry = make_entity_registry(_entry(ENTITY), *numbers)
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        assert trv_zbt.has_valve_channel(mock_self, ENTITY) is False
        assert await trv_zbt.override_set_valve(mock_self, ENTITY, 40) is False
        assert trv_zbt.valve_readings(mock_self, ENTITY, 40) == []
        assert _number_writes(mock_self) == []

    @pytest.mark.asyncio
    async def test_a_refused_idle_opening_declines_the_position(self, monkeypatch):
        """The heating opening went out, the idle one did not: not taken."""
        mock_self = _make_self()
        monkeypatch.setattr(trvzb.er, "async_get", lambda hass: mock_self._registry)

        async def _refuse_idle(domain, service, data, **kwargs):
            if data.get("entity_id") == IDLE_VALVE:
                raise HomeAssistantError("device asleep")

        mock_self.hass.services.async_call = AsyncMock(side_effect=_refuse_idle)

        assert await trv_zbt.override_set_valve(mock_self, ENTITY, 40) is False


def _as_model_quirks(module: object) -> ModelQuirks:
    """Narrow a quirk module to the surface the TRV record takes."""
    assert isinstance(module, ModelQuirks)
    return module


def _calibrated_setpoint(
    monkeypatch,
    *,
    percent,
    trv_temperature,
    apply_valve=True,
    mode=CalibrationMode.TPI_CALIBRATION,
    entries=None,
    target_offset=0.0,
):
    """The setpoint of one cycle whose controller commands ``percent``."""
    bt = _make_self()
    bt.kernel_state = make_state()
    bt.clock = FakeClock()
    bt.tolerance = 0.3
    bt.hvac_action = HVACAction.HEATING if percent else HVACAction.IDLE
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.room_temperature = 17.0 if percent else 19.0
    bt.heat_target_temperature = 18.0
    bt.target_offset = target_offset
    registry = make_entity_registry(*(entries or _trv_zbt_entries()))
    trv = trv_record(
        entity_id=ENTITY,
        model="TRV-ZBT",
        advanced={"calibration_mode": mode, "protect_overheating": True},
        current_temperature=trv_temperature,
        target_temp_step=0.5,
        min_temp=4.0,
        max_temp=35.0,
        model_quirks=_as_model_quirks(trv_zbt),
    )
    trv.calibration_balance = TpiBalance(
        valve_percent=percent,
        apply_valve=apply_valve,
        controller=CalibrationMode.TPI_CALIBRATION,
        debug={},
    )
    bt.real_trvs = {ENTITY: trv}
    monkeypatch.setattr(trvzb.er, "async_get", lambda hass: registry)

    calibrator = MagicMock()
    calibrator.cached.return_value = (percent, apply_valve)
    with patch(
        "custom_components.better_thermostat.calibration._balance_calibrator",
        return_value=calibrator,
    ):
        return calculate_calibration_setpoint(bt, ENTITY)


class TestSetpointWhileTheValveIsDriven:
    """The TRV keeps the room target while Better Thermostat holds its valve."""

    @pytest.mark.parametrize(
        "mode",
        [
            CalibrationMode.MPC_CALIBRATION,
            CalibrationMode.MPC_V2_CALIBRATION,
            CalibrationMode.TPI_CALIBRATION,
            CalibrationMode.PID_CALIBRATION,
        ],
    )
    @pytest.mark.parametrize("percent", [0.0, 40.0], ids=["closed", "open"])
    @pytest.mark.parametrize("trv_temperature", [15.0, 23.0], ids=["cold", "warm"])
    def test_the_setpoint_is_the_room_target(
        self, monkeypatch, mode, percent, trv_temperature
    ):
        """Neither the TRV's reading nor the opening moves the setpoint."""
        assert _calibrated_setpoint(
            monkeypatch, percent=percent, trv_temperature=trv_temperature, mode=mode
        ) == pytest.approx(18.0)

    def test_the_target_offset_is_part_of_the_setpoint(self, monkeypatch):
        """The setpoint is the target the controllers regulate to."""
        assert _calibrated_setpoint(
            monkeypatch, percent=40.0, trv_temperature=23.0, target_offset=0.5
        ) == pytest.approx(18.5)

    def test_a_setpoint_that_steers_the_valve_stays(self, monkeypatch):
        """Without a valve command the setpoint is what opens the valve."""
        assert _calibrated_setpoint(
            monkeypatch, percent=50.0, trv_temperature=23.0, apply_valve=False
        ) == pytest.approx(29.0)

    def test_an_incomplete_pair_keeps_the_computed_setpoint(self, monkeypatch):
        """With no valve to hold, the setpoint keeps the TRV heating."""
        assert _calibrated_setpoint(
            monkeypatch,
            percent=40.0,
            trv_temperature=23.0,
            entries=[_entry(ENTITY), _entry(HEATING_VALVE)],
        ) == pytest.approx(24.0)

    def test_no_command_leaves_the_setpoint_alone(self):
        """A controller that computed nothing has no valve to hold."""
        bt = _make_self()

        assert trv_zbt.fix_target_temperature_calibration(bt, ENTITY, 21.5) == 21.5
