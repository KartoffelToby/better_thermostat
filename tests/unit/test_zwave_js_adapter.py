"""Tests for the Z-Wave JS adapter and the ZWA021 model quirks.

These tests assert safety properties that hold without access to real
hardware:

1. The ZWA021 quirk only engages its manufacturer-specific valve mode when the
   TRV is configured for direct valve control; in every other case it declines
   and the standard climate path is used.
2. The adapter reports valve support only for a writable valve helper and
   degrades to generic offset/plain behaviour otherwise.
3. Spirit/ZWA021 external-temperature reports require the reserved offset,
   no calibration and no direct valve control.
"""

import asyncio
import importlib
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat import config_flow
from custom_components.better_thermostat.adapters import valve_entity
from custom_components.better_thermostat.adapters.base import DeviceChannels
from custom_components.better_thermostat.adapters.conformance import ECOSYSTEM_ADAPTERS
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils import helpers
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.write_log import log_quirk_write
from tests.factories import (
    ThermostatStandIn,
    logged_writes,
    make_entity_registry,
    make_registry_entry,
    trv_record,
)

_CLIMATE = "custom_components.better_thermostat.climate"

quirk = importlib.import_module(
    "custom_components.better_thermostat.model_fixes.ZWA021"
)
adapter = importlib.import_module(
    "custom_components.better_thermostat.adapters.zwave_js"
)
quirks = importlib.import_module(
    "custom_components.better_thermostat.model_fixes.model_quirks"
)


def _make_external_temperature_self(
    *, mode=CalibrationMode.NO_CALIBRATION, reserved=True, calibration_value=-128
):
    """Build a Z-Wave TRV whose offset entity can advertise the -128 sentinel."""
    mock_self = _make_self(calibration=CalibrationOutput.LOCAL_BASED)
    trv = mock_self.real_trvs["climate.trv1"]
    trv.integration = "zwave_js"
    trv.local_temperature_calibration_entity = "number.trv1_offset"
    trv.advanced["calibration_mode"] = mode.value
    attributes = (
        {"reserved_values": {"-128": "External temperature"}} if reserved else {}
    )
    mock_self.hass.states.get = MagicMock(
        return_value=State("number.trv1_offset", str(calibration_value), attributes)
    )
    return mock_self


