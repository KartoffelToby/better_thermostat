"""Tests for control_cooler function in utils/controlling.py."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from homeassistant.components.climate.const import (
    PRESET_NONE,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.containers import BtConfig
from custom_components.better_thermostat.core.snapshot import HvacMode as CoreHvacMode
from custom_components.better_thermostat.trv import Trv, WithdrawnHvacMode
from custom_components.better_thermostat.utils.controlling import (
    COOLER_FAILURE_BACKOFF_BASE_S,
    COOLER_FAILURE_BACKOFF_MAX_RUN,
    COOLER_FAILURE_BACKOFF_MAX_S,
    COOLER_MODE_HYSTERESIS_K,
    COOLER_RESEND_INTERVAL_S,
    control_cooler,
)
from custom_components.better_thermostat.utils.helpers import (
    SentCommand,
    cooler_send_cache,
    cooling_owns_dual_role_device,
    last_sent_cooler_temperature,
)
from custom_components.better_thermostat.utils.state_manager import StateManager
from tests.factories import ThermostatStandIn, make_snapshot, trv_record


def _mock_cooler_state(state=HVACMode.COOL):
    """Build a cooler state whose attributes read like a real entity's."""
    mock_cooler_state = Mock()
    mock_cooler_state.state = state
    attributes: dict[str, float | None] = {"temperature": None}
    mock_cooler_state.attributes = attributes
    return mock_cooler_state


def _mock_bt():
    """Build a Better Thermostat stand-in with the contact shut."""
    mock_self = ThermostatStandIn()
    mock_self.device_name = "Test BT"
    mock_self.heating_power_normalized = None
    mock_self.contact_open = False
    mock_self.room_temperature_filtered = None
    mock_self.temperature_slope = None
    mock_self.call_for_heat = True
    mock_self.bt_min_temp = None
    mock_self.bt_max_temp = None
    mock_self.bt_target_temperature_step = None
    mock_self.window_sensor_entity_id = None
    mock_self.preset_mode = PRESET_NONE
    mock_self.outdoor_sensor_entity_id = None
    mock_self.flow_sensor_entity_id = None
    mock_self.weather_entity_id = None
    # The cooler of these cases is a device of its own, so the set of
    # controlled thermostats does not contain it.
    mock_self.real_trvs = dict[str, Trv]()
    return mock_self


class TestControlCooler:
    """Test control_cooler function."""

    @pytest.mark.asyncio
    async def test_off_mode_turns_cooler_off(self):
        """Test that OFF mode turns the cooler off.

        A cooler held off receives the mode command and no setpoint, even
        though its reported setpoint differs from the cooling target.
        """
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()

        # Provide a cooler state so the unavailable guard is not triggered
        mock_cooler_state = Mock()
        mock_cooler_state.state = HVACMode.COOL  # currently cooling
        attributes: dict[str, float | None] = {"temperature": None}
        mock_cooler_state.attributes = attributes
        mock_hass.states.get.return_value = mock_cooler_state

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.OFF
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.room_temperature = 25.0
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5
        mock_self.context = None

        await control_cooler(mock_self)

        calls = mock_hass.services.async_call.call_args_list
        assert len(calls) == 1
        assert calls[0].args[1] == "set_hvac_mode"
        assert calls[0].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_given_snapshot_is_used_without_a_rebuild(self):
        """Ensure a provided snapshot is consumed without rebuilding.

        Notes
        -----
        The control queue passes its cycle snapshot into ``control_cooler``.
        This test verifies ``build_snapshot`` is not called in that path.
        """
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_cooler_state = Mock()
        mock_cooler_state.state = HVACMode.COOL
        mock_cooler_state.attributes = {"temperature": 24.0}
        mock_hass.states.get.return_value = mock_cooler_state

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.clock = FakeClock()
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.tolerance = 0.5
        mock_self.context = None

        snapshot = make_snapshot(
            hvac_mode=CoreHvacMode.OFF, cool_target_temperature=24.0, tolerance=0.5
        )
        with patch(
            "custom_components.better_thermostat.utils.controlling.build_snapshot"
        ) as build:
            await control_cooler(mock_self, snapshot)

        build.assert_not_called()
        calls = mock_hass.services.async_call.call_args_list
        assert calls[-1].args[1] == "set_hvac_mode"
        assert calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_cooling_needed_above_target(self):
        """Test cooling turns on when temperature >= cool_target_temperature + tolerance AND > heat_target_temperature."""
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_hass.states.get.return_value = _mock_cooler_state(HVACMode.OFF)

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.COOL
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.context = None
        mock_self.room_temperature = 25.0
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5

        await control_cooler(mock_self)

        # Should switch the cooler to COOL, then send its setpoint
        assert mock_hass.services.async_call.call_count == 2

        calls = mock_hass.services.async_call.call_args_list
        # First call: set_hvac_mode to COOL
        assert calls[0].args[0] == "climate"
        assert calls[0].args[1] == "set_hvac_mode"
        assert calls[0].args[2]["hvac_mode"] == HVACMode.COOL

        # Second call: set_temperature
        assert calls[1].args[0] == "climate"
        assert calls[1].args[1] == "set_temperature"
        assert calls[1].args[2]["entity_id"] == "climate.cooler"
        assert calls[1].args[2]["temperature"] == 24.0

    @pytest.mark.asyncio
    async def test_cooling_not_needed_when_temperature_below_bt_target(self):
        """The heating target floors the decision at the switch-on edge.

        The room sits exactly on cool_target_temperature + tolerance, so the band asks
        for cooling, but it is below the heating target the TRVs are working
        towards. Cooling there would pull against the heating side, so the
        heating target wins and the cooler stays off.
        """
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_hass.states.get.return_value = _mock_cooler_state()

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.COOL
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.context = None
        mock_self.room_temperature = (
            24.5  # Exactly on cool_target_temperature + tolerance
        )
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 25.0  # Above the room, so the floor decides
        mock_self.tolerance = 0.5

        await control_cooler(mock_self)

        # Should only switch the cooler OFF (else branch); it gets no setpoint
        assert mock_hass.services.async_call.call_count == 1

        calls = mock_hass.services.async_call.call_args_list
        assert calls[0].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_stop_cooling_below_threshold(self):
        """Test cooling stops when temperature < cool_target_temperature."""
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_hass.states.get.return_value = _mock_cooler_state()

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.COOL
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.context = None
        mock_self.room_temperature = 23.0  # Below cool_target_temperature
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5

        # room_temperature (23.0) < cool_target_temperature (24.0), so it is below both
        # edges of the band and cooling is off regardless of the last decision.

        await control_cooler(mock_self)

        # Should only switch the cooler OFF; it gets no setpoint
        assert mock_hass.services.async_call.call_count == 1

        calls = mock_hass.services.async_call.call_args_list
        assert calls[0].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_hysteresis_behavior(self):
        """Test hysteresis behavior between cooling thresholds.

        Temperature inside the band [cool_target_temperature, cool_target_temperature+tolerance)
        and above heat_target_temperature. The switch-on edge is the upper one, and
        neither an earlier decision nor the reported mode puts the cooler inside
        the band, so 24.2 < 24.5 keeps it off.
        """
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_hass.states.get.return_value = _mock_cooler_state(HVACMode.OFF)

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.COOL
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.context = None
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5

        # room_temperature (24.2) < (24.0 + 0.5 = 24.5) -> else branch: OFF
        mock_self.room_temperature = 24.2

        await control_cooler(mock_self)

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF
        assert _service_calls(mock_hass, "set_hvac_mode") == []

    @pytest.mark.asyncio
    async def test_context_passed_to_service_calls(self):
        """Test that context is properly passed to service calls."""
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()

        mock_hass.states.get.return_value = _mock_cooler_state()

        mock_context = Mock()
        mock_context.id = "test_context_id"

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.OFF
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.room_temperature = 25.0
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5
        mock_self.context = mock_context

        await control_cooler(mock_self)

        # Verify context was passed
        call_kwargs = mock_hass.services.async_call.call_args[1]
        assert call_kwargs["context"] == mock_context

    @pytest.mark.asyncio
    async def test_blocking_true_for_all_calls(self):
        """Test that all service calls use blocking=True."""
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_hass.states.get.return_value = _mock_cooler_state()

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.COOL
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.context = None
        mock_self.room_temperature = 25.0
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5

        await control_cooler(mock_self)

        # All calls should have blocking=True
        for call in mock_hass.services.async_call.call_args_list:
            assert call[1]["blocking"] is True

    @pytest.mark.asyncio
    async def test_edge_case_exactly_at_threshold(self):
        """Test behavior when temperature is exactly at threshold.

        room_temperature (24.5) >= (24.0 + 0.5 = 24.5) -> True
        room_temperature (24.5) > heat_target_temperature (20.0) -> True
        -> first branch: COOL
        """
        mock_hass = Mock()
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_hass.states.get.return_value = _mock_cooler_state(HVACMode.OFF)

        mock_self = _mock_bt()
        mock_self.hass = mock_hass
        mock_self.real_trvs = dict[str, Trv]()
        mock_self.clock = FakeClock()
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.bt_hvac_mode = HVACMode.COOL
        mock_self.cooler_entity_id = "climate.cooler"
        mock_self.context = None
        mock_self.cool_target_temperature = 24.0
        mock_self.heat_target_temperature = 20.0
        mock_self.tolerance = 0.5

        # Exactly at cool_target_temperature + tolerance AND above heat_target_temperature
        mock_self.room_temperature = 24.5

        await control_cooler(mock_self)

        # room_temperature (24.5) >= 24.5 AND room_temperature (24.5) > 20.0 -> COOL
        assert [
            call.args[2]["hvac_mode"]
            for call in _service_calls(mock_hass, "set_hvac_mode")
        ] == [HVACMode.COOL]


_ABSENT = object()


def _range_attributes(
    target_temp_high=None,
    target_temp_low=None,
    supported_features=ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
    temperature=_ABSENT,
    target_temp_step=_ABSENT,
):
    """Build the attributes of a cooler that advertises a target range.

    A climate entity only publishes the attributes of the features it
    advertises, so ``temperature`` and ``target_temp_step`` stay out of the
    dict unless a caller asks for them.
    """
    attributes = {
        "target_temp_high": target_temp_high,
        "target_temp_low": target_temp_low,
        "supported_features": int(supported_features),
    }
    if temperature is not _ABSENT:
        attributes["temperature"] = temperature
    if target_temp_step is not _ABSENT:
        attributes["target_temp_step"] = target_temp_step
    return attributes


