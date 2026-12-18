"""Lowering the TRV setpoint ceiling when a write is refused as out of range."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.better_thermostat.adapters import delegate
from custom_components.better_thermostat.adapters.base import AdapterCapabilities
from tests.factories import ThermostatStandIn, trv_record

ENTITY_ID = "climate.danfoss_trv"
_RETRY = "custom_components.better_thermostat.utils.retry"


def _thermostat(set_temperature_fn, *, min_temp: float = 5.0, max_temp: float = 35.0):
    thermostat = ThermostatStandIn()
    thermostat.device_name = "Living Room BT"
    thermostat.bt_target_temperature_step = 0.5
    trv = trv_record(entity_id=ENTITY_ID, min_temp=min_temp, max_temp=max_temp)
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

        async def _write(_host, _entity_id, temp: float) -> None:
            attempts.append(temp)
            if temp > 32.0:
                raise ServiceValidationError(
                    f"Provided temperature {temp} is not valid. Accepted range is 5.0 to 32.0",
                    translation_domain="climate",
                    translation_key="temp_out_of_range",
                )

        thermostat, trv = _thermostat(_write, min_temp=5.0, max_temp=35.0)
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

        async def _write(_host, _entity_id, temp: float) -> None:
            attempts.append(temp)
            if temp > 33.0:
                raise HomeAssistantError(
                    f"Setpoint {temp} exceeds max_heat_setpoint_limit (33.0)"
                )

        thermostat, trv = _thermostat(_write, min_temp=5.0, max_temp=35.0)
        sleeps = AsyncMock()
        with patch(f"{_RETRY}.asyncio.sleep", new=sleeps):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert attempts == [35.0, 34.5, 34.0, 33.5, 33.0]
        assert trv.setpoint_ceiling == 33.0
        assert trv.commanded_setpoint == 33.0
        assert "temperature" not in trv.unreachable_write_channels
        assert sleeps.await_count == 0

    @pytest.mark.asyncio
    async def test_ceiling_never_drops_below_min_temp_and_reraises(self):
        async def _always_refuse(_host, _entity_id, temp: float) -> None:
            raise ServiceValidationError(
                f"Temperature {temp} is out of range",
                translation_domain="climate",
                translation_key="temp_out_of_range",
            )

        thermostat, trv = _thermostat(_always_refuse, min_temp=20.0, max_temp=21.0)
        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(ServiceValidationError, match="out of range"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 21.0)

        assert trv.setpoint_ceiling == 20.0

    @pytest.mark.asyncio
    async def test_unreachable_error_does_not_lower_ceiling(self):
        write = AsyncMock(
            side_effect=HomeAssistantError(
                "Failed to send request: device did not respond"
            )
        )
        thermostat, trv = _thermostat(write, min_temp=5.0, max_temp=35.0)

        with (
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            pytest.raises(HomeAssistantError, match="did not respond"),
        ):
            await delegate.set_temperature(thermostat, ENTITY_ID, 35.0)

        assert trv.setpoint_ceiling == 35.0
        assert "temperature" in trv.unreachable_write_channels

    def test_learned_ceiling_clears_when_published_max_temp_changes(self):
        trv = trv_record(entity_id=ENTITY_ID, min_temp=5.0, max_temp=35.0)
        assert trv.lower_setpoint_ceiling(35.0, 0.5) == 34.5
        assert trv.setpoint_ceiling == 34.5

        trv.max_temp = 34.0
        assert trv.setpoint_ceiling == 34.0