class TestZWA021ExternalTemperature:
    """CC 49 reports require no calibration and the device's reserved mode."""

    @pytest.mark.asyncio
    async def test_sends_report_for_reserved_offset_and_suppresses_duplicate(self):
        mock_self = _make_external_temperature_self()

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.236
        )
        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.236
        )

        mock_self.hass.services.async_call.assert_awaited_once()
        args, _ = mock_self.hass.services.async_call.call_args
        assert args[0] == "zwave_js"
        assert args[1] == "invoke_cc_api"
        assert args[2]["command_class"] == 49
        assert args[2]["parameters"] == [1, 0, 21.24]

    @pytest.mark.asyncio
    async def test_resends_a_changed_value_and_an_unchanged_one_after_the_refresh(
        self, monkeypatch
    ):
        clock = MagicMock(return_value=1000.0)
        monkeypatch.setattr(quirk, "monotonic", clock)
        mock_self = _make_external_temperature_self()
        send = mock_self.hass.services.async_call

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.1
        )
        clock.return_value = 1000.0 + 15 * 60 - 1
        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.1
        )
        clock.return_value = 1000.0 + 15 * 60
        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.1
        )

        assert [call.args[2]["parameters"] for call in send.await_args_list] == [
            [1, 0, 21.0],
            [1, 0, 21.1],
            [1, 0, 21.1],
        ]

    @pytest.mark.asyncio
    async def test_an_unchanged_value_goes_out_again_after_the_trv_was_released(self):
        """Another controller may have reported its own value meanwhile."""
        mock_self = _make_external_temperature_self()
        send = mock_self.hass.services.async_call

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.real_trvs["climate.trv1"].forget_external_temperature_writes()
        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        assert send.await_count == 2

    @pytest.mark.asyncio
    async def test_a_release_during_the_report_still_lets_the_value_go_out_again(self):
        """A report under way when the TRV is released leaves no record behind."""
        mock_self = _make_external_temperature_self()
        send = mock_self.hass.services.async_call
        trv = mock_self.real_trvs["climate.trv1"]
        send.side_effect = lambda *_args, **_kwargs: (
            trv.forget_external_temperature_writes() if send.await_count == 1 else None
        )

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        assert send.await_count == 2

    @pytest.mark.asyncio
    async def test_a_report_under_way_does_not_hold_up_the_release_or_the_next_report(
        self,
    ):
        """Release and take-back around a keepalive the device has not answered."""
        mock_self = _make_external_temperature_self()
        entity_id = "climate.trv1"
        answered = asyncio.Event()
        started = asyncio.Event()

        async def _report(*_args, **_kwargs):
            started.set()
            await answered.wait()

        send = mock_self.hass.services.async_call
        send.side_effect = _report
        mock_self.real_trvs[entity_id].model_quirks = quirk
        mock_self.startup_running = False
        mock_self.room_temperature = 21.0
        mock_self._temperature_filter_lock = None
        mock_self._heating_tracker = MagicMock()
        mock_self._loss_tracker = MagicMock()
        mock_self._initialize_arrived_trvs = AsyncMock()
        mock_self.control_queue_task = MagicMock()

        def _keepalive():
            return BetterThermostat._external_temperature_keepalive(mock_self)

        mock_self._external_temperature_keepalive = _keepalive
        with (
            patch(f"{_CLIMATE}._room_sensor_reads", return_value=True),
            patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
            patch(f"{_CLIMATE}.publish_kernel_verdict"),
        ):
            report = asyncio.create_task(_keepalive())
            reached = asyncio.create_task(started.wait())
            try:
                await asyncio.wait(
                    {report, reached}, timeout=1, return_when=asyncio.FIRST_COMPLETED
                )
                assert started.is_set(), report
                await asyncio.wait_for(
                    BetterThermostat.async_set_trv_released(mock_self, entity_id, True),
                    1,
                )
                assert not report.done()
                answered.set()
                await report
                await BetterThermostat.async_set_trv_released(
                    mock_self, entity_id, False
                )
            finally:
                for task in (report, reached):
                    task.cancel()
                await asyncio.gather(report, reached, return_exceptions=True)

        assert [call.args[2]["parameters"] for call in send.await_args_list] == [
            [1, 0, 21.0],
            [1, 0, 21.0],
        ]

    @pytest.mark.asyncio
    async def test_the_write_log_holds_what_was_commanded_and_refused(self):
        """The outcome is kept, with the temperature as the TRV is given it."""
        mock_self = _make_external_temperature_self()
        mock_self.hass.services.async_call.side_effect = [
            HomeAssistantError("out of reach"),
            None,
        ]
        trv = mock_self.real_trvs["climate.trv1"]

        for _ in range(2):
            await log_quirk_write(
                trv.write_log,
                "external_temperature",
                21.236,
                quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.236),
            )

        assert logged_writes(trv, "external_temperature") == [
            ("failed", 21.24),
            ("sent", 21.24),
        ]

    @pytest.mark.asyncio
    async def test_a_failed_report_is_sent_again_on_the_next_reading(self):
        mock_self = _make_external_temperature_self()
        send = mock_self.hass.services.async_call
        send.side_effect = [HomeAssistantError("node dead"), None]

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        assert send.await_count == 2

    @pytest.mark.asyncio
    async def test_does_not_send_outside_zwave_js(self):
        mock_self = _make_external_temperature_self()
        mock_self.real_trvs["climate.trv1"].integration = "mqtt"

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("temperature", [float("nan"), float("inf"), "warm"])
    async def test_does_not_send_a_value_that_is_no_finite_number(self, temperature):
        mock_self = _make_external_temperature_self()

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", temperature
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_finds_the_offset_entity_once_and_keeps_it(self):
        mock_self = _make_external_temperature_self()
        trv = mock_self.real_trvs["climate.trv1"]
        trv.local_temperature_calibration_entity = None

        with patch.object(
            quirk,
            "find_local_calibration_entity",
            AsyncMock(return_value="number.trv1_offset"),
        ) as find:
            assert await quirk.maybe_set_external_temperature(
                mock_self, "climate.trv1", 21.0
            )
            assert await quirk.maybe_set_external_temperature(
                mock_self, "climate.trv1", 22.0
            )

        find.assert_awaited_once_with(mock_self, "climate.trv1")
        assert trv.local_temperature_calibration_entity == "number.trv1_offset"

    @pytest.mark.asyncio
    async def test_does_not_send_without_an_offset_state(self):
        mock_self = _make_external_temperature_self()
        mock_self.hass.states.get = MagicMock(return_value=None)

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_not_send_when_calibration_is_enabled(self):
        mock_self = _make_external_temperature_self(mode=CalibrationMode.DEFAULT)

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_not_send_without_reserved_minus_128_value(self):
        mock_self = _make_external_temperature_self(reserved=False)

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_not_send_when_offset_is_not_on_reserved_value(self):
        mock_self = _make_external_temperature_self(calibration_value=0)

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_not_send_for_direct_valve_control(self):
        mock_self = _make_external_temperature_self()
        mock_self.real_trvs["climate.trv1"].advanced["calibration"] = (
            CalibrationOutput.DIRECT_VALVE_BASED
        )

        assert not await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.0
        )
        mock_self.hass.services.async_call.assert_not_awaited()


