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
