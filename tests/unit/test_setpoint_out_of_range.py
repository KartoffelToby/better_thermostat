"""Lowering the TRV setpoint ceiling when a write is refused as out of range."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.better_thermostat.adapters import delegate
from custom_components.better_thermostat.adapters.base import AdapterCapabilities
from custom_components.better_thermostat.events.trv import _adopt_reported_range
from custom_components.better_thermostat.utils.helpers import (
    celsius_to_system_temperature,
)
from tests.factories import ThermostatStandIn, trv_record

ENTITY_ID = "climate.danfoss_trv"
_RETRY = "custom_components.better_thermostat.utils.retry"


def _thermostat(set_temperature_fn, *, minimum: float = 5.0, maximum: float = 35.0):
    thermostat = ThermostatStandIn()
    thermostat.device_name = "Living Room BT"
    thermostat.bt_target_temperature_step = 0.5
    trv = trv_record(entity_id=ENTITY_ID, min_temp=minimum, max_temp=maximum)
    trv.adapter = SimpleNamespace(
        CAPABILITIES=AdapterCapabilities(offset_write=True, valve_write=False),
        set_temperature=set_temperature_fn,
    )
    thermostat.real_trvs = {ENTITY_ID: trv}
    return thermostat, trv


class TestOutOfRangeSetpointRefusal:
    """A setpoint refused as out of range lowers the TRV's ceiling instead of repeating."""

    @pytest.mark.asyncio
    async def test_service_validation_refusal_walks_down_to_accepted_ceiling(self):
        attempts: list[float] = []

        async def _write(_host, _entity_id, temperature: float) -> None:
            attempts.append(temperature)
            if temperature > 32.0:
                raise ServiceValidationError(
                    f"Provided temperature {temperature} is not valid. Accepted range is 5.0 to 32.0",
                    translation_domain="climate",
                    translation_key="temp_out_of_range",
                )

        thermostat, trv = _thermostat(_write, minimum=5.0, maximum=35.0)
        sleeps = AsyncMock()
        with patch(f"{_RETRY}.asyncio.sleep", new=sleeps):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert attempts == [35.0, 34.5, 34.0, 33.5, 33.0, 32.5, 32.0]
        assert trv.setpoint_ceiling == 32.0
        assert trv.commanded_setpoint == 32.0
        assert "temperature" not in trv.unreachable_write_channels
        assert sleeps.await_count == 0

        # A follow-up full-heat request clamps directly to the learned ceiling.
        attempts.clear()
        with patch(f"{_RETRY}.asyncio.sleep", new=sleeps):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert attempts == [32.0]
        assert trv.commanded_setpoint == 32.0

    @pytest.mark.asyncio
    async def test_homeassistant_error_out_of_range_does_not_burn_retry_chain(self):
        attempts: list[float] = []

        async def _write(_host, _entity_id, temperature: float) -> None:
            attempts.append(temperature)
            if temperature > 33.0:
                raise HomeAssistantError(
                    f"Setpoint {temperature} exceeds max_heat_setpoint_limit (33.0)"
                )

        thermostat, trv = _thermostat(_write, minimum=5.0, maximum=35.0)
        sleeps = AsyncMock()
        with patch(f"{_RETRY}.asyncio.sleep", new=sleeps):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert attempts == [35.0, 34.5, 34.0, 33.5, 33.0]
        assert trv.setpoint_ceiling == 33.0
        assert trv.commanded_setpoint == 33.0
        assert "temperature" not in trv.unreachable_write_channels
        assert sleeps.await_count == 0

    @pytest.mark.asyncio
    async def test_ceiling_never_drops_below_minimum_and_does_not_persist_refused_floor(
        self,
    ):
        attempts: list[float] = []

        async def _always_refuse(_host, _entity_id, temperature: float) -> None:
            attempts.append(temperature)
            raise ServiceValidationError(
                f"Temperature {temperature} is out of range",
                translation_domain="climate",
                translation_key="temp_out_of_range",
            )

        thermostat, trv = _thermostat(_always_refuse, minimum=20.0, maximum=21.0)
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="out of range"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 21.0)

        assert attempts == [21.0, 20.5, 20.0]
        assert trv.held_ceiling is None
        assert trv.setpoint_ceiling == 21.0

    @pytest.mark.asyncio
    async def test_refused_floor_restores_previously_accepted_ceiling(self):
        accepted_limit = 32.0
        refuse_all = False

        async def _write(_host, _entity_id, temperature: float) -> None:
            if refuse_all or temperature > accepted_limit:
                raise ServiceValidationError(
                    f"Temperature {temperature} is out of range",
                    translation_domain="climate",
                    translation_key="temp_out_of_range",
                )

        thermostat, trv = _thermostat(_write, minimum=20.0, maximum=35.0)
        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)
        assert trv.setpoint_ceiling == 32.0

        refuse_all = True
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="out of range"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 20.5)

        assert trv.setpoint_ceiling == 32.0

    @pytest.mark.asyncio
    async def test_in_flight_maximum_change_does_not_bind_stale_ceiling_to_new_range(
        self,
    ):
        attempts: list[float] = []
        refuse_once = True

        async def _write(host, entity_id, temperature: float) -> None:
            nonlocal refuse_once
            attempts.append(temperature)
            if refuse_once:
                refuse_once = False
                host.real_trvs[entity_id].max_temp = 40.0
                raise ServiceValidationError(
                    f"Temperature {temperature} is out of range",
                    translation_domain="climate",
                    translation_key="temp_out_of_range",
                )

        thermostat, trv = _thermostat(_write, minimum=5.0, maximum=35.0)
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="out of range"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert trv.held_ceiling is None
        assert trv.setpoint_ceiling == 40.0

        attempts.clear()
        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await delegate.set_temperature(thermostat, ENTITY_ID, 40.0)

        assert attempts == [40.0]

    @pytest.mark.asyncio
    async def test_lower_bound_refusal_does_not_lower_upper_ceiling(self):
        async def _refuse_too_low(_host, _entity_id, temperature: float) -> None:
            raise ServiceValidationError(
                f"Provided temperature {temperature} is not valid. Accepted range is 10.0 to 32.0",
                translation_domain="climate",
                translation_key="temp_out_of_range",
                translation_placeholders={"min_temp": "10.0", "max_temp": "32.0"},
            )

        thermostat, trv = _thermostat(_refuse_too_low, minimum=5.0, maximum=35.0)
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="Accepted range"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 8.0)

        assert trv.held_ceiling is None
        assert trv.setpoint_ceiling == 35.0

    @pytest.mark.asyncio
    async def test_unreachable_error_does_not_lower_ceiling(self):
        write = AsyncMock(
            side_effect=HomeAssistantError(
                "Failed to send request: device did not respond"
            )
        )
        thermostat, trv = _thermostat(write, minimum=5.0, maximum=35.0)

        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(HomeAssistantError, match="did not respond"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert trv.setpoint_ceiling == 35.0
        assert "temperature" in trv.unreachable_write_channels

    def test_learned_ceiling_clears_when_published_maximum_changes(self):
        trv = trv_record(entity_id=ENTITY_ID, min_temp=5.0, max_temp=35.0)
        assert trv.lower_setpoint_ceiling(35.0, 0.5) == 34.5
        assert trv.setpoint_ceiling == 34.5

        trv.max_temp = 34.0
        assert trv.setpoint_ceiling == 34.0

    def test_lower_setpoint_ceiling_rejects_stale_maximum_and_clears_refused_floor(
        self,
    ):
        trv = trv_record(entity_id=ENTITY_ID, min_temp=20.0, max_temp=40.0)
        assert trv.lower_setpoint_ceiling(35.0, 0.5, published_max=35.0) is None
        assert trv.held_ceiling is None

        floor_trv = trv_record(entity_id=ENTITY_ID, min_temp=20.0, max_temp=21.0)
        assert floor_trv.lower_setpoint_ceiling(21.0, 0.5, published_max=21.0) == 20.5
        assert floor_trv.lower_setpoint_ceiling(20.5, 0.5, published_max=21.0) == 20.0
        assert floor_trv.lower_setpoint_ceiling(20.0, 0.5, published_max=21.0) is None
        assert floor_trv.held_ceiling is None
        assert floor_trv.setpoint_ceiling == 21.0

    @pytest.mark.asyncio
    async def test_range_only_preserved_high_refusal_does_not_lower_heating_ceiling(
        self,
    ):
        attempts: list[float] = []

        async def _refuse_preserved_high(_host, _entity_id, temperature: float) -> None:
            attempts.append(temperature)
            raise ServiceValidationError(
                "Provided temperature 35.0 is not valid. Accepted range is 5.0 to 32.0",
                translation_domain="climate",
                translation_key="temp_out_of_range",
                translation_placeholders={
                    "check_temp": "35.0",
                    "min_temp": "5.0",
                    "max_temp": "32.0",
                },
            )

        thermostat, trv = _thermostat(_refuse_preserved_high, minimum=5.0, maximum=35.0)
        thermostat.hass.states.get.return_value = State(
            ENTITY_ID,
            "heat_cool",
            {
                "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
                "target_temp_low": 20.0,
                "target_temp_high": 35.0,
            },
        )
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="35.0"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 20.0)

        assert attempts == [20.0]
        assert trv.held_ceiling is None
        assert trv.setpoint_ceiling == 35.0

        # Unstructured out-of-range errors on a range-only payload with a higher
        # preserved target_temp_high also avoid lowering the heating ceiling.
        async def _unstructured_refusal(_host, _entity_id, temperature: float) -> None:
            raise HomeAssistantError("Temperature is out of range")

        thermostat2, trv2 = _thermostat(
            _unstructured_refusal, minimum=5.0, maximum=35.0
        )
        thermostat2.hass.states.get.return_value = State(
            ENTITY_ID,
            "heat_cool",
            {
                "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
                "target_temp_low": 20.0,
                "target_temp_high": 35.0,
            },
        )
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(HomeAssistantError, match="out of range"),
        ):
            await delegate.set_temperature(thermostat2, ENTITY_ID, 20.0)

        assert trv2.held_ceiling is None
        assert trv2.setpoint_ceiling == 35.0

    @pytest.mark.asyncio
    async def test_range_only_low_refusal_walks_down_and_stops_when_high_refuses(self):
        attempts: list[float] = []

        async def _write(_host, _entity_id, temperature: float) -> None:
            attempts.append(temperature)
            if temperature > 32.0:
                raise ServiceValidationError(
                    f"Provided temperature {temperature} is not valid. Accepted range is 5.0 to 32.0",
                    translation_domain="climate",
                    translation_key="temp_out_of_range",
                    translation_placeholders={
                        "check_temp": str(temperature),
                        "min_temp": "5.0",
                        "max_temp": "32.0",
                    },
                )
            raise ServiceValidationError(
                "Provided temperature 35.0 is not valid. Accepted range is 5.0 to 32.0",
                translation_domain="climate",
                translation_key="temp_out_of_range",
                translation_placeholders={
                    "check_temp": "35.0",
                    "min_temp": "5.0",
                    "max_temp": "32.0",
                },
            )

        thermostat, trv = _thermostat(_write, minimum=5.0, maximum=35.0)
        thermostat.hass.states.get.return_value = State(
            ENTITY_ID,
            "heat_cool",
            {
                "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
                "target_temp_low": 20.0,
                "target_temp_high": 35.0,
            },
        )
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="35.0"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 33.0)

        assert attempts == [33.0, 32.5, 32.0]
        assert trv.setpoint_ceiling == 32.0

    @pytest.mark.asyncio
    async def test_fahrenheit_placeholders_compare_in_system_unit(self):
        attempts: list[float] = []

        async def _write(host, _entity_id, temperature: float) -> None:
            attempts.append(temperature)
            fahrenheit = celsius_to_system_temperature(host.hass, temperature)
            if fahrenheit > 90.0:
                raise ServiceValidationError(
                    f"Provided temperature {fahrenheit} is not valid. Accepted range is 50.0 to 90.0",
                    translation_domain="climate",
                    translation_key="temp_out_of_range",
                    translation_placeholders={
                        "check_temp": str(fahrenheit),
                        "min_temp": "50.0",
                        "max_temp": "90.0",
                    },
                )

        thermostat, trv = _thermostat(_write, minimum=5.0, maximum=35.0)
        thermostat.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        thermostat.hass.states.get.return_value = State(
            ENTITY_ID,
            "heat",
            {
                "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE,
                "target_temp_step": 1.0,
            },
        )
        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert len(attempts) > 1
        assert celsius_to_system_temperature(thermostat.hass, attempts[-1]) <= 90.0
        assert trv.setpoint_ceiling == attempts[-1]

        # A Fahrenheit lower-bound refusal (even without check_temp) does not
        # lower the upper ceiling.
        async def _refuse_low_f(_host, _entity_id, _temperature: float) -> None:
            raise ServiceValidationError(
                "Provided temperature 44.6 is not valid. Accepted range is 50.0 to 90.0",
                translation_domain="climate",
                translation_key="temp_out_of_range",
                translation_placeholders={"min_temp": "50.0", "max_temp": "90.0"},
            )

        thermostat_low, trv_low = _thermostat(_refuse_low_f, minimum=5.0, maximum=35.0)
        thermostat_low.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
        thermostat_low.hass.states.get.return_value = State(
            ENTITY_ID,
            "heat",
            {"supported_features": ClimateEntityFeature.TARGET_TEMPERATURE},
        )
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="Accepted range"),
        ):
            await delegate.set_temperature(thermostat_low, ENTITY_ID, 7.0)

        assert trv_low.held_ceiling is None
        assert trv_low.setpoint_ceiling == 35.0

    def test_raised_minimum_never_leaves_learned_ceiling_below_minimum(self):
        thermostat, trv = _thermostat(AsyncMock(), minimum=5.0, maximum=35.0)
        thermostat.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        thermostat.hass.states.get.return_value = None
        assert trv.lower_setpoint_ceiling(32.5, 0.5) == 32.0
        assert trv.setpoint_ceiling == 32.0

        # Direct min_temp rise above held_ceiling never clamps writes below min_temp.
        trv.min_temp = 33.0
        assert trv.setpoint_ceiling == 35.0
        assert delegate.setpoint_on_device_grid(thermostat, ENTITY_ID, 34.0) == 34.0

        # Adopting a minimum-only range report clears the stale ceiling below the new floor.
        trv.min_temp = 5.0
        assert trv.setpoint_ceiling == 32.0
        reported = State(ENTITY_ID, "heat", {"min_temp": 33.0, "max_temp": 35.0})
        assert _adopt_reported_range(thermostat, ENTITY_ID, trv, reported) is True
        assert trv.min_temp == 33.0
        assert trv.held_ceiling is None
        assert trv.setpoint_ceiling == 35.0
        assert delegate.setpoint_on_device_grid(thermostat, ENTITY_ID, 34.0) == 34.0

    @pytest.mark.asyncio
    async def test_range_only_small_delta_and_strict_lower_bound_attribution(self):
        # A preserved high barely above low (32.005 vs 32.0) is still attributed
        # to target_temp_high rather than lowering the heating ceiling.
        async def _refuse_close_high(_host, _entity_id, _temperature: float) -> None:
            raise ServiceValidationError(
                "Provided temperature 32.005 is not valid. Accepted range is 5.0 to 32.0",
                translation_domain="climate",
                translation_key="temp_out_of_range",
                translation_placeholders={
                    "check_temp": "32.005",
                    "min_temp": "5.0",
                    "max_temp": "32.0",
                },
            )

        thermostat, trv = _thermostat(_refuse_close_high, minimum=5.0, maximum=35.0)
        thermostat.hass.states.get.return_value = State(
            ENTITY_ID,
            "heat_cool",
            {
                "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
                "target_temp_low": 32.0,
                "target_temp_high": 32.005,
            },
        )
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="32.005"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 32.0)

        assert trv.held_ceiling is None
        assert trv.setpoint_ceiling == 35.0

        # A temperature strictly below min_temp (even within 0.01) is treated as a
        # lower-bound refusal and does not lower the upper ceiling.
        below_min_error = ServiceValidationError(
            "Provided temperature 9.299999999999999 is not valid. Accepted range is 9.3 to 32.0",
            translation_domain="climate",
            translation_key="temp_out_of_range",
            translation_placeholders={
                "check_temp": "9.299999999999999",
                "min_temp": "9.3",
                "max_temp": "32.0",
            },
        )
        assert (
            delegate._is_out_of_range_refusal(
                below_min_error, candidate_system=9.299999999999999
            )
            is False
        )

        # Off-grid maximum steps down to the nearest grid point below it first.
        off_grid_trv = trv_record(entity_id=ENTITY_ID, min_temp=5.0, max_temp=30.2)
        assert off_grid_trv.lower_setpoint_ceiling(30.2, 0.5) == 30.0