def _make_self(calibration=None):
    """Create a mock BetterThermostat with a spied service-call layer."""
    mock_self = ThermostatStandIn()
    mock_self.device_name = "test_thermostat"
    mock_self.context = MagicMock()
    mock_self.hass.services.async_call = AsyncMock()
    mock_self.real_trvs = {
        "climate.trv1": trv_record(
            entity_id="climate.trv1", advanced={"calibration": calibration}
        )
    }
    return mock_self


class TestZWA021HvacOverride:
    """The manufacturer-specific mode is engaged only for direct valve control."""

    @pytest.mark.asyncio
    async def test_declines_when_not_direct_valve(self):
        """Non valve-based calibration falls through to the standard path."""
        mock_self = _make_self(calibration=CalibrationOutput.TARGET_TEMP_BASED)

        handled = await quirk.override_set_hvac_mode(mock_self, "climate.trv1", "heat")

        assert handled is False
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_declines_for_off_even_in_valve_mode(self):
        """OFF uses the standard path so the device closes normally."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)

        handled = await quirk.override_set_hvac_mode(mock_self, "climate.trv1", "off")

        assert handled is False
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_engages_manufacturer_mode_for_valve_heat(self):
        """Valve mode + a heating request switches the device into mode 31."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)

        handled = await quirk.override_set_hvac_mode(mock_self, "climate.trv1", "heat")

        assert handled is True
        mock_self.hass.services.async_call.assert_awaited_once()
        args, _ = mock_self.hass.services.async_call.call_args
        assert args[0] == "zwave_js"
        assert args[2]["entity_id"] == "climate.trv1"
        assert args[2]["property"] == "mode"
        assert args[2]["value"] == "31"
        assert args[2]["command_class"] == "64"