def _make_cooler_setup(
    cooler_state=HVACMode.COOL,
    cooler_temperature_attr=24.0,
    system_unit=UnitOfTemperature.CELSIUS,
    room_temperature=25.0,
    cool_target_temperature=24.0,
    heat_target_temperature=20.0,
    cooler_attributes=None,
):
    """Build a mock BT instance with a cooler in COOL demand conditions."""
    mock_hass = Mock()
    mock_hass.services = Mock()
    mock_hass.services.async_call = AsyncMock()
    mock_hass.config.units.temperature_unit = system_unit

    mock_cooler_state = Mock()
    mock_cooler_state.state = cooler_state
    mock_cooler_state.attributes = (
        {"temperature": cooler_temperature_attr}
        if cooler_attributes is None
        else cooler_attributes
    )
    mock_hass.states.get.return_value = mock_cooler_state

    mock_self = _mock_bt()
    mock_self.hass = mock_hass
    mock_self.real_trvs = dict[str, Trv]()
    mock_self.clock = FakeClock()
    mock_self.outdoor_sensor_entity_id = None
    mock_self.flow_sensor_entity_id = None
    mock_self.weather_entity_id = None
    mock_self.bt_hvac_mode = HVACMode.COOL
    mock_self.cooler_entity_id = "climate.cooler"
    mock_self.context = None
    mock_self.room_temperature = room_temperature
    mock_self.cool_target_temperature = cool_target_temperature
    mock_self.heat_target_temperature = heat_target_temperature
    mock_self.tolerance = 0.5
    return mock_self, mock_hass, mock_cooler_state


def _service_calls(mock_hass, service):
    return [
        call
        for call in mock_hass.services.async_call.call_args_list
        if call.args[1] == service
    ]