class TestZWA021Passthroughs:
    """The remaining quirks are safe no-ops."""

    def test_fix_calibrations_are_identity(self):
        """The calibration fix helpers return their inputs unchanged."""
        mock_self = _make_self()
        assert quirk.fix_local_calibration(mock_self, "climate.trv1", 1.5) == 1.5
        assert (
            quirk.fix_target_temperature_calibration(mock_self, "climate.trv1", 21.0)
            == 21.0
        )

    @pytest.mark.asyncio
    async def test_set_temperature_declines(self):
        """The temperature override always declines so the adapter writes it."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)
        assert (
            await quirk.override_set_temperature(mock_self, "climate.trv1", 21.0)
            is False
        )


class TestZWA021SetValve:
    """The valve is driven via the Multilevel Switch command class (0x26)."""

    @pytest.mark.asyncio
    async def test_declines_when_not_direct_valve(self):
        """Outside direct valve control the quirk does not touch the valve."""
        mock_self = _make_self(calibration=CalibrationOutput.TARGET_TEMP_BASED)

        handled = await quirk.override_set_valve(mock_self, "climate.trv1", 50)

        assert handled is False
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_writes_multilevel_switch_scaled_to_99(self):
        """100 % maps onto the device's fully-open value of 99."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)

        handled = await quirk.override_set_valve(mock_self, "climate.trv1", 100)

        assert handled is True
        mock_self.hass.services.async_call.assert_awaited_once()
        args, _ = mock_self.hass.services.async_call.call_args
        assert args[0] == "zwave_js"
        assert args[1] == "set_value"
        assert args[2]["entity_id"] == "climate.trv1"
        assert args[2]["command_class"] == 38
        assert args[2]["property"] == "targetValue"
        assert args[2]["value"] == 99

    @pytest.mark.asyncio
    async def test_closed_valve_writes_zero(self):
        """0 % maps onto a fully closed valve."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)

        await quirk.override_set_valve(mock_self, "climate.trv1", 0)

        args, _ = mock_self.hass.services.async_call.call_args
        assert args[2]["value"] == 0

    @pytest.mark.asyncio
    async def test_an_unscalable_opening_is_left_to_the_generic_path(self):
        """A NaN opening has no device value, so the quirk declines the write."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)

        handled = await quirk.override_set_valve(
            mock_self, "climate.trv1", float("nan")
        )

        assert handled is False
        mock_self.hass.services.async_call.assert_not_awaited()


class TestAdapterGetInfo:
    """get_info reports capabilities strictly from the discovered entities."""

    @pytest.mark.asyncio
    async def test_no_entities_degrades_to_plain(self):
        """Without offset or valve entities the adapter looks like generic."""
        mock_self = _make_self()
        with (
            patch.object(
                valve_entity,
                "find_local_calibration_entity",
                AsyncMock(return_value=None),
            ),
            patch.object(
                valve_entity, "find_valve_entity", AsyncMock(return_value=None)
            ),
        ):
            info = await adapter.get_info(mock_self, "climate.trv1")
        assert info == DeviceChannels(offset_write=False, valve_write=False)

    @pytest.mark.asyncio
    async def test_readonly_valve_is_not_supported(self):
        """A read-only valve helper does not enable valve support."""
        mock_self = _make_self()
        with (
            patch.object(
                valve_entity,
                "find_local_calibration_entity",
                AsyncMock(return_value=None),
            ),
            patch.object(
                valve_entity,
                "find_valve_entity",
                AsyncMock(
                    return_value={"entity_id": "number.trv1_valve", "writable": False}
                ),
            ),
        ):
            info = await adapter.get_info(mock_self, "climate.trv1")
        assert info.valve_write is False

    @pytest.mark.asyncio
    async def test_writable_valve_and_offset_supported(self):
        """A writable valve helper plus a calibration entity enables both."""
        mock_self = _make_self()
        with (
            patch.object(
                valve_entity,
                "find_local_calibration_entity",
                AsyncMock(return_value="number.trv1_calibration"),
            ),
            patch.object(
                valve_entity,
                "find_valve_entity",
                AsyncMock(
                    return_value={"entity_id": "number.trv1_valve", "writable": True}
                ),
            ),
        ):
            info = await adapter.get_info(mock_self, "climate.trv1")
        assert info == DeviceChannels(offset_write=True, valve_write=True)


async def _channels_the_flow_offers(model):
    """The channels the config flow offers a Z-Wave JS TRV of ``model``."""
    flow = config_flow.ConfigFlow()
    flow.hass = MagicMock()
    imports = AsyncMock(side_effect=lambda _hass, name: importlib.import_module(name))
    with (
        patch.object(
            valve_entity, "find_local_calibration_entity", AsyncMock(return_value=None)
        ),
        patch.object(valve_entity, "find_valve_entity", AsyncMock(return_value=None)),
        patch.object(config_flow, "get_device_model", AsyncMock(return_value=model)),
        patch.object(quirks, "async_import_module", imports),
    ):
        _loaded, channels = await config_flow._load_adapter_info(
            flow,
            "zwave_js",
            "climate.trv1",
            existing_adapter=ECOSYSTEM_ADAPTERS["zwave_js"],
        )
    return channels


class TestTheQuirkOffersTheValveInTheConfigFlow:
    """Direct valve control is offered for every model the ZWA021 quirk drives.

    These devices expose no valve number, so the adapter reports no valve
    channel of its own. The config flow asks the model quirk as well, and the
    quirk's answer is what puts direct valve control on offer.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model", ["ZWA021", "Spirit", "Z-TRV-V01", "STELLA Z"])
    async def test_a_quirk_driven_model_is_offered_the_valve(self, model):
        """Every model the ZWA021 quirk drives gets the valve channel."""
        assert (await _channels_the_flow_offers(model)).valve_write is True

    @pytest.mark.asyncio
    async def test_another_model_without_a_valve_number_is_not(self):
        """A model without a quirk of its own and without a number gets none."""
        assert (await _channels_the_flow_offers("MT02650")).valve_write is False


class TestAdapterSetValve:
    """set_valve scales onto the number entity and honours read-only helpers."""

    @pytest.mark.asyncio
    async def test_skips_readonly_helper(self):
        """A read-only valve helper is skipped without any service call."""
        mock_self = _make_self()
        mock_self.real_trvs["climate.trv1"].valve_position_writable = False
        await adapter.set_valve(mock_self, "climate.trv1", 50)
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_scales_percentage_onto_entity_range(self):
        """50 % maps onto the midpoint of a 0..99 valve, snapped to step."""
        mock_self = _make_self()
        mock_self.real_trvs["climate.trv1"].valve_position_writable = True
        mock_self.real_trvs["climate.trv1"].valve_position_entity = "number.trv1_valve"
        state = State("number.trv1_valve", "50", {"min": 0, "max": 99, "step": 1})
        mock_self.hass.states.get = MagicMock(return_value=state)

        await adapter.set_valve(mock_self, "climate.trv1", 50)

        mock_self.hass.services.async_call.assert_awaited_once()
        args, _ = mock_self.hass.services.async_call.call_args
        assert args[0] == "number"
        assert args[2]["entity_id"] == "number.trv1_valve"
        # 0 + 0.5 * 99 = 49.5 -> snapped to step 1 -> 50 (round-half-to-even)
        assert args[2]["value"] == pytest.approx(50)

    @pytest.mark.asyncio
    async def test_out_of_range_input_is_clamped(self):
        """An over-100 % request never exceeds the entity's max value."""
        mock_self = _make_self()
        mock_self.real_trvs["climate.trv1"].valve_position_writable = True
        mock_self.real_trvs["climate.trv1"].valve_position_entity = "number.trv1_valve"
        state = State("number.trv1_valve", "50", {"min": 0, "max": 99, "step": 1})
        mock_self.hass.states.get = MagicMock(return_value=state)

        await adapter.set_valve(mock_self, "climate.trv1", 150)

        args, _ = mock_self.hass.services.async_call.call_args
        assert args[2]["value"] == pytest.approx(99)


class TestTheSpiritIsDrivenByTheZWA021Quirk:
    """One device, two names on the box, one quirk module.

    Z-Wave JS reports the Eurotronic Spirit Z under the model string
    ``Spirit`` and the identical Aeotec unit under ``ZWA021``. Only the
    latter names a module, so the Spirit reaches the manufacturer-specific
    valve mode only if its model resolves onto that module.
    """

    def test_the_spirit_resolves_onto_the_zwa021_module(self):
        """The alias is what makes the quirk reachable for that model."""
        assert quirks.get_model_quirks_name("Spirit") == "ZWA021"

    def test_a_model_without_an_alias_keeps_its_own_name(self):
        """Every other model names its own module."""
        assert quirks.get_model_quirks_name("TRVZB") == "TRVZB"

    @pytest.mark.asyncio
    async def test_the_loader_imports_the_zwa021_module_for_a_spirit(self):
        """The module path the loader builds carries the resolved name."""
        mock_self = _make_self()
        imported = AsyncMock(return_value=quirk)
        with patch.object(quirks, "async_import_module", imported):
            module = await quirks.load_model_quirks(mock_self, "Spirit", "climate.trv1")

        assert module is quirk
        assert imported.await_args is not None
        assert imported.await_args.args[1] == (
            "custom_components.better_thermostat.model_fixes.ZWA021"
        )