class TestControlCoolerSendCache:
    """Unit-correct dedup, resend throttle, and per-call error isolation."""

    @pytest.mark.asyncio
    async def test_fahrenheit_reported_temperature_matching_target_is_not_resent(self):
        """A cooler reporting the target in °F triggers no set_temperature."""
        # 24.0 °C is 75.2 °F; a °F cooler that publishes no step holds whole
        # degrees, so 75 °F is the target as it holds it.
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=75.0, system_unit=UnitOfTemperature.FAHRENHEIT
        )

        await control_cooler(mock_self)

        assert _service_calls(mock_hass, "set_temperature") == []

    @pytest.mark.asyncio
    async def test_fahrenheit_reported_temperature_within_the_device_step_is_not_resent(
        self,
    ):
        """A setpoint snapped onto the device's °F step is unchanged.

        The device step is a °F interval worth 0.56 K: 75 °F is 23.89 °C,
        the grid position the commanded 24.0 °C snaps to and not a setpoint
        of its own.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes={"temperature": 75.0, "target_temp_step": 1.0},
            system_unit=UnitOfTemperature.FAHRENHEIT,
            cool_target_temperature=24.0,
        )

        await control_cooler(mock_self)

        assert _service_calls(mock_hass, "set_temperature") == []

    @pytest.mark.asyncio
    async def test_fahrenheit_setpoint_beyond_the_device_step_is_written(self):
        """A setpoint the device cannot be holding is written immediately.

        The step tolerance only absorbs the device's own snapping; a genuine
        change has to reach the cooler on the first cycle.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes={"temperature": 75.0, "target_temp_step": 1.0},
            system_unit=UnitOfTemperature.FAHRENHEIT,
            cool_target_temperature=22.0,
        )

        await control_cooler(mock_self)

        # 22.0 °C is 71.6 °F; the device holds the nearest point of its grid.
        payload = _service_calls(mock_hass, "set_temperature")[0].args[2]
        assert payload == {"entity_id": "climate.cooler", "temperature": 72.0}

    @pytest.mark.asyncio
    async def test_identical_repeat_within_interval_is_throttled(self):
        """An identical command is not re-sent while feedback lags."""
        # The cooler keeps reporting a stale setpoint, so the naive
        # compare would re-send on every cycle.
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)

        await control_cooler(mock_self)
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == 1

    @pytest.mark.asyncio
    async def test_identical_repeat_after_interval_is_resent(self):
        """After the resend interval an unconfirmed command goes out again."""
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)

        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == 2

    @pytest.mark.asyncio
    async def test_changed_target_sends_immediately(self):
        """A changed desired value bypasses the resend interval."""
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)

        await control_cooler(mock_self)
        mock_self.cool_target_temperature = 23.0
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2]["temperature"] == 23.0

    @pytest.mark.asyncio
    async def test_unknown_reading_with_an_unchanged_target_sends_nothing(self):
        """A cooler that reports no setpoint is not commanded again.

        Without a reading there is nothing to compare against, so the send
        cache alone decides: the desired value is the one already written.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=None, cool_target_temperature=24.0
        )
        mock_self._cooler_last_sent = {"temperature": SentCommand(24.0, 0.0)}

        await control_cooler(mock_self)

        assert _service_calls(mock_hass, "set_temperature") == []

    @pytest.mark.asyncio
    async def test_unknown_reading_with_a_changed_target_is_written(self):
        """A missing reading does not hold back a new setpoint.

        The send cache holds a different value, so the desired one has never
        reached the cooler and goes out despite the unreadable state.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=None, cool_target_temperature=24.0
        )
        mock_self._cooler_last_sent = {"temperature": SentCommand(23.0, 0.0)}

        await control_cooler(mock_self)

        payload = _service_calls(mock_hass, "set_temperature")[0].args[2]
        assert payload == {"entity_id": "climate.cooler", "temperature": 24.0}

    @pytest.mark.asyncio
    async def test_quantized_device_reading_is_accepted_without_resend(self):
        """A device that snaps the setpoint onto its own grid gets one send.

        The device publishes no step, so the command goes out on the grid its
        reports are compared with, 22.5 for a desired 22.4. The device answers
        with a reported 22.0. That settled reading counts as convergence, so
        the identical command is not re-sent even after the resend interval
        expires.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=22.0, cool_target_temperature=22.4
        )

        await control_cooler(mock_self)
        # Post-send cycle observes the device's quantized reading.
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        # Nothing changed after the resend interval: still converged.
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == 1

    @pytest.mark.asyncio
    async def test_reported_drift_after_settling_triggers_resend(self):
        """A reported value that moves off its settled reading is corrected."""
        mock_self, mock_hass, mock_cooler_state = _make_cooler_setup(
            cooler_temperature_attr=22.0, cool_target_temperature=22.4
        )

        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        # The device leaves its settled reading (external change).
        mock_cooler_state.attributes = {"temperature": 24.0}
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2]["temperature"] == 22.5

    @pytest.mark.asyncio
    async def test_changed_target_overrides_quantization_acceptance(self):
        """A new desired value sends immediately despite a settled reading."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=22.0, cool_target_temperature=22.4
        )

        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        mock_self.cool_target_temperature = 23.0
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2]["temperature"] == 23.0

    @pytest.mark.asyncio
    async def test_a_failed_send_keeps_the_settled_reading_of_the_previous_one(self):
        """A rejected write leaves the device on its answer to the one before.

        The settled reading belongs to the write in the send cache, so a
        failure that puts the previous write back puts its answer back too.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=22.0, cool_target_temperature=22.4
        )
        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        last_sent = cooler_send_cache(mock_self)
        assert last_sent["temperature_settled"] == 22.0

        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )
        mock_self.cool_target_temperature = 23.0
        await control_cooler(mock_self)

        assert last_sent_cooler_temperature(mock_self) == 22.5
        assert last_sent["temperature_settled"] == 22.0

    @pytest.mark.asyncio
    async def test_failed_set_temperature_still_attempts_hvac_mode(self):
        """A failing set_temperature does not suppress set_hvac_mode."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )

        async def _fail_set_temperature(domain, service, *args, **kwargs):
            if service == "set_temperature":
                raise HomeAssistantError("device rejected the command")

        mock_hass.services.async_call = AsyncMock(side_effect=_fail_set_temperature)

        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[0].args[2]["hvac_mode"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_failed_send_does_not_prime_the_send_cache(self):
        """A failed command leaves the cache empty and is retried once paced.

        The retry follows the failure backoff rather than the resend
        throttle, so it goes out one backoff base later.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)

        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )
        await control_cooler(mock_self)

        assert last_sent_cooler_temperature(mock_self) is None

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S / 2
        await control_cooler(mock_self)
        assert _service_calls(mock_hass, "set_temperature") == []

        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S / 2
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == 1
        assert last_sent_cooler_temperature(mock_self) == 24.0

    @pytest.mark.asyncio
    async def test_connection_error_on_set_temperature_still_attempts_hvac_mode(self):
        """A raw ConnectionError from set_temperature does not skip set_hvac_mode.

        Cloud integrations can propagate non-HomeAssistantError exceptions
        through the service call; one failing channel must not abort the other.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )

        async def _fail_set_temperature(domain, service, *args, **kwargs):
            if service == "set_temperature":
                raise ConnectionError("cloud endpoint unreachable")

        mock_hass.services.async_call = AsyncMock(side_effect=_fail_set_temperature)

        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[0].args[2]["hvac_mode"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_a_command_the_library_cancelled_counts_as_a_failure(self):
        """A cancelled set_temperature is paced like a failure; the mode still goes.

        The Z-Wave JS and Matter clients cancel every command in flight when
        their connection drops. The cancellation reaches this task, which
        nobody cancelled, and has to stay inside the cooler pass: let through,
        it ends the control loop that runs the pass.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )

        async def _cancel_set_temperature(domain, service, *args, **kwargs):
            if service == "set_temperature":
                future = asyncio.get_running_loop().create_future()
                future.cancel()
                await future

        mock_hass.services.async_call = AsyncMock(side_effect=_cancel_set_temperature)

        await control_cooler(mock_self)

        assert last_sent_cooler_temperature(mock_self) is None
        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[0].args[2]["hvac_mode"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_cancelling_the_cooler_pass_still_ends_it(self):
        """A cancellation of the pass itself propagates out of the service call."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )
        started = asyncio.Event()

        async def _hang(*_args, **_kwargs):
            started.set()
            await asyncio.Event().wait()

        mock_hass.services.async_call = AsyncMock(side_effect=_hang)

        task = asyncio.create_task(control_cooler(mock_self))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    @pytest.mark.asyncio
    async def test_timeout_error_on_hvac_mode_call_does_not_propagate(self):
        """A raw TimeoutError from set_hvac_mode is logged, not raised."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )

        async def _fail_set_hvac_mode(domain, service, *args, **kwargs):
            if service == "set_hvac_mode":
                raise TimeoutError("cloud call timed out")

        mock_hass.services.async_call = AsyncMock(side_effect=_fail_set_hvac_mode)

        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

    @pytest.mark.asyncio
    async def test_run_of_failures_is_paced_by_an_exponential_backoff(self):
        """A device rejecting every write is retried ever more slowly.

        A rejected command primes no send timestamp, so the resend throttle
        cannot pace it. Without a backoff of its own the retry would go out
        on every control cycle — hammering exactly the cloud device whose
        rate limit caused the rejection in the first place.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )
        accepted = set()
        attempts: dict[str, list[float]] = {"set_temperature": [], "set_hvac_mode": []}

        async def accept_once_then_fail(domain, service, data, **kwargs):
            attempts[service].append(mock_self.clock.monotonic_value)
            if service in accepted:
                raise ConnectionError("cloud rate limit reached")
            accepted.add(service)

        mock_hass.services.async_call = AsyncMock(side_effect=accept_once_then_fail)

        # Two hours: long enough for the backoff to reach its ceiling and hold
        # there for a full wait, so the ceiling is measured rather than assumed.
        elapsed = 0.0
        while elapsed < 7200.0:
            mock_self.clock.monotonic_value = elapsed
            await control_cooler(mock_self)
            elapsed += 5.0

        # 1440 cycles in the two hours. The resend throttle alone would pace
        # the first of them and nothing after that: its timestamp advances on
        # a successful send only, so once the device starts rejecting it stops
        # moving and every later cycle finds the window open — 1393 calls per
        # channel, measured with the backoff disabled.
        for service, stamps in attempts.items():
            assert len(stamps) <= 12, service
            gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
            assert min(gaps) >= COOLER_FAILURE_BACKOFF_BASE_S, service
            # The run is long enough to be pinned at the ceiling.
            assert max(gaps) == COOLER_FAILURE_BACKOFF_MAX_S, service
            # The spacing grows rather than staying at the base.
            assert gaps[-1] > gaps[0], service

    @pytest.mark.asyncio
    async def test_one_transient_failure_does_not_defer_the_cooler_off(self):
        """A hiccup on the way to OFF is retried well inside a resend interval.

        The resend interval respects the compressor's protection window, and
        a rejected command never reached the compressor: the backoff paces
        the retry only so a rate-limited endpoint is not hammered, which is a
        much shorter wait.
        """
        assert COOLER_FAILURE_BACKOFF_BASE_S < COOLER_RESEND_INTERVAL_S

        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=24.0,
            room_temperature=20.0,
        )
        mock_self.bt_hvac_mode = HVACMode.OFF

        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[0].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_a_changed_target_only_waits_the_backoff_base(self):
        """A new setpoint is a new command and skips the run's grown wait.

        It does not skip the base, though: a channel whose last attempt was
        rejected keeps its floor whatever the payload says, so a desired
        value alternating between two rejected commands cannot buy itself a
        write on every cycle.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)

        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )
        for _ in range(4):
            mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
            await control_cooler(mock_self)

        # A run of four: the same setpoint would now wait eight bases.
        mock_hass.services.async_call = AsyncMock()
        mock_self.cool_target_temperature = 23.0
        await control_cooler(mock_self)
        assert _service_calls(mock_hass, "set_temperature") == []

        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 1
        assert temperature_calls[0].args[2]["temperature"] == 23.0

    @pytest.mark.asyncio
    async def test_a_different_rejected_command_starts_its_own_run(self):
        """The counter counts the run the gate prices.

        A command replacing the rejected one resets the run: the gate prices
        the retry of that command as the first of a run, so a counter that
        kept adding to the run before it would describe something else.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)
        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )

        for _ in range(4):
            mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
            await control_cooler(mock_self)

        # A different setpoint is rejected once: a run of one, not of five.
        mock_self.cool_target_temperature = 23.0
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == 1

    @pytest.mark.asyncio
    async def test_a_long_run_of_failures_cannot_overflow_the_backoff(self):
        """The run stops counting before the exponent leaves float range.

        The control queue swallows whatever control_cooler raises, so an
        arithmetic error here would take cooler control out until the next
        reload — and a device that rejects every write reaches the exponent
        that overflows in about three weeks.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)
        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )

        attempts = 1100
        for _ in range(attempts):
            mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
            await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == attempts
        assert (
            mock_self._cooler_last_sent["temperature_failed"].count
            == COOLER_FAILURE_BACKOFF_MAX_RUN
        )

    @pytest.mark.asyncio
    async def test_a_successful_temperature_send_clears_the_failure_run(self):
        """Recovery makes the next failure the first of a new run.

        A run that survived recovery would price the retry after the next
        single failure at the wait the old run had grown to, so the fresh run
        has to be measured while it is still short.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_temperature_attr=20.0)

        _fail = AsyncMock(side_effect=HomeAssistantError("device rejected the command"))
        mock_hass.services.async_call = _fail
        for _ in range(4):
            mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
            await control_cooler(mock_self)

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        # One rejection after the recovery: a run of one, so the retry waits
        # a single base rather than the eight the cleared run had reached.
        mock_hass.services.async_call = _fail
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_temperature")) == 1

    @pytest.mark.asyncio
    async def test_a_successful_mode_send_clears_the_failure_run(self):
        """The mode channel clears its run the same way the temperature does."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=24.0
        )

        _fail = AsyncMock(side_effect=HomeAssistantError("device rejected the command"))
        mock_hass.services.async_call = _fail
        for _ in range(4):
            mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
            await control_cooler(mock_self)

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

        mock_hass.services.async_call = _fail
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mock_hass.services.async_call = AsyncMock()
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

    @pytest.mark.asyncio
    async def test_the_backoff_keys_on_both_bounds_of_a_range_payload(self):
        """A range write carries the heating target, so the key must too.

        The payload the device rejected and the payload a moved heating
        target produces differ in the lower bound alone; a key blind to it
        would price the second as a retry of the first.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=20.0, target_temp_low=19.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("device rejected the command")
        )
        for _ in range(4):
            mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_MAX_S
            await control_cooler(mock_self)

        # A run of four on (24.0, 20.0): that payload would wait eight bases.
        mock_hass.services.async_call = AsyncMock()
        mock_self.heat_target_temperature = 21.0
        mock_self.clock.monotonic_value += COOLER_FAILURE_BACKOFF_BASE_S
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 1
        assert temperature_calls[0].args[2]["target_temp_low"] == 21.0

    @pytest.mark.asyncio
    async def test_failed_mode_command_is_paced_by_its_own_backoff(self):
        """The mode channel carries the same backoff as the temperature one."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=24.0
        )

        attempts: list[float] = []

        async def fail_mode(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                attempts.append(mock_self.clock.monotonic_value)
                raise ConnectionError("cloud rate limit reached")

        mock_hass.services.async_call = AsyncMock(side_effect=fail_mode)

        # Long enough for the backoff to double several times from its base,
        # and stepped far finer than the shortest wait.
        window = COOLER_FAILURE_BACKOFF_BASE_S * 64
        step = COOLER_FAILURE_BACKOFF_BASE_S / 5
        elapsed = 0.0
        while elapsed < window:
            mock_self.clock.monotonic_value = elapsed
            await control_cooler(mock_self)
            elapsed += step

        # The mode channel never gets a command through, so the resend
        # throttle never starts and every one of the 320 cycles would carry a
        # command; the backoff brings that down to a handful.
        assert 1 < len(attempts) < 10
        gaps = [b - a for a, b in zip(attempts, attempts[1:], strict=False)]
        assert min(gaps) >= COOLER_FAILURE_BACKOFF_BASE_S
        assert gaps[-1] > gaps[0]


class TestControlCoolerHeldOff:
    """A cooler held off receives no setpoint; one switched on gets COOL first.

    Some integrations switch an air conditioner that is off into cooling on
    any setpoint write, and some drop a setpoint written while it is off.
    """

    @pytest.mark.asyncio
    async def test_a_new_target_is_not_written_while_the_room_is_off(self):
        """Moving the cooling target of a room that is off leaves the unit alone."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        mock_self.bt_hvac_mode = HVACMode.OFF
        await control_cooler(mock_self)
        assert mock_hass.services.async_call.call_args_list == []

        mock_self.cool_target_temperature = 22.0
        await control_cooler(mock_self)

        assert mock_hass.services.async_call.call_args_list == []

    @pytest.mark.asyncio
    async def test_a_new_target_is_not_written_while_the_room_is_inside_the_band(self):
        """A room already below the cooling target does not start the unit."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            room_temperature=22.0,
            cool_target_temperature=23.0,
        )
        mock_self.bt_hvac_mode = HVACMode.HEAT_COOL

        await control_cooler(mock_self)

        assert mock_hass.services.async_call.call_args_list == []
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_a_unit_that_ignores_setpoints_while_off_is_not_written_again(self):
        """A unit that keeps its own setpoint while off gets no resend loop."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            room_temperature=22.0,
            cool_target_temperature=23.0,
        )
        mock_self.bt_hvac_mode = HVACMode.HEAT_COOL

        for _ in range(6):
            await control_cooler(mock_self)
            mock_self.clock.advance(COOLER_RESEND_INTERVAL_S + 1.0)

        assert _service_calls(mock_hass, "set_temperature") == []

    @pytest.mark.asyncio
    async def test_a_unit_switched_on_gets_its_mode_before_its_setpoint(self):
        """The setpoint follows the COOL that starts the unit."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            room_temperature=25.0,
            cool_target_temperature=22.0,
        )

        await control_cooler(mock_self)

        calls = mock_hass.services.async_call.call_args_list
        assert [(call.args[1], call.args[2]) for call in calls] == [
            (
                "set_hvac_mode",
                {"entity_id": "climate.cooler", "hvac_mode": HVACMode.COOL},
            ),
            ("set_temperature", {"entity_id": "climate.cooler", "temperature": 22.0}),
        ]

    @pytest.mark.asyncio
    async def test_a_failed_switch_on_still_writes_the_setpoint(self):
        """A mode command the device rejects does not hold the setpoint back."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            room_temperature=25.0,
            cool_target_temperature=22.0,
        )

        async def reject_the_mode(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                raise HomeAssistantError("unit unreachable")

        mock_hass.services.async_call.side_effect = reject_the_mode

        await control_cooler(mock_self)

        assert [
            call.args[2]["temperature"]
            for call in _service_calls(mock_hass, "set_temperature")
        ] == [22.0]


class TestControlCoolerModeResendAfterAReportedMove:
    """A cooler that moved since the last mode command is not held by the throttle.

    The room is off, so the cooling channel decides OFF, and the cooler starts
    out cooling. The first cycle sends OFF; the cycles after it find the
    cooler reporting COOL again.
    """

    @staticmethod
    def _cooler_switched_off():
        mock_self, mock_hass, mock_cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.COOL
        )
        mock_self.bt_hvac_mode = HVACMode.OFF
        return mock_self, mock_hass, mock_cooler_state

    @staticmethod
    def _report_a_move(mock_self):
        """Record a mode change the cooler reported, as its event handler does."""
        cooler_send_cache(mock_self)["hvac_mode_reported"] = mock_self.clock.monotonic()

    @staticmethod
    def _mode_commands(mock_hass):
        return [
            call.args[2]["hvac_mode"]
            for call in _service_calls(mock_hass, "set_hvac_mode")
        ]

    @pytest.mark.asyncio
    async def test_a_cooler_that_has_not_answered_yet_is_not_sent_the_mode_again(self):
        """Still reporting the old mode is the reply on its way."""
        mock_self, mock_hass, _ = self._cooler_switched_off()

        await control_cooler(mock_self)
        mock_self.clock.advance(60.0)
        await control_cooler(mock_self)

        assert self._mode_commands(mock_hass) == [HVACMode.OFF]

    @pytest.mark.asyncio
    async def test_a_cooler_that_moved_after_the_command_is_sent_it_again(self):
        """A remote that starts the unit again is answered at once."""
        mock_self, mock_hass, _ = self._cooler_switched_off()

        await control_cooler(mock_self)
        mock_self.clock.advance(60.0)
        self._report_a_move(mock_self)
        await control_cooler(mock_self)

        assert self._mode_commands(mock_hass) == [HVACMode.OFF, HVACMode.OFF]

    @pytest.mark.asyncio
    async def test_a_move_reported_before_the_command_does_not_count(self):
        """A change older than the command says nothing about the reply."""
        mock_self, mock_hass, _ = self._cooler_switched_off()
        self._report_a_move(mock_self)
        mock_self.clock.advance(1.0)

        await control_cooler(mock_self)
        mock_self.clock.advance(60.0)
        await control_cooler(mock_self)

        assert self._mode_commands(mock_hass) == [HVACMode.OFF]

    @pytest.mark.asyncio
    async def test_a_cooler_that_keeps_moving_gets_one_early_resend_per_interval(self):
        """A device fighting the command is not sent it on every report."""
        mock_self, mock_hass, _ = self._cooler_switched_off()

        await control_cooler(mock_self)
        for _ in range(4):
            mock_self.clock.advance(30.0)
            self._report_a_move(mock_self)
            await control_cooler(mock_self)
        assert self._mode_commands(mock_hass) == [HVACMode.OFF, HVACMode.OFF]

        mock_self.clock.advance(COOLER_RESEND_INTERVAL_S)
        await control_cooler(mock_self)
        mock_self.clock.advance(30.0)
        self._report_a_move(mock_self)
        await control_cooler(mock_self)

        assert self._mode_commands(mock_hass) == [HVACMode.OFF] * 4

    @pytest.mark.asyncio
    async def test_a_rejected_early_resend_waits_out_the_failure_backoff(self):
        """A device refusing the command is not hammered on every cycle."""
        mock_self, mock_hass, _ = self._cooler_switched_off()
        await control_cooler(mock_self)
        mock_self.clock.advance(60.0)
        self._report_a_move(mock_self)
        mock_hass.services.async_call.side_effect = HomeAssistantError("refused")

        await control_cooler(mock_self)
        mock_self.clock.advance(COOLER_FAILURE_BACKOFF_BASE_S / 2)
        await control_cooler(mock_self)
        assert self._mode_commands(mock_hass) == [HVACMode.OFF, HVACMode.OFF]

        mock_self.clock.advance(COOLER_FAILURE_BACKOFF_BASE_S / 2)
        await control_cooler(mock_self)
        mock_self.clock.advance(COOLER_FAILURE_BACKOFF_BASE_S)
        await control_cooler(mock_self)

        assert self._mode_commands(mock_hass) == [HVACMode.OFF] * 3


class TestControlCoolerContactSuppression:
    """An open window or door suppresses the cooler as it does the TRVs."""

    @pytest.mark.asyncio
    async def test_open_contact_turns_a_running_cooler_off(self):
        """A room that cannot reach its target must not keep the unit running."""
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_state=HVACMode.COOL)
        mock_self.contact_open = True

        await control_cooler(mock_self)

        calls = mock_hass.services.async_call.call_args_list
        assert [call.args[1] for call in calls] == ["set_hvac_mode"]
        assert calls[0].args[2]["hvac_mode"] == HVACMode.OFF
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_open_contact_does_not_start_the_cooler(self):
        """The suppression holds for a unit that is already off."""
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_state=HVACMode.OFF)
        mock_self.contact_open = True

        await control_cooler(mock_self)

        assert _service_calls(mock_hass, "set_hvac_mode") == []

    @pytest.mark.asyncio
    async def test_closed_contact_still_cools(self):
        """The gate must not swallow the normal demand."""
        mock_self, mock_hass, _ = _make_cooler_setup(cooler_state=HVACMode.OFF)

        await control_cooler(mock_self)

        modes = _service_calls(mock_hass, "set_hvac_mode")
        assert [c.args[2]["hvac_mode"] for c in modes] == [HVACMode.COOL]

    @pytest.mark.asyncio
    async def test_open_contact_writes_no_setpoint(self):
        """A suppressed cooler receives no setpoint, so a dial turn survives."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=28.0,
            cool_target_temperature=25.0,
        )
        mock_self.contact_open = True
        # A cooling period ran before the airing, one full resend interval
        # back, so the send cache holds the setpoint that reached the unit and
        # the throttle cannot be what holds this cycle's write.
        mock_self._cooler_last_sent = {"temperature": SentCommand(22.0, 0.0)}
        mock_self.clock.advance(COOLER_RESEND_INTERVAL_S + 1.0)

        await control_cooler(mock_self)

        assert _service_calls(mock_hass, "set_temperature") == []
        # A cycle that attempted nothing recorded nothing, so the cache still
        # describes the last setpoint the unit actually received and the
        # resend throttle keeps pacing the channel the suppression resumes.
        assert mock_self._cooler_last_sent["temperature"] == SentCommand(22.0, 0.0)

    @pytest.mark.asyncio
    async def test_closed_contact_resumes_the_setpoint_write(self):
        """The temperature channel comes back on the cycle the contact shuts."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=28.0,
            room_temperature=27.0,
            cool_target_temperature=25.0,
        )
        mock_self.contact_open = True
        await control_cooler(mock_self)
        assert _service_calls(mock_hass, "set_temperature") == []

        mock_self.contact_open = False
        await control_cooler(mock_self)

        temps = _service_calls(mock_hass, "set_temperature")
        assert [c.args[2]["temperature"] for c in temps] == [25.0]

    @pytest.mark.asyncio
    async def test_a_held_contact_commands_off_once_over_several_cycles(self):
        """A whole airing is one command, not a write per cycle.

        The clock passes the resend interval between cycles, so the quiet
        that follows the first command is the suppression's doing and not
        the throttle's.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=28.0,
            cool_target_temperature=25.0,
        )
        mock_self.contact_open = True

        for _ in range(4):
            await control_cooler(mock_self)
            # The unit answers the command the way a real one would.
            cooler_state.state = HVACMode.OFF
            mock_self.clock.advance(COOLER_RESEND_INTERVAL_S + 1.0)

        modes = _service_calls(mock_hass, "set_hvac_mode")
        assert [c.args[2]["hvac_mode"] for c in modes] == [HVACMode.OFF]
        assert _service_calls(mock_hass, "set_temperature") == []


class TestControlCoolerModeHysteresis:
    """The COOL/OFF decision spans a band rather than a single threshold."""

    # cool_target_temperature + tolerance for the values _make_cooler_setup uses.
    SWITCH_ON_AT = 24.5
    # The satisfied side of the band is the cooling target itself, because the
    # tolerance _make_cooler_setup uses is wider than COOLER_MODE_HYSTERESIS_K.
    HOLD_UNTIL = 24.0

    @staticmethod
    def _make_compliant(mock_hass, cooler_state):
        """Let the fake cooler apply whatever it is commanded."""

        async def apply(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                cooler_state.state = data["hvac_mode"]
            else:
                cooler_state.attributes = {"temperature": data["temperature"]}

        mock_hass.services.async_call = AsyncMock(side_effect=apply)

    @pytest.mark.asyncio
    async def test_room_temperature_resting_on_the_threshold_is_not_written_every_cycle(
        self,
    ):
        """A hundredth of a degree of sensor noise must not drive the cooler.

        A changed desired mode bypasses the resend throttle by design, so a
        single threshold turns every flip into a write — and a fully
        compliant device gets commanded at the whole control-cycle rate.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        self._make_compliant(mock_hass, cooler_state)

        cycles = 0
        elapsed = 0.0
        while elapsed < 3600.0:
            mock_self.clock.monotonic_value = elapsed
            mock_self.room_temperature = self.SWITCH_ON_AT + (
                0.005 if cycles % 2 == 0 else -0.005
            )
            await control_cooler(mock_self)
            elapsed += 5.0
            cycles += 1

        assert cycles == 720
        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

    @pytest.mark.parametrize(
        "tolerance",
        [
            pytest.param(0.1, id="celsius_sensor_step"),
            pytest.param(round(0.1 * 5.0 / 9.0, 4), id="fahrenheit_sensor_step"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_tolerance_under_the_minimum_band_is_widened_to_it(self, tolerance):
        """A configured tolerance narrower than the minimum band still holds.

        The room dithers by one step of a 0.1 °C sensor around the cooling
        target. Without the minimum band the two edges would sit a tenth of a
        degree apart with the switch-off edge on the target — the value a
        working air conditioner parks the room at — and every step across it
        would be a genuinely changed mode, which the resend throttle passes
        through by design. A tolerance configured in Fahrenheit reaches the
        band as Celsius, so 0.1 °F arrives as 0.0556 K and is narrower still.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        mock_self.tolerance = tolerance
        assert mock_self.tolerance < COOLER_MODE_HYSTERESIS_K
        self._make_compliant(mock_hass, cooler_state)

        elapsed = 0.0
        for _ in range(5):
            for room_temperature in (24.1, 24.0, 23.9, 24.0):
                mock_self.clock.monotonic_value = elapsed
                mock_self.room_temperature = room_temperature
                await control_cooler(mock_self)
                assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL
                elapsed += 5.0

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[0].args[2]["hvac_mode"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_cooling_stops_once_the_room_leaves_the_band(self):
        """The band delays the switch-off, it does not prevent it."""
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        self._make_compliant(mock_hass, cooler_state)

        await control_cooler(mock_self)
        assert (
            _service_calls(mock_hass, "set_hvac_mode")[-1].args[2]["hvac_mode"]
            == HVACMode.COOL
        )

        # Just above the hold edge, so still inside the band.
        mock_self.room_temperature = self.HOLD_UNTIL + 0.1
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

        # Below the band.
        mock_self.room_temperature = self.HOLD_UNTIL - 0.1
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_cooling_starts_a_tolerance_above_the_cooling_target(self):
        """The switch-on edge sits at cool_target_temperature + tolerance.

        The tolerance delays the switch-on so the room settles at or above the
        cooling target; a band read off the other side of the target would
        command COOL while the room is already below what the user asked for.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        self._make_compliant(mock_hass, cooler_state)

        # A hundredth of a degree short of the switch-on edge.
        mock_self.room_temperature = self.SWITCH_ON_AT - 0.01
        await control_cooler(mock_self)
        assert _service_calls(mock_hass, "set_hvac_mode") == []

        # Exactly on the switch-on point.
        mock_self.room_temperature = self.SWITCH_ON_AT
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[0].args[2]["hvac_mode"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_the_room_is_held_inside_the_band_once_cooling_was_decided(self):
        """Between the two edges the decided COOL state survives.

        The band is the whole point of the tolerance: the cooler runs the room
        from the switch-on edge down to the cooling target instead of chasing a
        single threshold.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        self._make_compliant(mock_hass, cooler_state)

        mock_self.room_temperature = self.SWITCH_ON_AT
        await control_cooler(mock_self)
        assert (
            _service_calls(mock_hass, "set_hvac_mode")[-1].args[2]["hvac_mode"]
            == HVACMode.COOL
        )

        for margin in (0.4, 0.2, 0.0):
            mock_self.room_temperature = self.HOLD_UNTIL + margin
            mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
            await control_cooler(mock_self)
            assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

        mock_self.room_temperature = self.HOLD_UNTIL - 0.01
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_the_default_tolerance_switches_on_at_the_cooling_target(self):
        """Without a configured tolerance the band collapses onto the target.

        The minimum band width still applies below the target, so the decision
        is stable, but it buys decision stability and not a colder room: the
        switch-on edge stays on the cooling target.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        mock_self.tolerance = 0.0
        self._make_compliant(mock_hass, cooler_state)

        mock_self.room_temperature = 23.99
        await control_cooler(mock_self)
        assert _service_calls(mock_hass, "set_hvac_mode") == []

        mock_self.room_temperature = 24.0
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert (
            _service_calls(mock_hass, "set_hvac_mode")[-1].args[2]["hvac_mode"]
            == HVACMode.COOL
        )

        # Inside the minimum band the guard borrows from below the target.
        mock_self.room_temperature = 23.9
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

        mock_self.room_temperature = 23.7
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_the_heating_target_ends_the_hold_inside_the_band(self):
        """The heating target outranks the hold edge as well as the entry edge.

        The minimum band width reaches below the cooling target, so a heat/cool
        gap narrower than COOLER_MODE_HYSTERESIS_K puts the hold edge inside the
        range the TRVs are heating towards. The heating target ends the hold
        there instead of letting the cooler work against them.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            heat_target_temperature=23.9,
        )
        mock_self.tolerance = 0.0
        self._make_compliant(mock_hass, cooler_state)

        # On the switch-on edge and above the heating target, so COOL is
        # decided and the hold edge at 23.8 is primed.
        mock_self.room_temperature = 24.0
        await control_cooler(mock_self)
        assert (
            _service_calls(mock_hass, "set_hvac_mode")[-1].args[2]["hvac_mode"]
            == HVACMode.COOL
        )

        # Still above the hold edge, but no longer above the heating target.
        mock_self.room_temperature = 23.85
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_a_room_resting_on_the_heating_target_ends_the_hold(self):
        """The floor is strict: the heating target itself is not above it.

        A heating target one step under the cooling target is the closest the
        ordering guarantee allows, and the hold edge borrowed from below the
        cooling target reaches past it. The room sitting exactly on the
        heating target is the only point where the floor's strictness is
        visible, and there the cooler stops.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            heat_target_temperature=23.9,
        )
        mock_self.tolerance = 0.0
        self._make_compliant(mock_hass, cooler_state)

        # On the switch-on edge and above the heating target, so COOL is
        # decided and the hold edge at 23.8 is primed.
        mock_self.room_temperature = 24.0
        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL

        # Above the hold edge and exactly on the heating target.
        mock_self.room_temperature = 23.9
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF
        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_the_floor_sits_on_the_heating_target_not_a_tolerance_below(self):
        """The tolerance widens the band above; it never lowers the floor.

        A tolerance narrower than COOLER_MODE_HYSTERESIS_K is the only way the
        hold edge reaches under the heating target, so it is the only place the
        floor's height is visible at all. A floor read a tolerance lower would
        let the air conditioner run that whole tolerance into the range the
        TRVs are heating towards, and the two would work against each other.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            heat_target_temperature=23.9,
        )
        mock_self.tolerance = 0.05
        assert mock_self.tolerance < COOLER_MODE_HYSTERESIS_K
        self._make_compliant(mock_hass, cooler_state)

        # On the switch-on edge, so COOL is decided and the hold edge at 23.85
        # — below the heating target — is primed.
        mock_self.room_temperature = 24.05
        await control_cooler(mock_self)
        assert (
            _service_calls(mock_hass, "set_hvac_mode")[-1].args[2]["hvac_mode"]
            == HVACMode.COOL
        )

        # Above both the hold edge and the heating target: the hold stands.
        mock_self.room_temperature = 23.95
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_hvac_mode")) == 1

        # Under the heating target and still above the hold edge, and above a
        # heating target lowered by the tolerance as well. The floor read at
        # the heating target itself is the only thing that stops the cooler
        # here.
        mock_self.room_temperature = 23.87
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF
        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.parametrize(
        ("tolerance", "switch_on", "lowest_holding"),
        [
            pytest.param(0.3, 24.3, 24.0, id="tolerance_over_the_minimum_band"),
            pytest.param(0.1, 24.1, 23.9, id="tolerance_under_the_minimum_band"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_documented_example_decides_the_documented_edges(
        self, tolerance, switch_on, lowest_holding
    ):
        """The cooling example in docs/Configuration/configuration.md, executed.

        With a cooling target of 24.0, a tolerance of 0.3 starts cooling at
        24.3 and keeps cooling until the room is back below 24.0. A tolerance
        of 0.1 is narrower than the minimum band, so the hold edge moves to
        23.9 while the switch-on edge stays at 24.1.
        """

        async def _decide(room_temperature, latched):
            mock_self, _, _ = _make_cooler_setup(
                cooler_state=HVACMode.OFF,
                cooler_temperature_attr=24.0,
                cool_target_temperature=24.0,
                room_temperature=room_temperature,
            )
            mock_self.tolerance = tolerance
            if latched is not None:
                mock_self._cooler_last_sent = {"hvac_mode_decided": latched}
            await control_cooler(mock_self)
            return mock_self._cooler_last_sent["hvac_mode_decided"]

        assert await _decide(switch_on, None) == HVACMode.COOL
        assert await _decide(round(switch_on - 0.01, 2), None) == HVACMode.OFF
        assert await _decide(lowest_holding, HVACMode.COOL) == HVACMode.COOL
        assert (
            await _decide(round(lowest_holding - 0.01, 2), HVACMode.COOL)
            == HVACMode.OFF
        )

    @pytest.mark.asyncio
    async def test_a_rejected_command_still_latches_the_decision(self):
        """A device rejecting every command must not unlatch the band.

        The latch carries the decision and not the send, so the hold edge
        stays reachable while the cooler keeps raising errors and the send
        cache stays empty.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=20.0
        )
        mock_self.room_temperature = self.SWITCH_ON_AT
        mock_hass.services.async_call = AsyncMock(
            side_effect=HomeAssistantError("cooler offline")
        )

        await control_cooler(mock_self)

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL
        assert "hvac_mode" not in mock_self._cooler_last_sent
        assert last_sent_cooler_temperature(mock_self) is None

    @pytest.mark.asyncio
    async def test_an_alternating_decision_is_not_written_every_cycle(self):
        """A cooler in a mode BT never commands must not defeat the band.

        ``dry`` is neither COOL nor OFF, so the device differs from whatever
        BT decides and every cycle wants to write. A band that read the last
        successful send would never move on a device that accepts nothing:
        the room resting on the switch-on point would flip the decision every
        cycle, and each flip would reach the retry gate as a new command
        rather than as a retry.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state="dry",
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        attempts: list[float] = []

        async def always_fail(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                attempts.append(mock_self.clock.monotonic_value)
            raise ConnectionError("cloud rate limit reached")

        mock_hass.services.async_call = AsyncMock(side_effect=always_fail)

        cycles = 0
        elapsed = 0.0
        while elapsed < 3600.0:
            mock_self.clock.monotonic_value = elapsed
            mock_self.room_temperature = self.SWITCH_ON_AT + (
                0.005 if cycles % 2 == 0 else -0.005
            )
            await control_cooler(mock_self)
            elapsed += 5.0
            cycles += 1

        assert cycles == 720
        # Paced by the failure backoff instead of by the control-cycle rate.
        assert len(attempts) < 10
        gaps = [b - a for a, b in zip(attempts, attempts[1:], strict=False)]
        assert min(gaps) >= COOLER_FAILURE_BACKOFF_BASE_S

    @pytest.mark.asyncio
    async def test_the_band_follows_the_decided_mode_not_the_reported_one(self):
        """An externally switched-off cooler is put back into the band's state.

        The device's reported mode lags a command and can be changed from
        outside Better Thermostat, so reading the band's state off it would
        abandon cooling inside the band.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        self._make_compliant(mock_hass, cooler_state)

        await control_cooler(mock_self)

        cooler_state.state = HVACMode.OFF
        mock_self.room_temperature = self.SWITCH_ON_AT - 0.1
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 2
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_a_running_cooler_seeds_the_hold_edge(self):
        """A restart must not stop a cooler that is running inside the band.

        The latch holds no decision after a restart or a config-entry reload,
        and the room sitting between the two edges is below the switch-on
        point. Reading the reported mode as the band's starting state keeps the
        unit running down to the cooling target.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            room_temperature=24.1,
        )
        self._make_compliant(mock_hass, cooler_state)

        await control_cooler(mock_self)

        assert _service_calls(mock_hass, "set_hvac_mode") == []
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_a_running_cooler_is_still_released_below_the_cooling_target(self):
        """Seeding from the reported mode never cools past the cooling target."""
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            room_temperature=self.HOLD_UNTIL - 0.1,
        )
        self._make_compliant(mock_hass, cooler_state)

        await control_cooler(mock_self)

        mode_calls = _service_calls(mock_hass, "set_hvac_mode")
        assert len(mode_calls) == 1
        assert mode_calls[-1].args[2]["hvac_mode"] == HVACMode.OFF

    @pytest.mark.parametrize(
        ("reported_mode", "decided"),
        [
            pytest.param(HVACMode.COOL, HVACMode.COOL, id="cool"),
            pytest.param(HVACMode.HEAT_COOL, HVACMode.OFF, id="heat_cool"),
            pytest.param(HVACMode.AUTO, HVACMode.OFF, id="auto"),
            pytest.param(HVACMode.DRY, HVACMode.OFF, id="dry"),
            pytest.param(HVACMode.FAN_ONLY, HVACMode.OFF, id="fan_only"),
            pytest.param(HVACMode.OFF, HVACMode.OFF, id="off"),
        ],
    )
    @pytest.mark.asyncio
    async def test_only_a_reported_cool_seeds_the_hold_edge(
        self, reported_mode, decided
    ):
        """Any other reported mode leaves the unlatched decision at the entry edge.

        The seed answers one question: is the unit already cooling the room
        down through the band? ``heat_cool``, ``auto``, ``dry`` and
        ``fan_only`` are modes the cooler can rest in without cooling towards
        the target, so a room below the switch-on edge is a room the band has
        not been entered for.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=reported_mode,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            room_temperature=self.HOLD_UNTIL + 0.1,
        )
        self._make_compliant(mock_hass, cooler_state)

        await control_cooler(mock_self)

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == decided
        sent = [
            call.args[2]["hvac_mode"]
            for call in _service_calls(mock_hass, "set_hvac_mode")
        ]
        assert sent == ([] if reported_mode == decided else [decided])

    @pytest.mark.asyncio
    async def test_the_latch_outranks_a_cooler_reporting_cool(self):
        """A latched OFF is the band's state even while the device says ``cool``.

        The reported mode lags a command by one state update and can be set
        from outside Better Thermostat. Reading it once the latch holds a
        decision would put the room back inside a band the decision has
        already left.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.COOL,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
            room_temperature=self.HOLD_UNTIL - 0.1,
        )
        self._make_compliant(mock_hass, cooler_state)

        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF

        # The device reports COOL again: either a state update lagging the
        # command, or a mode set from outside Better Thermostat.
        cooler_state.state = HVACMode.COOL
        mock_self.room_temperature = self.HOLD_UNTIL + 0.1
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF
        assert [
            call.args[2]["hvac_mode"]
            for call in _service_calls(mock_hass, "set_hvac_mode")
        ] == [HVACMode.OFF, HVACMode.OFF]

    @pytest.mark.parametrize(
        "interrupt",
        [
            pytest.param({"room_temperature": None}, id="missing_room_temperature"),
            pytest.param({"contact_open": True}, id="open_contact"),
            pytest.param({"bt_hvac_mode": HVACMode.OFF}, id="bt_off"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_cycle_that_decided_nothing_forfeits_the_band(self, interrupt):
        """A suspended cycle ends the run; the way back in is the switch-on edge.

        A missing room temperature, a contact the window or door region reports
        open, and a BT mode of OFF each stop the cooler outright, and each
        leaves the latch on that stop. The room then has to climb back to the
        switch-on edge, which is how the heating hysteresis in
        ``compute_hvac_action`` treats the same three guards: it returns the
        band to IDLE and heating restarts only below ``target - tolerance``.
        """
        mock_self, mock_hass, cooler_state = _make_cooler_setup(
            cooler_state=HVACMode.OFF,
            cooler_temperature_attr=24.0,
            cool_target_temperature=24.0,
        )
        self._make_compliant(mock_hass, cooler_state)

        mock_self.room_temperature = self.SWITCH_ON_AT
        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL

        mock_self.room_temperature = self.HOLD_UNTIL + 0.3
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL

        for attribute, value in interrupt.items():
            setattr(mock_self, attribute, value)
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF
        mock_self.contact_open = False
        mock_self.bt_hvac_mode = HVACMode.COOL

        # Inside the band the room used to be held in, but no longer latched.
        mock_self.room_temperature = self.HOLD_UNTIL + 0.2
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF

        mock_self.room_temperature = self.SWITCH_ON_AT
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL

        assert [
            call.args[2]["hvac_mode"]
            for call in _service_calls(mock_hass, "set_hvac_mode")
        ] == [HVACMode.COOL, HVACMode.OFF, HVACMode.COOL]


class TestControlCoolerLatchOfAFreshThermostat:
    """The first cooling decision a newly constructed BetterThermostat makes.

    The tests above hand the latch to control_cooler; these take it from a
    real BetterThermostat instead, so the state its constructor leaves behind
    is the one under test. That state decides what happens on the first cycle
    after a restart or a config-entry reload, when BT has made no decision yet
    and the only evidence about the cooler is what the cooler itself reports.
    """

    @staticmethod
    def _make_thermostat(hass, *, tolerance=0.3):
        """Build a real BetterThermostat and wire it for a cooling cycle.

        Everything control_cooler reads is set except the cooling decision,
        which stays whatever a fresh instance carries.
        """
        thermostat = BetterThermostat(
            config=BtConfig(
                sensor_entity_id="sensor.room_temperature",
                device_name="cooler band",
                model="generic",
                cooler_entity_id="climate.cooler",
                tolerance=tolerance,
            ),
            trv_configs=[],
            min_target_temperature=None,
            max_target_temperature=None,
            target_temperature_step=None,
            enabled_presets=None,
            unit=UnitOfTemperature.CELSIUS,
            unique_id="cooler_band",
            state_mgr=StateManager(MagicMock(), "cooler_band"),
            device_class=None,
            state_class=None,
        )
        thermostat.hass = hass
        thermostat.bt_hvac_mode = HVACMode.COOL
        thermostat.cool_target_temperature = 24.0
        thermostat.heat_target_temperature = 20.0
        return thermostat

    @staticmethod
    def _make_hass(reported_mode):
        """Build a hass whose cooler reports a mode and BT's own setpoint."""
        mock_hass = Mock()
        mock_hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_hass.services = Mock()
        mock_hass.services.async_call = AsyncMock()
        mock_cooler_state = Mock()
        mock_cooler_state.state = reported_mode
        mock_cooler_state.attributes = {"temperature": 24.0}
        mock_hass.states.get.return_value = mock_cooler_state
        return mock_hass

    @pytest.mark.asyncio
    async def test_a_running_cooler_keeps_running_through_the_first_cycle(self):
        """A reload mid-band leaves a cooling unit cooling.

        At 24.1 the room is inside the band but below the switch-on edge at
        24.3, so the run only survives because the hold edge is seeded from
        the reported cool. An instance carrying a decision from the start
        would make that first cycle read as a decision of BT's own, stop the
        unit and let the room warm back up to the switch-on edge.
        """
        mock_hass = self._make_hass(HVACMode.COOL)
        thermostat = self._make_thermostat(mock_hass)
        thermostat.room_temperature = 24.1

        await control_cooler(thermostat)

        assert cooler_send_cache(thermostat)["hvac_mode_decided"] == HVACMode.COOL
        assert _service_calls(mock_hass, "set_hvac_mode") == []

    @pytest.mark.asyncio
    async def test_a_stopped_cooler_stays_stopped_through_the_first_cycle(self):
        """The same first cycle starts nothing while the cooler reports off.

        Seeding follows the cooler, so at the same 24.1 — short of the
        switch-on edge — a unit that is not running is left alone until the
        room reaches it.
        """
        mock_hass = self._make_hass(HVACMode.OFF)
        thermostat = self._make_thermostat(mock_hass)
        thermostat.room_temperature = 24.1

        await control_cooler(thermostat)

        assert cooler_send_cache(thermostat)["hvac_mode_decided"] == HVACMode.OFF
        assert _service_calls(mock_hass, "set_hvac_mode") == []


class TestControlCoolerTargetRange:
    """Payload selection for coolers that only accept a target range."""

    @staticmethod
    def _set_temperature_payload(mock_hass):
        calls = _service_calls(mock_hass, "set_temperature")
        return calls[0].args[2] if calls else None

    @pytest.mark.asyncio
    async def test_range_only_cooler_receives_both_bounds(self):
        """A range-only cooler is written via target_temp_high/low.

        Home Assistant rejects a "temperature" payload for such an entity, so
        it would never receive a setpoint at all.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=28.0, target_temp_low=19.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 20.0,
        }

    @pytest.mark.asyncio
    async def test_low_bound_never_exceeds_the_high_bound(self):
        """A heating target above the cooling target is capped at it."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=28.0, target_temp_low=19.0
            ),
            room_temperature=27.0,
            cool_target_temperature=24.0,
            heat_target_temperature=26.0,
        )

        await control_cooler(mock_self)

        payload = self._set_temperature_payload(mock_hass)
        assert payload is not None
        assert payload["target_temp_low"] == payload["target_temp_high"] == 24.0

    @pytest.mark.asyncio
    async def test_cooler_supporting_both_features_keeps_single_setpoint(self):
        """A dual-feature cooler driving "temperature" gets the single payload.

        The reading comes from the single-setpoint channel, so a present
        upper bound alone must not divert the write onto the range channel.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                temperature=28.0,
                target_temp_high=28.0,
                target_temp_low=19.0,
                supported_features=ClimateEntityFeature.TARGET_TEMPERATURE
                | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
            ),
            cool_target_temperature=24.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) == {
            "entity_id": "climate.cooler",
            "temperature": 24.0,
        }

    @pytest.mark.asyncio
    async def test_cooler_supporting_both_features_follows_the_range_channel(self):
        """A dual-feature cooler with an empty "temperature" gets both bounds.

        Such a cooler is driving its range, and the reading was taken from the
        upper bound; a single-setpoint payload would write a channel the
        device does not drive, so the two would never converge.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                temperature=None,
                target_temp_high=28.0,
                target_temp_low=19.0,
                supported_features=ClimateEntityFeature.TARGET_TEMPERATURE
                | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 20.0,
        }

    @pytest.mark.asyncio
    async def test_cooler_without_feature_flags_keeps_single_setpoint(self):
        """Without advertised features the single-setpoint payload is used."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_temperature_attr=28.0, cool_target_temperature=24.0
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) == {
            "entity_id": "climate.cooler",
            "temperature": 24.0,
        }

    @pytest.mark.asyncio
    async def test_range_payload_is_converted_to_fahrenheit(self):
        """Both bounds are converted on a °F system."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=82.4, target_temp_low=66.2
            ),
            system_unit=UnitOfTemperature.FAHRENHEIT,
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        # Without a published step the cooler holds whole degrees Fahrenheit.
        payload = self._set_temperature_payload(mock_hass)
        assert payload is not None
        assert payload["target_temp_high"] == 75.0  # 24.0 °C is 75.2 °F
        assert payload["target_temp_low"] == 68.0  # 20.0 °C

    @pytest.mark.asyncio
    async def test_matching_bounds_are_not_resent(self):
        """Both bounds in sync means nothing is written.

        The dedup resolves the reported setpoint from the range key, so an
        applied upper bound is recognised as such.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=24.0, target_temp_low=20.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) is None

    @pytest.mark.asyncio
    async def test_changed_lower_bound_alone_triggers_a_send(self):
        """A heating target that moved is written even when cooling is unchanged.

        Both bounds travel in one call, so a lower bound left behind on the
        device would persist until the cooling target happens to change.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=24.0, target_temp_low=19.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=21.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 21.0,
        }

    @pytest.mark.asyncio
    async def test_lower_bound_within_the_base_tolerance_is_not_resent(self):
        """A cooler reporting no step still gets the base reconcile tolerance.

        Without a reported step there is no grid to derive a tolerance from,
        so the bound is accepted within RECONCILE_TOLERANCE_K; a stricter
        comparison would rewrite the bound on every cycle forever.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=24.0, target_temp_low=20.04
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) is None

    @pytest.mark.asyncio
    async def test_lower_bound_within_half_a_device_step_is_not_resent(self):
        """A bound the device snapped onto its own grid is left alone.

        The device answers a written bound at most half its step away, so the
        comparison carries that step; a tighter one could never be satisfied
        and would rewrite the bound on every cycle forever.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=24.0, target_temp_low=20.4, target_temp_step=1.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) is None

    @pytest.mark.asyncio
    async def test_quantized_upper_bound_does_not_mask_a_drifted_lower_bound(self):
        """A device grid on the upper bound leaves the lower one correctable.

        The device answers the upper bound on its own grid, so the temperature
        channel stays unconverged while the lower bound is still behind. The
        settled reading covers the upper bound alone and must not null the
        write the lower bound needs.
        """
        mock_self, mock_hass, mock_cooler_state = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=28.0, target_temp_low=19.0
            ),
            cool_target_temperature=22.4,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        # The device snapped the upper bound onto its own grid and left the
        # lower one behind.
        mock_cooler_state.attributes = _range_attributes(
            target_temp_high=22.0, target_temp_low=19.0
        )
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": pytest.approx(22.5),
            "target_temp_low": pytest.approx(20.0),
        }

    @pytest.mark.asyncio
    async def test_lower_bound_is_ignored_for_single_setpoint_coolers(self):
        """A single-setpoint cooler has no lower bound to keep in sync."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes={"temperature": 24.0, "target_temp_low": 15.0},
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        assert self._set_temperature_payload(mock_hass) is None

    @pytest.mark.asyncio
    async def test_quantizing_range_cooler_is_written_as_rarely_as_a_single_one(self):
        """The lower bound carries the same quantization latch as the setpoint.

        A cooler that snaps what it receives onto its own grid reports no
        step to derive a tolerance from, so its bound never matches the
        written one exactly. Without a latch on the bound the whole payload
        goes out on every resend interval for as long as the cooler is
        configured, while a single-setpoint cooler quantizing by the same
        amount is written once.
        """
        quantization = 0.3
        resend_intervals = 20

        async def _writes(cooler_attributes):
            mock_self, mock_hass, _ = _make_cooler_setup(
                cooler_attributes=cooler_attributes,
                cool_target_temperature=24.0,
                heat_target_temperature=20.0,
            )
            for _ in range(resend_intervals):
                await control_cooler(mock_self)
                mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
            return len(_service_calls(mock_hass, "set_temperature"))

        single_setpoint = await _writes({"temperature": 24.0 - quantization})
        target_range = await _writes(
            _range_attributes(
                target_temp_high=24.0 - quantization,
                target_temp_low=20.0 - quantization,
            )
        )

        assert single_setpoint == 1
        assert target_range == single_setpoint

    @pytest.mark.asyncio
    async def test_settled_lower_bound_does_not_swallow_a_moved_heating_target(self):
        """The latch answers for the bound BT wrote, not for a new one.

        A heating target the user moved makes the bound a new command, so it
        reaches the cooler on the next cycle regardless of what the device
        settled at.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=23.7, target_temp_low=19.7
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        mock_self.heat_target_temperature = 21.0
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 21.0,
        }

    @pytest.mark.asyncio
    async def test_a_settled_lower_bound_that_moves_is_written_again(self):
        """The latch answers for the reading it was taken at, not forever.

        A bound that leaves the reading the device settled on was moved by
        something other than Better Thermostat, so it is a divergence the
        latch has no answer for.
        """
        mock_self, mock_hass, mock_cooler_state = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=23.7, target_temp_low=19.7
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)
        # The device answered both bounds on its own grid; the latch takes.
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        # The lower bound leaves the reading it settled on.
        mock_cooler_state.attributes = _range_attributes(
            target_temp_high=23.7, target_temp_low=18.0
        )
        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 20.0,
        }

    @pytest.mark.asyncio
    async def test_drifted_lower_bound_outlives_quantization_acceptance(self):
        """A settled upper bound does not vouch for the lower one.

        The settled reading tracks the temperature channel alone, so a lower
        bound the device never applied stays correctable. The resend throttle
        still paces the retry.
        """
        mock_self, mock_hass, mock_cooler_state = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=28.0, target_temp_low=19.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        # The device applied the upper bound and left the lower one behind.
        mock_cooler_state.attributes = _range_attributes(
            target_temp_high=24.0, target_temp_low=19.0
        )
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        mock_self.clock.monotonic_value += COOLER_RESEND_INTERVAL_S
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 20.0,
        }

    @pytest.mark.asyncio
    async def test_lower_bound_drift_is_not_throttled_as_a_resend(self):
        """A lower bound outside the send cache is a new payload.

        The cache holds the temperature channel only, so the bound this
        payload carries was never written. Pacing it as a resend would hold
        the user's heating-target change back for a whole resend interval.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=24.0, target_temp_low=19.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=21.0,
        )
        mock_self._cooler_last_sent = {"temperature": SentCommand(24.0, 0.0)}
        mock_self.clock.monotonic_value = 1.0

        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 1
        assert temperature_calls[0].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 21.0,
        }

    @pytest.mark.asyncio
    async def test_heating_target_change_is_written_inside_the_resend_window(self):
        """A moved heating target reaches the cooler on the next cycle.

        The cooling target is unchanged and the device answered both bounds,
        so only the lower bound differs from what the cache holds. That makes
        the payload new rather than a retry, and the throttle lets it through.
        """
        mock_self, mock_hass, mock_cooler_state = _make_cooler_setup(
            cooler_attributes=_range_attributes(
                target_temp_high=28.0, target_temp_low=19.0
            ),
            cool_target_temperature=24.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)
        assert len(_service_calls(mock_hass, "set_temperature")) == 1

        # The device applied both bounds; the user then raises the heating
        # target well inside the resend window.
        mock_cooler_state.attributes = _range_attributes(
            target_temp_high=24.0, target_temp_low=20.0
        )
        mock_self.heat_target_temperature = 21.0
        mock_self.clock.monotonic_value += 1.0
        await control_cooler(mock_self)

        temperature_calls = _service_calls(mock_hass, "set_temperature")
        assert len(temperature_calls) == 2
        assert temperature_calls[1].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": 24.0,
            "target_temp_low": 21.0,
        }


class TestControlCoolerDeviceRange:
    """The cooler is written only setpoints its own range contains.

    Home Assistant refuses a setpoint outside a device's range, and the cooling
    target can leave the cooler's range where a configured bound widens the
    cooling range past it.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("cool_target_temperature", "written"),
        [
            pytest.param(38.0, 35.0, id="above_the_maximum"),
            pytest.param(12.0, 16.0, id="below_the_minimum"),
            pytest.param(26.0, 26.0, id="inside_the_range"),
        ],
    )
    async def test_the_setpoint_is_held_to_the_cooler_range(
        self, cool_target_temperature, written
    ):
        """A cooling target outside the cooler's range is written at its edge."""
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes={"temperature": 24.0, "min_temp": 16.0, "max_temp": 35.0},
            # Warm enough to cool, so the cycle switches the unit on and
            # writes its setpoint.
            room_temperature=max(cool_target_temperature, 25.0) + 1.0,
            cool_target_temperature=cool_target_temperature,
            heat_target_temperature=10.0,
        )

        await control_cooler(mock_self)

        calls = _service_calls(mock_hass, "set_temperature")
        assert calls[0].args[2] == {
            "entity_id": "climate.cooler",
            "temperature": written,
        }

    @pytest.mark.asyncio
    async def test_a_fahrenheit_range_is_held_in_the_system_unit(self):
        """The edge is read inward of the published °F bound and written in °F.

        Home Assistant publishes a device's bound rounded to whole degrees, so
        95 °F stands for anything from 94.5 °F up; the edge is taken half a
        degree inward, where the device's own bound cannot be exceeded.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes={"temperature": 75.2, "min_temp": 61.0, "max_temp": 95.0},
            system_unit=UnitOfTemperature.FAHRENHEIT,
            room_temperature=37.0,
            cool_target_temperature=36.0,
            heat_target_temperature=20.0,
        )

        await control_cooler(mock_self)

        calls = _service_calls(mock_hass, "set_temperature")
        assert calls[0].args[2] == {"entity_id": "climate.cooler", "temperature": 94.5}

    @pytest.mark.asyncio
    async def test_the_lower_bound_of_a_band_is_raised_onto_the_cooler_minimum(self):
        """A heating target below the cooler's minimum travels as that minimum."""
        attributes = _range_attributes(target_temp_high=28.0, target_temp_low=19.0)
        attributes |= {"min_temp": 16.0, "max_temp": 35.0}
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_attributes=attributes,
            room_temperature=27.0,
            cool_target_temperature=26.0,
            heat_target_temperature=10.0,
        )

        await control_cooler(mock_self)

        calls = _service_calls(mock_hass, "set_temperature")
        assert calls[0].args[2] == {
            "entity_id": "climate.cooler",
            "target_temp_high": 26.0,
            "target_temp_low": 16.0,
        }