class TestTheZTrvV01IsDrivenByTheZWA021Quirk:
    """The ZVIDAR Z-TRV-V01 is a clone of the same device, under a third name.

    Z-Wave JS reports it as ``Z-TRV-V01``, which names no module of its own,
    so it reaches the manufacturer-specific valve mode only if its model
    resolves onto the ZWA021 module.
    """

    def test_the_z_trv_v01_resolves_onto_the_zwa021_module(self):
        """The alias is what makes the quirk reachable for that model."""
        assert quirks.get_model_quirks_name("Z-TRV-V01") == "ZWA021"

    @pytest.mark.asyncio
    async def test_the_loader_imports_the_zwa021_module_for_a_z_trv_v01(self):
        """The module path the loader builds carries the resolved name."""
        mock_self = _make_self()
        imported = AsyncMock(return_value=quirk)
        with patch.object(quirks, "async_import_module", imported):
            module = await quirks.load_model_quirks(
                mock_self, "Z-TRV-V01", "climate.trv1"
            )

        assert module is quirk
        assert imported.await_args is not None
        assert imported.await_args.args[1] == (
            "custom_components.better_thermostat.model_fixes.ZWA021"
        )


class TestTheStellaZIsDrivenByTheZWA021Quirk:
    """The Eurotronic Stella Z takes valve positions the same way.

    Z-Wave JS reports it as ``STELLA Z``, which names no module of its own,
    so it reaches the manufacturer-specific valve mode only if its model
    resolves onto the ZWA021 module.
    """

    def test_the_stella_z_resolves_onto_the_zwa021_module(self):
        """The alias is what makes the quirk reachable for that model."""
        assert quirks.get_model_quirks_name("STELLA Z") == "ZWA021"

    @pytest.mark.asyncio
    async def test_the_loader_imports_the_zwa021_module_for_a_stella_z(self):
        """The module path the loader builds carries the resolved name."""
        mock_self = _make_self()
        imported = AsyncMock(return_value=quirk)
        with patch.object(quirks, "async_import_module", imported):
            module = await quirks.load_model_quirks(
                mock_self, "STELLA Z", "climate.trv1"
            )

        assert module is quirk
        assert imported.await_args is not None
        assert imported.await_args.args[1] == (
            "custom_components.better_thermostat.model_fixes.ZWA021"
        )