class TestControlCoolerUnknownTarget:
    """A cool target that is not known holds the cooler off."""

    @pytest.mark.asyncio
    async def test_unknown_cool_target_commands_off_and_writes_no_setpoint(self):
        """The cycle has nothing to compare the room against.

        Without a cooling target the hysteresis has no switch-on point, so the
        cooler is commanded off even in a room well above its heating target,
        and no setpoint is written because there is none to write. A running
        air conditioner is switched off for as long as the target stays unknown.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.COOL, cool_target_temperature=None
        )
        snapshot = make_snapshot(
            hvac_mode=CoreHvacMode.HEAT_COOL,
            cool_target_temperature=None,
            room_temperature=26.0,
            heat_target_temperature=20.0,
            tolerance=0.5,
        )

        await control_cooler(mock_self, snapshot)

        assert _service_calls(mock_hass, "set_temperature") == []
        modes = _service_calls(mock_hass, "set_hvac_mode")
        assert [call.args[2]["hvac_mode"] for call in modes] == [HVACMode.OFF]


class TestControlCoolerOnADualRoleEntity:
    """A cooler that is also one of the controlled thermostats.

    A reversible air conditioner named as both holds one HVAC mode and one
    setpoint for both channels, so a cycle that drives it from both leaves the
    last write standing. The cooling channel writes only while it wants to
    cool, and every other cycle belongs to the heating channel.
    """

    SHARED_ID = "climate.reversible_ac"

    @classmethod
    def _make_shared_setup(cls, **kwargs):
        """Build a setup whose cooler is also a controlled thermostat."""
        mock_self, mock_hass, cooler_state = _make_cooler_setup(**kwargs)
        mock_self.cooler_entity_id = cls.SHARED_ID
        mock_self.real_trvs = {
            cls.SHARED_ID: trv_record(
                entity_id=cls.SHARED_ID,
                hvac_modes=[
                    HVACMode.OFF,
                    HVACMode.HEAT,
                    HVACMode.COOL,
                    HVACMode.HEAT_COOL,
                ],
                min_temp=16.0,
                max_temp=30.0,
                target_temperature_received=True,
                system_mode_received=True,
            )
        }
        return mock_self, mock_hass, cooler_state

    @staticmethod
    def _heating_snapshot():
        """A cold room: the cooling decision is OFF and heating owns the device."""
        return make_snapshot(
            hvac_mode=CoreHvacMode.HEAT_COOL,
            cool_target_temperature=24.0,
            room_temperature=18.0,
            heat_target_temperature=30.0,
            tolerance=0.5,
        )

    @staticmethod
    def _cooling_snapshot():
        """A warm room above both targets: the cooling channel takes the device."""
        return make_snapshot(
            hvac_mode=CoreHvacMode.HEAT_COOL,
            cool_target_temperature=24.0,
            room_temperature=26.0,
            heat_target_temperature=20.0,
            tolerance=0.5,
        )

    @pytest.mark.asyncio
    async def test_shared_entity_writes_nothing_while_the_heating_channel_owns(self):
        """A heating cycle on a shared device produces no cooling write.

        The room is cold, so the cooling decision is OFF and the heating
        channel drives the device through control_trv(). A cooling write here
        would set the device to the cooling target and switch it off, which
        the heating channel then overwrites — the mode and setpoint
        oscillation a shared device shows on every cycle.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.HEAT, cooler_temperature_attr=30.0
        )

        await control_cooler(mock_self, self._heating_snapshot())

        assert mock_hass.services.async_call.call_args_list == []

    @pytest.mark.asyncio
    async def test_shared_entity_still_records_the_decision_when_it_stands_down(self):
        """Standing down still latches the decision that made it stand down.

        The latch carries the cooling hysteresis band, so a cycle the cooling
        channel sits out must leave the band where the decision put it.
        """
        mock_self, _, _ = self._make_shared_setup(
            cooler_state=HVACMode.HEAT, cooler_temperature_attr=30.0
        )
        mock_self._cooler_last_sent = {"hvac_mode_decided": HVACMode.COOL}

        await control_cooler(mock_self, self._heating_snapshot())

        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_shared_entity_drops_the_resend_timestamps_when_it_stands_down(self):
        """The send cache stops describing a device the heating channel took.

        Keeping the timestamps would let the resend throttle suppress the first
        write of the next cooling period as a repeat of one the heating channel
        has since replaced.
        """
        mock_self, _, _ = self._make_shared_setup(
            cooler_state=HVACMode.HEAT, cooler_temperature_attr=30.0
        )
        mock_self._cooler_last_sent = {
            "temperature": SentCommand(24.0, mock_self.clock.monotonic()),
            "hvac_mode": SentCommand(HVACMode.COOL, mock_self.clock.monotonic()),
        }

        await control_cooler(mock_self, self._heating_snapshot())

        assert mock_self._cooler_last_sent["temperature"] == SentCommand(24.0, None)
        assert mock_self._cooler_last_sent["hvac_mode"] == SentCommand(
            HVACMode.COOL, None
        )

    @pytest.mark.asyncio
    async def test_shared_entity_writes_as_a_cooler_when_the_cooling_channel_owns(self):
        """A cooling cycle on a shared device writes the cooling channel."""
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.HEAT, cooler_temperature_attr=30.0
        )

        await control_cooler(mock_self, self._cooling_snapshot())

        calls = mock_hass.services.async_call.call_args_list
        assert [call.args[1] for call in calls] == ["set_temperature", "set_hvac_mode"]
        assert calls[0].args[2]["temperature"] == 24.0
        assert calls[1].args[2]["hvac_mode"] == HVACMode.COOL
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.COOL

    @pytest.mark.asyncio
    async def test_shared_entity_releases_the_heating_watchdogs_when_cooling_takes_over(
        self,
    ):
        """Taking the device over releases the heating channel's confirmations.

        Those watchdogs wait on a setpoint and a mode this write supersedes,
        and while they are outstanding the inbound handler declines every
        reported setpoint as unconfirmed.
        """
        mock_self, _, _ = self._make_shared_setup(
            cooler_state=HVACMode.HEAT, cooler_temperature_attr=30.0
        )
        mock_self.real_trvs[self.SHARED_ID].target_temperature_received = False
        mock_self.real_trvs[self.SHARED_ID].system_mode_received = False

        await control_cooler(mock_self, self._cooling_snapshot())

        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        assert shared_trv.target_temperature_received is True
        assert shared_trv.system_mode_received is True

    @pytest.mark.asyncio
    async def test_an_accepted_cool_command_withdraws_the_mode_it_leaves(self):
        """The mode cache follows the cooling channel once COOL is accepted.

        The device has not reported COOL yet, so the OFF the heating channel
        left it in is remembered as withdrawn: a report still carrying it is
        that command, not a press that switched the room off.
        """
        mock_self, _, _ = self._make_shared_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=30.0
        )
        mock_self.real_trvs[self.SHARED_ID].last_hvac_mode = HVACMode.OFF

        await control_cooler(mock_self, self._cooling_snapshot())

        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        assert shared_trv.last_hvac_mode == HVACMode.COOL
        assert shared_trv.system_mode_received is True
        assert shared_trv.withdrawn_hvac_mode is not None
        assert shared_trv.withdrawn_hvac_mode.mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_the_mode_left_is_withdrawn_before_the_command_goes_out(self):
        """Every report that arrives while the COOL call is open reads the record.

        The device can report COOL, the mode it left, or a press of that mode
        before the call returns; the inbound handler tells them apart only
        against a record that is already in place.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=30.0
        )
        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        shared_trv.last_hvac_mode = HVACMode.OFF
        seen_while_writing = []

        async def read_the_record(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                seen_while_writing.append(
                    (shared_trv.last_hvac_mode, shared_trv.withdrawn_hvac_mode)
                )

        mock_hass.services.async_call.side_effect = read_the_record

        await control_cooler(mock_self, self._cooling_snapshot())

        assert len(seen_while_writing) == 1
        cached_mode, withdrawn = seen_while_writing[0]
        assert cached_mode == HVACMode.COOL
        assert withdrawn is not None
        assert withdrawn.mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_a_cool_report_during_the_write_is_not_overwritten(self):
        """A record a COOL report ended while the call was open stays ended.

        A record written again from the mode read before the call would
        have a later press of OFF read as the command landing late.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=30.0
        )
        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        shared_trv.last_hvac_mode = HVACMode.OFF

        async def report_cool_while_writing(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                shared_trv.withdrawn_hvac_mode = None

        mock_hass.services.async_call.side_effect = report_cool_while_writing

        await control_cooler(mock_self, self._cooling_snapshot())

        assert _service_calls(mock_hass, "set_hvac_mode") != []
        assert shared_trv.last_hvac_mode == HVACMode.COOL
        assert shared_trv.withdrawn_hvac_mode is None

    @pytest.mark.asyncio
    async def test_a_failed_call_after_a_cool_report_keeps_the_device_cooling(self):
        """A call that fails after the device reported COOL is not undone.

        The device has said it holds COOL, so the cache and the record are
        not put back to the mode it was read in before the call.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=30.0
        )
        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        shared_trv.last_hvac_mode = HVACMode.OFF

        async def report_cool_then_fail(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                shared_trv.withdrawn_hvac_mode = None
                raise HomeAssistantError("no answer")

        mock_hass.services.async_call.side_effect = report_cool_then_fail

        await control_cooler(mock_self, self._cooling_snapshot())

        assert shared_trv.last_hvac_mode == HVACMode.COOL
        assert shared_trv.withdrawn_hvac_mode is None

    @pytest.mark.asyncio
    async def test_a_cool_report_during_the_setpoint_write_needs_no_command(self):
        """A device that reports COOL before the mode is decided gets no COOL.

        It is cached as cooling and nothing is withdrawn, so a failed
        redundant command cannot put the cache back on the mode it left.
        """
        mock_self, mock_hass, cooler_state = self._make_shared_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=30.0
        )
        mock_self.real_trvs[self.SHARED_ID].last_hvac_mode = HVACMode.OFF

        async def report_cool_on_the_setpoint(domain, service, data, **kwargs):
            if service == "set_temperature":
                cooler_state.state = HVACMode.COOL

        mock_hass.services.async_call.side_effect = report_cool_on_the_setpoint

        await control_cooler(mock_self, self._cooling_snapshot())

        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        assert _service_calls(mock_hass, "set_temperature") != []
        assert _service_calls(mock_hass, "set_hvac_mode") == []
        assert shared_trv.last_hvac_mode == HVACMode.COOL
        assert shared_trv.withdrawn_hvac_mode is None

    @pytest.mark.asyncio
    async def test_a_refused_cool_command_keeps_the_mode_the_device_holds(self):
        """A device that refused COOL stays in its mode, and so does its cache.

        Cached as COOL, the device's next plain report of OFF would read as a
        press that switched the room off.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.OFF, cooler_temperature_attr=30.0
        )
        mock_self.real_trvs[self.SHARED_ID].last_hvac_mode = HVACMode.OFF

        async def refuse_the_mode(domain, service, data, **kwargs):
            if service == "set_hvac_mode":
                raise HomeAssistantError("refused")

        mock_hass.services.async_call.side_effect = refuse_the_mode

        await control_cooler(mock_self, self._cooling_snapshot())

        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        assert shared_trv.last_hvac_mode == HVACMode.OFF
        assert shared_trv.withdrawn_hvac_mode is None

    @pytest.mark.asyncio
    async def test_a_device_already_cooling_is_cached_as_cooling(self):
        """A device that reports COOL needs no command to be cached as cooling.

        The mode it left can no longer land late, so a press of it is a press.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.COOL, cooler_temperature_attr=24.0
        )
        mock_self.real_trvs[self.SHARED_ID].last_hvac_mode = HVACMode.OFF
        mock_self.real_trvs[self.SHARED_ID].withdrawn_hvac_mode = WithdrawnHvacMode(
            mode=HVACMode.OFF, until=mock_self.clock.monotonic() + 360.0
        )

        await control_cooler(mock_self, self._cooling_snapshot())

        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        assert _service_calls(mock_hass, "set_hvac_mode") == []
        assert shared_trv.last_hvac_mode == HVACMode.COOL
        assert shared_trv.withdrawn_hvac_mode is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "device_mode", [HVACMode.COOL, HVACMode.OFF], ids=["cooling", "off"]
    )
    async def test_taking_the_mode_over_wakes_a_waiting_mode_watchdog(
        self, device_mode
    ):
        """A watchdog waiting on the heating channel's mode reads the new one.

        A device already cooling sends no state change, so without the
        notice the watchdog would sleep to its deadline and warn about a
        mode the device holds.
        """
        mock_self, _, _ = self._make_shared_setup(
            cooler_state=device_mode, cooler_temperature_attr=24.0
        )
        shared_trv = mock_self.real_trvs[self.SHARED_ID]
        shared_trv.last_hvac_mode = HVACMode.HEAT
        seen: list[HVACMode | None] = []
        shared_trv.subscribe_command_moved(
            lambda: seen.append(shared_trv.last_hvac_mode)
        )

        await control_cooler(mock_self, self._cooling_snapshot())

        assert HVACMode.COOL in seen

    @pytest.mark.asyncio
    async def test_a_shared_entity_held_by_an_open_contact_writes_nothing_either(self):
        """An airing decides OFF, so the heating channel keeps the device.

        The heating channel is the only one that reads the contact, so a
        cooling channel that kept the device would cool into an open window
        for as long as the room stayed warm.
        """
        mock_self, mock_hass, _ = self._make_shared_setup(
            cooler_state=HVACMode.COOL, cooler_temperature_attr=24.0
        )
        mock_self.contact_open = True

        await control_cooler(mock_self, self._cooling_snapshot())

        assert mock_hass.services.async_call.call_args_list == []
        assert mock_self._cooler_last_sent["hvac_mode_decided"] == HVACMode.OFF
        assert cooling_owns_dual_role_device(mock_self, self.SHARED_ID) is False

    @pytest.mark.asyncio
    async def test_a_distinct_cooler_is_switched_off(self):
        """A cooler of its own is untouched by the dual-role handling.

        It is switched off rather than left to the heating channel, and as a
        cooler held off it receives no setpoint.
        """
        mock_self, mock_hass, _ = _make_cooler_setup(
            cooler_state=HVACMode.COOL, cooler_temperature_attr=30.0
        )
        mock_self.real_trvs = {"climate.radiator": Mock()}

        await control_cooler(mock_self, self._heating_snapshot())

        calls = mock_hass.services.async_call.call_args_list
        assert [call.args[1] for call in calls] == ["set_hvac_mode"]
        assert calls[0].args[2]["hvac_mode"] == HVACMode.OFF