class TestAnUnknownStateFromADrivenSpirit:
    """The state a Spirit publishes while it takes valve positions.

    The manufacturer-specific thermostat mode is not one the climate
    entity describes, so the entity reports ``unknown`` throughout. Read
    as the absence it means everywhere else, the device is dropped from
    the addressed set and never written to again.
    """

    def test_the_quirk_claims_it_only_in_direct_valve_control(self):
        """That is the only setting under which the mode is engaged."""
        direct_valve = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)
        local_calibration = _make_self(calibration=CalibrationOutput.LOCAL_BASED)

        assert (
            quirk.trv_state_unknown_as_available(direct_valve, "climate.trv1") is True
        )
        assert (
            quirk.trv_state_unknown_as_available(local_calibration, "climate.trv1")
            is False
        )

    def test_the_shim_asks_the_module_the_trv_carries(self):
        """The answer belongs to the model, so it comes from its module."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)
        mock_self.real_trvs["climate.trv1"].model_quirks = quirk

        assert quirks.trv_state_unknown_as_available(mock_self, "climate.trv1") is True

    def test_a_trv_without_quirks_says_nothing_while_unknown(self):
        """No module has claimed otherwise, so the default reading holds."""
        mock_self = _make_self(calibration=CalibrationOutput.DIRECT_VALVE_BASED)

        assert quirks.trv_state_unknown_as_available(mock_self, "climate.trv1") is False

    def test_a_trv_that_is_not_configured_says_nothing_while_unknown(self):
        """An entity id the instance does not drive has no quirk to ask."""
        mock_self = _make_self()

        assert (
            quirks.trv_state_unknown_as_available(mock_self, "climate.other") is False
        )


class TestConfigurationParametersInCelsiusAreCalibrationEntities:
    """A configuration parameter is an offset when its unit counts degrees Celsius.

    Z-Wave JS exposes the Eurotronic Spirit's temperature offset as
    parameter 8 of the Configuration command class: a number counting tenths
    of a degree, from -128 to 50, with -128 reserved for "external sensor".
    Its unit says how many counts make a Kelvin, so the offset is read and
    written through it. A parameter in any other unit carries no offset that
    can be converted and is left out.
    """

    TRV = "climate.spirit_thermostat"
    PARAMETER = "number.spirit_temperature_offset"

    def _registry(self, parameter_unique_id, unit="0.1 °C", disabled_by=None):
        return make_entity_registry(
            make_registry_entry(
                self.TRV, unique_id="3967.5-64-0-mode", platform="zwave_js"
            ),
            make_registry_entry(
                self.PARAMETER,
                unique_id=parameter_unique_id,
                platform="zwave_js",
                original_name="Temperature Offset",
                disabled_by=disabled_by,
                unit_of_measurement=unit,
            ),
        )

    def _host(self):
        host = _make_self()
        host.real_trvs = {self.TRV: trv_record(entity_id=self.TRV, advanced={})}
        return host

    @pytest.mark.parametrize("unit", ["0.1 °C", "0.01 °C", "0.1°C", "°C"])
    @pytest.mark.asyncio
    async def test_a_parameter_counting_degrees_celsius_is_adopted(self, unit):
        """The TRV is reported with an offset channel."""
        host = self._host()
        with patch.object(
            helpers.er,
            "async_get",
            return_value=self._registry("3967.5-112-0-8", unit=unit),
        ):
            found = await helpers.find_local_calibration_entity(host, self.TRV)
            info = await adapter.get_info(host, self.TRV)

        assert found == self.PARAMETER
        assert info.offset_write is True

    @pytest.mark.parametrize("unit", [None, "%", "°F", "0.5 °C", "K"])
    @pytest.mark.asyncio
    async def test_a_parameter_in_another_unit_is_not_adopted(self, unit):
        """The TRV is reported without an offset channel."""
        host = self._host()
        with patch.object(
            helpers.er,
            "async_get",
            return_value=self._registry("3967.5-112-0-8", unit=unit),
        ):
            found = await helpers.find_local_calibration_entity(host, self.TRV)
            info = await adapter.get_info(host, self.TRV)

        assert found is None
        assert info.offset_write is False

    @pytest.mark.asyncio
    async def test_a_disabled_parameter_in_celsius_is_suggested_for_enabling(
        self, caplog
    ):
        """Home Assistant registers the parameter disabled; the user is told."""
        host = self._host()
        registry = self._registry(
            "3967.5-112-0-8", disabled_by=er.RegistryEntryDisabler.INTEGRATION
        )
        with patch.object(helpers.er, "async_get", return_value=registry):
            found = await helpers.find_local_calibration_entity(
                host, self.TRV, trv=host.real_trvs[self.TRV]
            )

        assert found is None
        assert self.PARAMETER in caplog.text
        assert "is disabled" in caplog.text

    @pytest.mark.asyncio
    async def test_a_disabled_parameter_in_another_unit_is_not_suggested(self, caplog):
        """Nobody is told to enable an entity that would not be used."""
        host = self._host()
        registry = self._registry(
            "3967.5-112-0-8", unit="%", disabled_by=er.RegistryEntryDisabler.INTEGRATION
        )
        with patch.object(helpers.er, "async_get", return_value=registry):
            found = await helpers.find_local_calibration_entity(
                host, self.TRV, trv=host.real_trvs[self.TRV]
            )

        assert found is None
        assert "is disabled" not in caplog.text

    @pytest.mark.asyncio
    async def test_an_offset_outside_the_configuration_class_is_adopted(self):
        """The unit is asked of the Configuration command class (112) only."""
        host = self._host()
        with patch.object(
            helpers.er,
            "async_get",
            return_value=self._registry("3967.5-49-0-offset", unit=None),
        ):
            found = await helpers.find_local_calibration_entity(host, self.TRV)

        assert found == self.PARAMETER
