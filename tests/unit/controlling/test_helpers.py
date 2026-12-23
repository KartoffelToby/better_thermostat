"""Tests for helper functions in utils/controlling.py.

Tests for:
- check_system_mode()
- check_target_temperature()
- _get_valve_control()
- advance_hvac_action()
- check_calibration()

The window suppression that used to live in handle_window_open() is now
decided by the core kernel (see tests/unit/test_core_decide.py) and
applied in control_trv (see test_control_trv.py).
"""

import asyncio
import contextlib
from dataclasses import replace
import logging
import traceback
from unittest.mock import MagicMock, Mock, patch

from homeassistant.components.climate.const import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.core.snapshot import HvacMode, Preset
from custom_components.better_thermostat.model_fixes import ZWA021
from custom_components.better_thermostat.trv import PendingSetpoint
from custom_components.better_thermostat.utils import controlling as controlling_module
from custom_components.better_thermostat.utils.clock import HaDeadline
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    RECONCILE_TOLERANCE_K,
    WRITE_CONFIRM_TIMEOUT_S,
    _get_valve_control,
    _reconcile_tolerance,
    advance_hvac_action,
    check_calibration,
    check_system_mode,
    check_target_temperature,
)
from custom_components.better_thermostat.utils.held_offset import (
    OFFSET_MATCH_TOLERANCE_K,
    offset_match_tolerance,
)
from custom_components.better_thermostat.utils.telemetry import HeatingPowerBalance
from tests.factories import ThermostatStandIn, make_snapshot, trv_record

_CTRL = "custom_components.better_thermostat.utils.controlling"


def _boost_snapshot():
    """Create a snapshot for an active boost scenario.

    Returns
    -------
    WorldSnapshot
        Snapshot with boost preset enabled and room temperature below target.
    """
    return make_snapshot(
        preset_mode=Preset.BOOST, room_temperature=19.0, heat_target_temperature=22.0
    )


# ---------------------------------------------------------------------------
# check_system_mode
# ---------------------------------------------------------------------------


class TestCheckSystemMode:
    """Test check_system_mode function."""

    def _mock_self(self, live_state, last_hvac_mode, cached_hvac_mode=None):
        """Build a mock BetterThermostat with a live TRV state and one Trv."""
        mock_state = Mock()
        mock_state.state = live_state

        mock_hass = Mock()
        mock_hass.states.get.return_value = (
            mock_state if live_state is not None else None
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                hvac_mode=cached_hvac_mode,
                last_hvac_mode=last_hvac_mode,
                system_mode_received=False,
            )
        }
        return mock_self, mock_state

    @pytest.mark.asyncio
    async def test_mode_matches_immediately(self):
        """Test when the live state matches immediately."""
        mock_self, _ = self._mock_self(
            live_state=HVACMode.HEAT,
            last_hvac_mode=HVACMode.HEAT,
            cached_hvac_mode=HVACMode.HEAT,
        )

        result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("live_state", "still_sent"),
        [
            pytest.param(HVACMode.HEAT, None, id="device_holds_the_mode_sent"),
            pytest.param(STATE_UNAVAILABLE, HVACMode.HEAT, id="device_is_gone"),
        ],
    )
    async def test_a_confirmed_mode_is_no_longer_on_record_as_sent(
        self, live_state, still_sent
    ):
        """A device the watchdog sees holding the mode sent has taken that write."""
        mock_self, _ = self._mock_self(
            live_state=live_state, last_hvac_mode=HVACMode.HEAT
        )
        mock_self.hass.states.get.return_value = State("climate.trv1", live_state)
        mock_self.real_trvs["climate.trv1"].last_hvac_mode_sent = HVACMode.HEAT

        await check_system_mode(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].last_hvac_mode_sent == still_sent

    @pytest.mark.asyncio
    async def test_confirms_via_live_state_with_stale_cache(self):
        """The live state confirms the write even when the internal cache is stale.

        With child lock configured or state events suppressed, the internal
        hvac_mode cache is never refreshed; confirmation must not depend on it.
        """
        mock_self, _ = self._mock_self(
            live_state=HVACMode.HEAT,
            last_hvac_mode=HVACMode.HEAT,
            cached_hvac_mode=HVACMode.OFF,
        )

        result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True
        # The stale cache stays untouched; only the live state was consulted.
        assert mock_self.real_trvs["climate.trv1"].hvac_mode == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_mode_matches_after_delay(self):
        """Test when the live state matches after a short delay."""
        mock_self, mock_state = self._mock_self(
            live_state=HVACMode.OFF, last_hvac_mode=HVACMode.HEAT
        )

        # Simulate the device reporting the new mode after a short delay
        async def update_mode():
            await asyncio.sleep(0.1)
            mock_state.state = HVACMode.HEAT

        update_task = asyncio.create_task(update_mode())

        result = await check_system_mode(mock_self, "climate.trv1")

        await update_task
        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_timeout_after_360_seconds(self):
        """Test timeout after 360 seconds.

        Note: We use a shorter timeout for testing by mocking sleep.
        """
        mock_self, _ = self._mock_self(
            live_state=HVACMode.OFF, last_hvac_mode=HVACMode.HEAT
        )

        # Track sleep calls
        sleep_count = 0
        original_sleep = asyncio.sleep

        async def mock_sleep(duration):
            nonlocal sleep_count
            if duration == 1:
                sleep_count += 1
                # Simulate 361 sleep calls quickly
                if sleep_count > 360:
                    return
            await original_sleep(0.001)  # Actually sleep very briefly

        # Patch asyncio.sleep

        with _waits_as_sleeps(mock_sleep):
            result = await check_system_mode(mock_self, "climate.trv1")

            assert result is True
            # Flag should still be set to True after timeout
            assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_unavailable_state_treated_as_done(self):
        """An unavailable TRV ends the wait and still sets the flag."""
        mock_self, _ = self._mock_self(
            live_state="unavailable", last_hvac_mode=HVACMode.HEAT
        )

        result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_unknown_state_treated_as_done(self):
        """An entity saying nothing leaves its device unaccounted for."""
        mock_self, _ = self._mock_self(
            live_state=STATE_UNKNOWN, last_hvac_mode=HVACMode.HEAT
        )

        result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_a_model_that_cannot_report_its_mode_confirms_at_once(self, caplog):
        """A mode the entity does not describe is confirmed, not waited out.

        The device reports ``unknown`` for as long as it holds the
        manufacturer mode, so its state can never equal the mode that was
        written. Polling for a match it will never make would hold the
        write open for the whole confirmation budget and then warn about a
        device doing exactly what it was told.
        """
        mock_self, _ = self._mock_self(
            live_state=STATE_UNKNOWN, last_hvac_mode=HVACMode.HEAT
        )
        trv = mock_self.real_trvs["climate.trv1"]
        trv.model_quirks = ZWA021
        trv.advanced = {"calibration": CalibrationOutput.DIRECT_VALVE_BASED}

        slept: list[float] = []
        original_sleep = asyncio.sleep

        async def mock_sleep(duration):
            slept.append(duration)
            await original_sleep(0)

        with _waits_as_sleeps(mock_sleep):
            with caplog.at_level(logging.WARNING):
                result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True
        # No second of the confirmation budget is spent, and nothing is
        # reported about a device that answered as designed.
        assert slept.count(1) == 0
        assert "did not confirm" not in caplog.text

    @pytest.mark.asyncio
    async def test_missing_state_treated_as_done(self):
        """A missing TRV state ends the wait and still sets the flag."""
        mock_self, _ = self._mock_self(live_state=None, last_hvac_mode=HVACMode.HEAT)

        result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_system_mode_received_flag_set(self):
        """Test that system_mode_received flag is always set to True."""
        mock_self, _ = self._mock_self(
            live_state=HVACMode.HEAT, last_hvac_mode=HVACMode.HEAT
        )

        await check_system_mode(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_optimistic_mode_bounce_back_keeps_waiting_until_settled(self):
        """An optimistic mode that reverts to the old mode keeps the watchdog open."""
        mock_self, mock_state = self._mock_self(
            live_state=HVACMode.HEAT, last_hvac_mode=HVACMode.HEAT
        )
        trv = mock_self.real_trvs["climate.trv1"]
        trv.last_hvac_mode_sent = HVACMode.HEAT
        observations: list[tuple[bool, str | None]] = []
        match_checks = 0

        async def _fake_sleep(_duration: float) -> None:
            nonlocal match_checks
            if _duration > 1.0:
                match_checks += 1
                if match_checks == 1:
                    mock_state.state = HVACMode.OFF
                else:
                    mock_state.state = HVACMode.HEAT
            else:
                observations.append((trv.system_mode_received, trv.last_hvac_mode_sent))
                mock_state.state = HVACMode.HEAT

        with _waits_as_sleeps(_fake_sleep):
            result = await check_system_mode(mock_self, "climate.trv1")

        assert result is True
        assert match_checks == 2
        assert (False, HVACMode.HEAT) in observations
        assert trv.system_mode_received is True
        assert mock_self.real_trvs["climate.trv1"].last_hvac_mode_sent is None


# ---------------------------------------------------------------------------
# check_target_temperature
# ---------------------------------------------------------------------------


def _trv_awaiting_writes(commanded_setpoint, *values):
    """Return a TRV whose writes of ``values`` went out in order, unconfirmed."""
    return trv_record(
        entity_id="climate.trv1",
        commanded_setpoint=commanded_setpoint,
        pending_setpoints=[
            PendingSetpoint(value, index) for index, value in enumerate(values, start=1)
        ],
        last_setpoint_write_id=len(values),
        target_temperature_received=False,
    )


def _watch_last_write(mock_self, entity_id):
    """Start the setpoint watchdog for the last write the TRV records."""
    trv = mock_self.real_trvs[entity_id]
    return check_target_temperature(
        mock_self, entity_id, trv.last_setpoint_write_id, trv.commanded_setpoint
    )


class TestCheckTargetTemperature:
    """Test check_target_temperature function."""

    @pytest.mark.asyncio
    async def test_temperature_matches_immediately(self):
        """Test when temperature matches immediately."""
        mock_state = Mock()
        mock_state.attributes = {"temperature": 21.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].target_temperature_received is True

    @pytest.mark.asyncio
    async def test_unknown_state_treated_as_done(self):
        """An entity saying nothing leaves its device unaccounted for."""
        mock_state = Mock()
        mock_state.state = STATE_UNKNOWN
        mock_state.attributes = {"temperature": 18.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].target_temperature_received is True

    @pytest.mark.asyncio
    async def test_a_model_reporting_unknown_while_driven_is_waited_for(self):
        """The setpoint write is confirmed, not abandoned as an outage.

        A TRV driven through a mode its climate entity does not describe
        reports ``unknown`` for as long as that mode holds, so reading it
        as gone would end every confirmation wait before it began.
        """
        mock_state = Mock()
        mock_state.state = STATE_UNKNOWN
        mock_state.attributes = {"temperature": 18.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }
        trv = mock_self.real_trvs["climate.trv1"]
        trv.model_quirks = ZWA021
        trv.advanced = {"calibration": CalibrationOutput.DIRECT_VALVE_BASED}

        slept: list[float] = []
        original_sleep = asyncio.sleep

        async def mock_sleep(duration):
            slept.append(duration)
            if duration == 1:
                mock_state.attributes = {"temperature": 21.0}
            await original_sleep(0)

        with _waits_as_sleeps(mock_sleep):
            result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert slept.count(1) == 1

    @pytest.mark.asyncio
    async def test_step_grid_written_value_confirms_against_read_grid(self):
        """A step-grid written setpoint confirms against the 0.01 read grid.

        The write side stores commanded_setpoint rounded on the device step
        grid (round_by_step(20.7, 0.1) == 20.700000000000003), while the
        read-back passes through convert_to_float's 0.01 grid (20.7). The
        tolerance-based comparison must confirm immediately instead of
        polling until the 360s timeout.
        """
        from custom_components.better_thermostat.utils.helpers import round_by_step

        written = round_by_step(20.7, 0.1)
        assert written != 20.7  # the grids genuinely diverge

        mock_state = Mock()
        mock_state.attributes = {"temperature": 20.7}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=written,
                target_temperature_received=False,
            )
        }

        result = await asyncio.wait_for(
            _watch_last_write(mock_self, "climate.trv1"), timeout=10
        )

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].target_temperature_received is True

    @pytest.mark.asyncio
    async def test_range_mode_confirms_via_target_temperature_low(self):
        """A range-capable TRV confirms the write through target_temp_low."""
        mock_state = Mock()
        mock_state.attributes = {
            "temperature": 17.0,
            "target_temp_low": 21.0,
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE_RANGE),
        }

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].target_temperature_received is True

    @pytest.mark.asyncio
    async def test_temperature_is_none(self):
        """Test when current temperature is None."""
        mock_state = State("climate.trv1", HVACMode.HEAT, {"temperature": None})

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].target_temperature_received is True

    @pytest.mark.asyncio
    async def test_temperature_matches_after_delay(self):
        """Test when temperature matches after a delay."""
        mock_state = Mock()
        mock_state.attributes = {"temperature": 20.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        # Simulate temperature change after 0.1 seconds
        async def update_temperature():
            await asyncio.sleep(0.1)
            mock_state.attributes["temperature"] = 21.0

        update_task = asyncio.create_task(update_temperature())

        result = await _watch_last_write(mock_self, "climate.trv1")

        await update_task
        assert result is True
        assert mock_self.real_trvs["climate.trv1"].target_temperature_received is True

    @pytest.mark.asyncio
    async def test_timeout_after_360_seconds(self):
        """Test timeout after 360 seconds."""
        mock_state = Mock()
        mock_state.attributes = {"temperature": 20.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        # Track sleep calls
        sleep_count = 0
        original_sleep = asyncio.sleep

        async def mock_sleep(duration):
            nonlocal sleep_count
            if duration == 1:
                sleep_count += 1
                if sleep_count > 360:
                    return
            await original_sleep(0.001)

        with _waits_as_sleeps(mock_sleep):
            result = await _watch_last_write(mock_self, "climate.trv1")

            assert result is True
            assert (
                mock_self.real_trvs["climate.trv1"].target_temperature_received is True
            )

    @pytest.mark.asyncio
    async def test_writes_made_during_the_wait_survive_the_confirmation(self):
        """A confirmation retires the watched write and leaves the newer ones.

        The control loop writes 24.0 and 25.0 while the wait for 23.0 runs,
        each under a watchdog of its own. When the device then reports 23.0,
        the confirmation retires 23.0 alone, and the channel stays closed for
        the watchdog of the newest write to release.
        """
        trv = trv_record(
            entity_id="climate.trv1",
            commanded_setpoint=23.0,
            target_temperature_received=False,
        )
        watched = trv.remember_setpoint_written(23.0)

        def report(_entity_id):
            # The control loop writes again while the wait runs.
            trv.remember_setpoint_written(24.0)
            trv.remember_setpoint_written(25.0)
            return State("climate.trv1", HVACMode.HEAT, {"temperature": 23.0})

        mock_hass = MagicMock()
        mock_hass.states.get.side_effect = report

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}
        _, sleep_patch = _sleep_recorder()

        with sleep_patch:
            result = await check_target_temperature(
                mock_self, "climate.trv1", watched, 23.0
            )

        assert result is True
        assert trv.confirmed_setpoint == 23.0
        assert trv.echo_setpoint_values() == [24.0, 25.0]
        assert trv.target_temperature_received is False

    @pytest.mark.asyncio
    async def test_a_superseded_watchdog_ends_without_waiting_for_its_write(self):
        """A write a newer one replaced holds the channel no longer.

        The device never reports 23.0, and a newer write went out while the
        wait ran. The watchdog for 23.0 ends at once, without the timeout and
        without a warning; it confirms nothing and leaves the channel to the
        watchdog of the newer write.
        """
        trv = trv_record(
            entity_id="climate.trv1",
            commanded_setpoint=23.0,
            target_temperature_received=False,
        )
        watched = trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_written(24.0)

        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 24.0}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}
        durations, sleep_patch = _sleep_recorder()

        with sleep_patch, patch(f"{_CTRL}._LOGGER") as logger:
            result = await check_target_temperature(
                mock_self, "climate.trv1", watched, 23.0
            )

        assert result is True
        assert durations == []
        logger.warning.assert_not_called()
        assert trv.confirmed_setpoint is None
        assert trv.echo_setpoint_values() == [23.0, 24.0]
        assert trv.target_temperature_received is False

    @pytest.mark.asyncio
    async def test_a_write_made_while_the_watchdog_waits_ends_that_wait(self):
        """A newer write during the wait ends the older watchdog at its next poll.

        The device keeps reporting 22.0, so the watchdog for 23.0 polls and
        waits. During that wait the control loop writes 24.0. At the next
        poll the watchdog for 23.0 ends, without waiting out the timeout,
        without a warning and without releasing the channel.
        """
        trv = trv_record(
            entity_id="climate.trv1",
            commanded_setpoint=23.0,
            target_temperature_received=False,
        )
        watched = trv.remember_setpoint_written(23.0)

        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 22.0}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}
        durations = []

        async def _sleep(duration):
            durations.append(duration)
            if len(durations) == 1:
                trv.remember_setpoint_written(24.0)

        with _waits_as_sleeps(_sleep), patch(f"{_CTRL}._LOGGER") as logger:
            result = await check_target_temperature(
                mock_self, "climate.trv1", watched, 23.0
            )

        assert result is True
        assert durations == [1]
        assert mock_hass.states.get.call_count == 2
        logger.warning.assert_not_called()
        assert trv.confirmed_setpoint is None
        assert trv.echo_setpoint_values() == [23.0, 24.0]
        assert trv.target_temperature_received is False

    @pytest.mark.asyncio
    async def test_the_watchdog_of_the_newest_write_releases_the_channel(self):
        """The newest write's watchdog confirms it and opens the channel again."""
        trv = trv_record(
            entity_id="climate.trv1",
            commanded_setpoint=24.0,
            target_temperature_received=False,
        )
        trv.remember_setpoint_written(23.0)
        newest = trv.remember_setpoint_written(24.0)

        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 24.0}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}
        _, sleep_patch = _sleep_recorder()

        with sleep_patch:
            result = await check_target_temperature(
                mock_self, "climate.trv1", newest, 24.0
            )

        assert result is True
        assert trv.confirmed_setpoint == 24.0
        assert trv.echo_setpoint_values() == []
        assert trv.target_temperature_received is True

    @pytest.mark.asyncio
    async def test_a_watchdog_that_gives_up_records_the_setpoint_the_device_holds(self):
        """The setpoint a device holds instead of the write is BT's own.

        The device takes the write of 29.0 as 28.0, the highest setpoint it
        holds, and reports 28.0 until the watchdog gives up. From then on a
        report of 28.0 is the write as the device took it, not a press. The
        write itself stays the command and a value the device may still echo,
        so the control loop keeps telling the device it has not converged.
        """
        trv = trv_record(
            entity_id="climate.trv1",
            commanded_setpoint=29.0,
            confirmed_setpoint=20.5,
            target_temperature_received=False,
        )
        watched = trv.remember_setpoint_written(29.0)

        mock_hass = MagicMock()
        mock_hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 28.0}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}
        durations, sleep_patch = _sleep_recorder()

        with sleep_patch:
            result = await check_target_temperature(
                mock_self, "climate.trv1", watched, 29.0
            )

        assert result is True
        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1
        assert trv.confirmed_setpoint == 28.0
        assert trv.commanded_setpoint == 29.0
        assert trv.echo_setpoint_values() == [29.0]
        assert trv.target_temperature_received is True

    @pytest.mark.asyncio
    async def test_a_maintenance_write_cannot_confirm_the_control_write(self):
        """Valve maintenance moves commanded_setpoint without going through control.

        The watchdog waits on the command it was started for, so a device
        report of the maintenance value confirms nothing and the control
        write stays a value the device may still echo.
        """
        trv = _trv_awaiting_writes(23.0, 23.0)

        # The watchdog is polling for 23.0 when maintenance drives the delegate
        # to 8.0; the device then reports the maintenance value.
        def report(_entity_id):
            trv.commanded_setpoint = 8.0
            return State("climate.trv1", HVACMode.HEAT, {"temperature": 8.0})

        mock_hass = MagicMock()
        mock_hass.states.get.side_effect = report

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}
        _, sleep_patch = _sleep_recorder()

        with sleep_patch, patch(f"{_CTRL}.WRITE_CONFIRM_TIMEOUT_S", 3):
            result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert trv.confirmed_setpoint is None
        assert trv.echo_setpoint_values() == [23.0]

    @pytest.mark.asyncio
    async def test_a_confirmed_write_restarts_the_echo_set_at_the_command(self):
        """A confirmed write leaves the command as the one value that may echo.

        The device answers within the match tolerance of the command, so the
        writes before it cannot come back and the set restarts at the command
        itself, not at the report.
        """
        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 25.004}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": _trv_awaiting_writes(25.0, 26.0, 25.0)}
        _, sleep_patch = _sleep_recorder()

        with sleep_patch:
            result = await _watch_last_write(mock_self, "climate.trv1")

        trv = mock_self.real_trvs["climate.trv1"]
        assert result is True
        assert trv.confirmed_setpoint == 25.0
        assert trv.echo_setpoint_values() == []
        assert trv.commanded_setpoint == 25.0
        assert trv.target_temperature_received is True

    @pytest.mark.asyncio
    async def test_an_unreadable_setpoint_ends_the_wait_without_confirming(self):
        """A device publishing no setpoint confirms nothing.

        The wait ends, because there is nothing to poll for, but the writes
        the device may still hold stay remembered: a report that shows up
        again later can carry any of them.
        """
        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": None}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": _trv_awaiting_writes(22.0, 20.0, 22.0)}
        _, sleep_patch = _sleep_recorder()

        with sleep_patch:
            result = await _watch_last_write(mock_self, "climate.trv1")

        trv = mock_self.real_trvs["climate.trv1"]
        assert result is True
        assert trv.target_temperature_received is True
        assert trv.echo_setpoint_values() == [20.0, 22.0]

    @pytest.mark.asyncio
    async def test_a_give_up_keeps_the_echo_set_and_the_command(self, caplog):
        """A write the device does not take leaves the echo set as it stands.

        The device stays on the earlier write, so both that value and the
        command remain values a report may carry as BT's own; the command
        stays on record for the reconciler.
        """
        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 26.0}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": _trv_awaiting_writes(25.0, 26.0, 25.0)}
        _, sleep_patch = _sleep_recorder()

        with sleep_patch, caplog.at_level(logging.WARNING):
            result = await _watch_last_write(mock_self, "climate.trv1")

        trv = mock_self.real_trvs["climate.trv1"]
        assert result is True
        assert trv.echo_setpoint_values() == [26.0, 25.0]
        assert trv.commanded_setpoint == 25.0
        assert trv.target_temperature_received is True
        assert "did not confirm the target temperature" in caplog.text

    @pytest.mark.asyncio
    async def test_convert_to_float_called(self):
        """Test that convert_to_float is used for temperature conversion."""
        mock_state = Mock()
        mock_state.attributes = {"temperature": "21.0"}  # String value

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }

        result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        # convert_to_float should handle string "21.0" and match float 21.0

    @pytest.mark.asyncio
    async def test_optimistic_setpoint_bounce_back_keeps_previous_confirmation(self):
        """An optimistic setpoint reverting during settle preserves the old confirmation."""
        trv = trv_record(
            entity_id="climate.trv1",
            confirmed_setpoint=19.5,
            commanded_setpoint=17.5,
            target_temperature_received=False,
        )
        watched = trv.remember_setpoint_written(17.5)
        reported = State("climate.trv1", HVACMode.HEAT, {"temperature": 17.5})

        mock_hass = MagicMock()
        mock_hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_hass.states.get.side_effect = lambda _entity_id: reported

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}

        snapshots_on_revert: list[tuple[float | None, list[float], bool]] = []
        settle_checks = 0

        async def _fake_sleep(duration: float) -> None:
            nonlocal reported, settle_checks
            if duration > 1.0:
                settle_checks += 1
                if settle_checks == 1:
                    reported = State(
                        "climate.trv1", HVACMode.HEAT, {"temperature": 19.5}
                    )
            else:
                snapshots_on_revert.append(
                    (
                        trv.confirmed_setpoint,
                        list(trv.echo_setpoint_values()),
                        trv.target_temperature_received,
                    )
                )
                reported = State("climate.trv1", HVACMode.HEAT, {"temperature": 17.5})

        with _waits_as_sleeps(_fake_sleep):
            result = await check_target_temperature(
                mock_self, "climate.trv1", watched, 17.5
            )

        assert result is True
        assert settle_checks == 2
        assert snapshots_on_revert == [(19.5, [17.5], False)]
        assert trv.confirmed_setpoint == 17.5
        assert trv.echo_setpoint_values() == []
        assert trv.target_temperature_received is True

    @pytest.mark.asyncio
    async def test_flapping_optimistic_setpoint_ends_on_timeout(self, caplog):
        """A setpoint oscillating between match and stale value terminates at timeout."""
        trv = _trv_awaiting_writes(17.5, 17.5)
        trv.confirmed_setpoint = 19.5
        reported = State("climate.trv1", HVACMode.HEAT, {"temperature": 17.5})

        mock_hass = MagicMock()
        mock_hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_hass.states.get.side_effect = lambda _entity_id: reported

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}

        async def _fake_sleep(duration: float) -> None:
            nonlocal reported
            setpoint = 19.5 if duration > 1.0 else 17.5
            reported = State("climate.trv1", HVACMode.HEAT, {"temperature": setpoint})

        with (
            _waits_as_sleeps(_fake_sleep),
            patch(f"{_CTRL}.WRITE_CONFIRM_TIMEOUT_S", 6),
            caplog.at_level(logging.WARNING),
        ):
            result = await _watch_last_write(mock_self, "climate.trv1")

        assert result is True
        assert trv.target_temperature_received is True
        assert 17.5 in trv.echo_setpoint_values()
        assert "did not confirm the target temperature" in caplog.text

    @pytest.mark.asyncio
    async def test_maintenance_echo_during_watchdog_survives_confirmation_without_superseding(
        self,
    ):
        """A maintenance echo recorded during a confirmation settle pause survives confirmation."""
        trv = trv_record(
            entity_id="climate.trv1",
            confirmed_setpoint=19.5,
            commanded_setpoint=21.0,
            target_temperature_received=False,
        )
        watched = trv.remember_setpoint_written(21.0)
        reported = State("climate.trv1", HVACMode.HEAT, {"temperature": 21.0})

        mock_hass = MagicMock()
        mock_hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_hass.states.get.return_value = reported

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {"climate.trv1": trv}

        recorded = False

        async def _fake_sleep(duration: float) -> None:
            nonlocal recorded
            if duration > 1.0 and not recorded:
                recorded = True
                trv.remember_setpoint_echo(30.0)

        with _waits_as_sleeps(_fake_sleep):
            result = await check_target_temperature(
                mock_self, "climate.trv1", watched, 21.0
            )

        assert recorded
        assert result is True
        assert trv.last_setpoint_write_id == watched
        assert trv.target_temperature_received is True
        assert trv.confirmed_setpoint == 21.0
        assert trv.echo_setpoint_values() == [30.0]

        later = trv.remember_setpoint_written(22.0)
        trv.remember_setpoint_confirmed(22.0, later)
        assert trv.echo_setpoint_values() == []


# ---------------------------------------------------------------------------
# _get_valve_control — boost mode is gated by calibration_output
# ---------------------------------------------------------------------------


class TestGetValveControlBoostCalibrationOutput:
    """Boost mode controls the valve only on TRVs with direct valve control."""

    def _mock_in_boost(self):
        mock_self = ThermostatStandIn()
        mock_self.preset_mode = "boost"
        mock_self.room_temperature = 19.0
        mock_self.heat_target_temperature = 22.0
        mock_self.real_trvs = {"climate.trv1": trv_record(entity_id="climate.trv1")}
        return mock_self

    def test_boost_direct_valve_returns_valve_settings(self):
        """DIRECT_VALVE_BASED + boost → valve_percent=100, source='boost_mode'."""
        mock_self = self._mock_in_boost()
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert source == "boost_mode"
        assert bal == {"valve_percent": 100, "apply_valve": True}

    @pytest.mark.parametrize(
        "calibration_mode",
        [
            CalibrationMode.DEFAULT,
            CalibrationMode.AGGRESSIVE_CALIBRATION,
            CalibrationMode.NO_CALIBRATION,
            None,
        ],
    )
    def test_boost_leaves_a_valve_bt_never_writes_alone(self, calibration_mode):
        """Under a mode that only sends setpoints, boost heats by setpoint.

        Nothing writes this valve once boost ends, so a boost opening would
        stay for good: a Sonoff TRVZB at opening 100 / closing 0 no longer
        closes while it idles and overheats the room.
        """
        mock_self = self._mock_in_boost()
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            calibration_mode,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal is None
        assert source is None

    def test_boost_local_based_returns_none(self):
        """LOCAL_BASED (offset) + boost → no valve override (None, None)."""
        mock_self = self._mock_in_boost()
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.LOCAL_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal is None
        assert source is None

    def test_boost_target_temperature_based_returns_none(self):
        """TARGET_TEMP_BASED + boost → no valve override (None, None)."""
        mock_self = self._mock_in_boost()
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.TARGET_TEMP_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal is None
        assert source is None


# ---------------------------------------------------------------------------
# _get_valve_control — boost mode honors valve_max_opening
# ---------------------------------------------------------------------------


class TestGetValveControlBoostMaxOpening:
    """Boost mode should clamp valve_percent to the user's valve_max_opening."""

    def _mock_in_boost(self, max_opening):
        mock_self = ThermostatStandIn()
        mock_self.preset_mode = "boost"
        mock_self.room_temperature = 19.0
        mock_self.heat_target_temperature = 22.0
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1", valve_max_opening=max_opening
            )
        }
        return mock_self

    def test_no_setting_defaults_to_100(self):
        """Without a configured limit, boost still applies 100%."""
        mock_self = self._mock_in_boost(max_opening=None)
        mock_self.real_trvs["climate.trv1"] = trv_record(entity_id="climate.trv1")
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert source == "boost_mode"
        assert bal == {"valve_percent": 100, "apply_valve": True}

    def test_setting_100_returns_100(self):
        """An explicit 100% setting yields 100%."""
        mock_self = self._mock_in_boost(max_opening=100)
        bal, _ = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal == {"valve_percent": 100, "apply_valve": True}

    def test_setting_60_clamps_to_60(self):
        """Boost respects a configured 60% maximum."""
        mock_self = self._mock_in_boost(max_opening=60)
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert source == "boost_mode"
        assert bal == {"valve_percent": 60, "apply_valve": True}

    def test_float_setting_rounded(self):
        """Non-integer settings round to nearest int and clamp to [0, 100]."""
        mock_self = self._mock_in_boost(max_opening=72.6)
        bal, _ = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal == {"valve_percent": 73, "apply_valve": True}

    def test_out_of_range_setting_clamped_to_100(self):
        """A nonsensical >100 value is clamped to 100."""
        mock_self = self._mock_in_boost(max_opening=150)
        bal, _ = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal == {"valve_percent": 100, "apply_valve": True}

    def test_non_numeric_setting_defaults_to_100(self):
        """A garbage non-numeric setting is treated as 'no limit'."""
        mock_self = self._mock_in_boost(max_opening="not a number")
        bal, _ = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.MPC_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert bal == {"valve_percent": 100, "apply_valve": True}


class TestGetValveControlOffIntent:
    """An OFF intent closes the valve of a direct-valve TRV wherever BT drives it."""

    _BALANCE = HeatingPowerBalance(
        valve_percent=80,
        apply_valve=True,
        controller=CalibrationMode.HEATING_POWER_CALIBRATION,
        debug={"source": "heating_power_calibration"},
    )

    def _mock_with_balance(self):
        mock_self = ThermostatStandIn()
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1", calibration_balance=self._BALANCE
            )
        }
        return mock_self

    def test_off_intent_outranks_the_calibration_balance(self):
        """A controller balance left open does not survive an OFF intent."""
        mock_self = self._mock_with_balance()
        bal, source = _get_valve_control(
            mock_self,
            make_snapshot(),
            "climate.trv1",
            CalibrationMode.HEATING_POWER_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.OFF,
        )
        assert source == "hvac_off"
        assert bal == {"valve_percent": 0, "apply_valve": True}

    def test_off_intent_closes_without_a_calibration_balance(self):
        """A controller that publishes nothing while off still gets the valve closed."""
        mock_self = ThermostatStandIn()
        mock_self.real_trvs = {"climate.trv1": trv_record(entity_id="climate.trv1")}
        bal, source = _get_valve_control(
            mock_self,
            make_snapshot(),
            "climate.trv1",
            CalibrationMode.TPI_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.OFF,
        )
        assert source == "hvac_off"
        assert bal == {"valve_percent": 0, "apply_valve": True}

    def test_off_intent_outranks_boost(self):
        """Boost does not open a valve the intent holds off."""
        mock_self = self._mock_with_balance()
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            CalibrationMode.HEATING_POWER_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.OFF,
        )
        assert source == "hvac_off"
        assert bal == {"valve_percent": 0, "apply_valve": True}

    def test_off_intent_leaves_a_non_valve_trv_alone(self):
        """A TRV controlled by offset takes no valve command, off or not."""
        mock_self = self._mock_with_balance()
        bal, source = _get_valve_control(
            mock_self,
            make_snapshot(),
            "climate.trv1",
            CalibrationMode.HEATING_POWER_CALIBRATION,
            CalibrationOutput.LOCAL_BASED,
            hvac_mode=HvacMode.OFF,
        )
        assert bal is None
        assert source is None

    def test_off_intent_leaves_a_valve_bt_never_writes_alone(self):
        """Under a mode that only sends setpoints, nothing would reopen the valve."""
        mock_self = self._mock_with_balance()
        bal, source = _get_valve_control(
            mock_self,
            make_snapshot(),
            "climate.trv1",
            CalibrationMode.DEFAULT,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.OFF,
        )
        assert bal is None
        assert source is None

    @pytest.mark.parametrize(
        "calibration_mode",
        [
            CalibrationMode.DEFAULT,
            CalibrationMode.AGGRESSIVE_CALIBRATION,
            CalibrationMode.NO_CALIBRATION,
        ],
    )
    def test_off_intent_during_boost_leaves_a_valve_bt_never_writes_alone(
        self, calibration_mode
    ):
        """Boost does not open this valve either, so nothing needs closing.

        A 0 % written here would be the last valve write once boost ends: a
        Sonoff TRVZB keeps it as the opening limit while it heats and leaves
        the room cold.
        """
        mock_self = self._mock_with_balance()
        bal, source = _get_valve_control(
            mock_self,
            _boost_snapshot(),
            "climate.trv1",
            calibration_mode,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.OFF,
        )
        assert bal is None
        assert source is None

    def test_heat_intent_follows_the_calibration_balance(self):
        """Switched back on, the controller's balance drives the valve again."""
        mock_self = self._mock_with_balance()
        bal, source = _get_valve_control(
            mock_self,
            make_snapshot(),
            "climate.trv1",
            CalibrationMode.HEATING_POWER_CALIBRATION,
            CalibrationOutput.DIRECT_VALVE_BASED,
            hvac_mode=HvacMode.HEAT,
        )
        assert source == CalibrationMode.HEATING_POWER_CALIBRATION.value
        assert bal == self._BALANCE


class TestReconcileTolerance:
    """Tests for _reconcile_tolerance()."""

    @staticmethod
    def _mock_self(system_unit=UnitOfTemperature.CELSIUS):
        mock_self = ThermostatStandIn()
        mock_self.device_name = "Test"
        mock_self.hass.config.units.temperature_unit = system_unit
        return mock_self

    @staticmethod
    def _state(attributes):
        state = Mock()
        state.attributes = attributes
        return state

    def test_no_reported_step_falls_back_to_the_base_tolerance(self):
        """Without a usable step there is no grid to derive a tolerance from."""
        tolerance = _reconcile_tolerance(self._mock_self(), self._state({}))
        assert tolerance == RECONCILE_TOLERANCE_K

    def test_celsius_step_yields_half_a_step(self):
        """A snapped value sits at most half a step from the commanded one."""
        tolerance = _reconcile_tolerance(
            self._mock_self(), self._state({"target_temp_step": 0.5})
        )
        assert tolerance == pytest.approx(0.25, abs=1e-5)

    def test_fahrenheit_step_scales_as_an_interval(self):
        """A 1 °F step is 0.5556 K, so the tolerance is half of that."""
        tolerance = _reconcile_tolerance(
            self._mock_self(UnitOfTemperature.FAHRENHEIT),
            self._state({"target_temp_step": 1.0}),
        )
        assert tolerance == pytest.approx(1.0 * 5.0 / 9.0 / 2.0, abs=1e-5)

    def test_kelvin_step_is_not_scaled(self):
        """A Kelvin interval equals a Celsius one."""
        tolerance = _reconcile_tolerance(
            self._mock_self(UnitOfTemperature.KELVIN),
            self._state({"target_temp_step": 0.5}),
        )
        assert tolerance == pytest.approx(0.25, abs=1e-5)


# ---------------------------------------------------------------------------
# advance_hvac_action
# ---------------------------------------------------------------------------


class TestAdvanceHvacAction:
    """The per-cycle advance of the heating action and its hysteresis band."""

    @staticmethod
    def _mock_self():
        """Build a stand-in entity whose recompute raises.

        Returns
        -------
        Mock
            an entity whose ``_compute_hvac_action_pure`` raises a ValueError
        """
        mock_self = ThermostatStandIn()
        mock_self.attr_hvac_action = None
        mock_self.device_name = "test_thermostat"
        mock_self._compute_hvac_action_pure.side_effect = ValueError("no snapshot")
        return mock_self

    def test_a_cycle_keeps_the_previous_action_and_commits_the_new_one(self):
        """The action the cycle replaces is kept for change detection.

        The recompute's hysteresis state is committed and its action becomes
        the current one, while the one it replaces moves to
        ``old_attr_hvac_action``.
        """
        mock_self = ThermostatStandIn()
        mock_self.attr_hvac_action = HVACAction.HEATING
        result = Mock(action=HVACAction.IDLE)
        mock_self._compute_hvac_action_pure.return_value = result

        advance_hvac_action(mock_self)

        assert mock_self.old_attr_hvac_action == HVACAction.HEATING
        assert mock_self.attr_hvac_action == HVACAction.IDLE
        mock_self._commit_hvac_action.assert_called_once_with(result)

    def test_a_failing_recompute_carries_its_traceback_into_the_log(self, caplog):
        """The swallowed exception and its frames reach the reporting record.

        The cycle goes on to the device writes, so a band that stops advancing
        shows up as a heating action that no longer moves and nothing else. The
        entry that reports the failure is the only place the cause can still be
        read, and the frames are the half of it that names where the recompute
        broke. An exception carried without its traceback still renders its own
        message, so the type and the message alone do not pin them.
        """
        mock_self = self._mock_self()

        with caplog.at_level(logging.DEBUG):
            advance_hvac_action(mock_self)

        records = [
            record
            for record in caplog.records
            if "hvac action recompute failed" in record.getMessage()
        ]
        assert len(records) == 1
        record = records[0]
        assert record.exc_info is not None
        assert isinstance(record.exc_info[1], ValueError)
        assert record.exc_info[2] is not None
        assert "advance_hvac_action" in [
            frame.name for frame in traceback.extract_tb(record.exc_info[2])
        ]
        assert "Traceback (most recent call last)" in caplog.text
        assert "no snapshot" in caplog.text


# check_calibration
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _waits_as_sleeps(sleep):
    """Hand every watchdog wait to ``sleep`` the way the old polls slept.

    A wait on a watch's shared deadline stands for one second of polling:
    ``sleep(1)`` runs and the wait reports a change, until the window's
    seconds are spent, when it reports the deadline. The window is read
    from ``controlling`` at each wait, so a test patching the timeout
    shortens it. A settle window or a
    timer runs ``sleep`` with its length and passes without a report.
    """
    polls: dict[int, int] = {}

    async def _wait_for_change(_hass, _entity_ids, until, **_kwargs):
        if isinstance(until, HaDeadline):
            await sleep(1)
            polls[id(until)] = polls.get(id(until), 0) + 1
            return polls[id(until)] <= controlling_module.WRITE_CONFIRM_TIMEOUT_S
        await sleep(until)
        return False

    async def _timer(_hass, seconds):
        await sleep(seconds)

    with (
        patch(f"{_CTRL}.wait_for_change", new=_wait_for_change),
        patch(f"{_CTRL}.wait_for_ha_timer", new=_timer),
    ):
        yield


def _sleep_recorder():
    """Patch the watchdog waits to a poll emulation that records each wait."""
    durations: list[float] = []

    async def _record(duration):
        durations.append(duration)

    return durations, _waits_as_sleeps(_record)


class TestCheckCalibration:
    """The calibration watchdog always releases the offset write gate.

    Without it, an offset the device never acknowledges leaves
    calibration_received False for the lifetime of the entity and no
    further offset is ever written.
    """

    @staticmethod
    def _mock_self(live_state=HVACMode.HEAT, **trv_overrides):
        """Build a mock BetterThermostat around one offset-writing TRV."""
        mock_state = Mock()
        mock_state.state = live_state

        mock_hass = Mock()
        mock_hass.states.get.return_value = (
            mock_state if live_state is not None else None
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": replace(
                trv_record(
                    entity_id="climate.trv1",
                    last_calibration=-2.0,
                    local_calibration_step=0.5,
                    calibration_received=False,
                ),
                **trv_overrides,
            )
        }
        return mock_self

    @pytest.mark.asyncio
    async def test_matching_offset_confirms_immediately(self, caplog):
        """A device already holding the written offset confirms at once."""
        mock_self = self._mock_self()
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-2.0),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert 1 not in durations
        assert caplog.records == []

    @pytest.mark.asyncio
    async def test_half_a_step_away_confirms(self):
        """The device's own grid snap is a confirmation, not a miss."""
        mock_self = self._mock_self(local_calibration_step=1.0)
        durations, sleep_patch = _sleep_recorder()

        with (
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-2.5),
            sleep_patch,
        ):
            await check_calibration(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert 1 not in durations

    @pytest.mark.asyncio
    async def test_a_report_one_step_below_the_command_confirms(self, caplog):
        """A truncated offset count is the command, not a miss.

        A value written as 6.3 arrives as ``int(6.3 / 0.1) == 62`` counts
        on a 0.1 K device, so it holds and reports 6.2; the watchdog
        reads that report as the command it was armed for.
        """
        mock_self = self._mock_self(last_calibration=6.3, local_calibration_step=0.1)
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=6.2),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert 1 not in durations
        assert "did not confirm the calibration offset" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_negative_report_one_step_nearer_zero_confirms(self, caplog):
        """Truncation toward zero puts a negative report above the command.

        A value written as -6.3 arrives as ``int(-6.3 / 0.1) == -62``
        counts, so the device holds and reports -6.2; the watchdog reads
        that report as the command it was armed for.
        """
        mock_self = self._mock_self(last_calibration=-6.3, local_calibration_step=0.1)
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-6.2),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert 1 not in durations
        assert "did not confirm the calibration offset" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_report_two_steps_below_the_command_does_not_confirm(self, caplog):
        """Two steps of distance is a lost write; the gate still opens."""
        mock_self = self._mock_self(last_calibration=6.3, local_calibration_step=0.1)
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=6.1),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1
        assert "did not confirm the calibration offset" in caplog.text

    @pytest.mark.asyncio
    async def test_offset_confirmed_after_a_delay_logs_no_warning(self, caplog):
        """A late confirmation ends the wait without an annunciation."""
        mock_self = self._mock_self()
        reports = [-1.0, -1.0, -1.0, -2.0]
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(
                f"{_CTRL}.get_calibration_offset",
                autospec=True,
                side_effect=lambda *_: reports.pop(0),
            ),
            sleep_patch,
        ):
            await check_calibration(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert durations.count(1) == 3
        assert caplog.records == []

    @pytest.mark.asyncio
    async def test_unconfirmed_offset_times_out_and_still_releases(self, caplog):
        """A device that never takes the offset releases the gate anyway.

        The release is what paces the re-assert: the write gate only
        re-sends once the flag is back, so an unacknowledged offset is
        retried once per confirmation window, not once per cycle.
        """
        mock_self = self._mock_self()
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-1.0),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1
        assert "did not confirm the calibration offset" in caplog.text

    @pytest.mark.asyncio
    async def test_unparseable_report_is_not_a_confirmation(self, caplog):
        """A garbage reading confirms nothing and runs into the timeout."""
        mock_self = self._mock_self()
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(
                f"{_CTRL}.get_calibration_offset",
                autospec=True,
                return_value="not-a-number",
            ),
            sleep_patch,
        ):
            await check_calibration(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1
        assert "did not confirm the calibration offset" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("live_state", [None, STATE_UNAVAILABLE, STATE_UNKNOWN])
    async def test_unreachable_trv_ends_the_wait(self, live_state):
        """A TRV that dropped out cannot confirm; the gate opens regardless."""
        mock_self = self._mock_self(live_state=live_state)
        durations, sleep_patch = _sleep_recorder()

        with (
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-1.0),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1")

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert 1 not in durations

    @pytest.mark.asyncio
    async def test_adapter_error_still_releases_the_write_gate(self):
        """An adapter raising mid-poll does not wedge the offset channel.

        The offset write only goes out while calibration_received is
        True, so a watchdog that ended without releasing it would
        silence the channel for the lifetime of the entity.
        """
        mock_self = self._mock_self()

        async def _raise(_self, _entity_id):
            raise RuntimeError("adapter unavailable")

        with patch(f"{_CTRL}.get_calibration_offset", new=_raise):
            with pytest.raises(RuntimeError):
                await check_calibration(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].calibration_received is True

    @pytest.mark.asyncio
    async def test_cancellation_still_releases_the_write_gate(self):
        """A cancelled watchdog leaves the offset channel writable."""
        mock_self = self._mock_self()

        with patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=0.0):
            task = asyncio.create_task(check_calibration(mock_self, "climate.trv1"))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert mock_self.real_trvs["climate.trv1"].calibration_received is True


class TestCheckCalibrationGeneration:
    """Only the watchdog of the command in flight may open the write gate."""

    @pytest.mark.asyncio
    async def test_superseded_watchdog_leaves_the_gate_closed(self, caplog):
        """A newer command in flight keeps the channel closed."""
        mock_self = TestCheckCalibration._mock_self(
            last_calibration=-3.0, calibration_write_generation=2
        )
        durations, sleep_patch = _sleep_recorder()

        with (
            caplog.at_level(logging.WARNING, logger=_CTRL),
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-3.0),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1", 1)

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is False
        assert caplog.records == []
        assert durations == []

    @pytest.mark.asyncio
    async def test_superseded_watchdog_leaves_the_gate_closed_on_an_error(self):
        """An adapter error in a superseded watchdog opens nothing either."""
        mock_self = TestCheckCalibration._mock_self(
            last_calibration=-3.0, calibration_write_generation=1
        )

        async def _supersede_then_raise(_self, _entity_id):
            """Overtake this watchdog inside the poll it then fails on."""
            mock_self.real_trvs["climate.trv1"].calibration_write_generation = 2
            raise RuntimeError("adapter unavailable")

        with (
            patch(f"{_CTRL}.get_calibration_offset", new=_supersede_then_raise),
            pytest.raises(RuntimeError),
        ):
            await check_calibration(mock_self, "climate.trv1", 1)

        assert mock_self.real_trvs["climate.trv1"].calibration_received is False

    @pytest.mark.asyncio
    async def test_owning_watchdog_still_releases_the_gate(self):
        """The watchdog whose generation is still current releases the gate."""
        mock_self = TestCheckCalibration._mock_self(
            last_calibration=-3.0, calibration_write_generation=2
        )
        _, sleep_patch = _sleep_recorder()

        with (
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-3.0),
            sleep_patch,
        ):
            result = await check_calibration(mock_self, "climate.trv1", 2)

        assert result is True
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True

    @pytest.mark.asyncio
    async def test_superseded_mid_wait_stops_polling(self):
        """A watchdog overtaken while waiting stops instead of timing out."""
        mock_self = TestCheckCalibration._mock_self(
            last_calibration=-3.0, calibration_write_generation=1
        )
        durations, sleep_patch = _sleep_recorder()
        polls = []

        async def _get_offset(_self, _entity_id):
            polls.append(len(polls))
            if len(polls) == 3:
                mock_self.real_trvs["climate.trv1"].calibration_write_generation = 2
            return 0.0

        with patch(f"{_CTRL}.get_calibration_offset", new=_get_offset), sleep_patch:
            result = await check_calibration(mock_self, "climate.trv1", 1)

        assert result is True
        assert len(polls) == 3
        assert durations.count(1) == 3
        assert mock_self.real_trvs["climate.trv1"].calibration_received is False


class TestCalibrationMatchTolerance:
    """Tests for offset_match_tolerance()."""

    @staticmethod
    def _mock_self(step):
        mock_self = ThermostatStandIn()
        mock_self.device_name = "Test"
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1", local_calibration_step=step
            )
        }
        return mock_self

    @pytest.mark.parametrize("step", [0.1, 0.5, 1.0])
    def test_step_yields_a_full_step(self, step):
        """A truncated offset count sits one step nearer zero than the command."""
        tolerance = offset_match_tolerance(self._mock_self(step), "climate.trv1")
        assert tolerance == pytest.approx(step, abs=1e-5)

    def test_unusable_step_falls_back_to_the_floor(self):
        """Without a usable step there is no grid to derive a tolerance from."""
        tolerance = offset_match_tolerance(self._mock_self(0), "climate.trv1")
        assert tolerance == OFFSET_MATCH_TOLERANCE_K

    def test_step_below_the_floor_does_not_narrow_it(self):
        """A declared step finer than the reported grid does not narrow it."""
        tolerance = offset_match_tolerance(self._mock_self(0.01), "climate.trv1")
        assert tolerance == OFFSET_MATCH_TOLERANCE_K

    def test_the_floor_is_the_offset_channel_s_own(self):
        """The offset floor is pinned; the setpoint channel keeps its own."""
        from custom_components.better_thermostat.utils.helpers import (
            SETPOINT_MATCH_TOLERANCE,
        )

        assert OFFSET_MATCH_TOLERANCE_K == 0.05
        assert SETPOINT_MATCH_TOLERANCE == 0.01


# ---------------------------------------------------------------------------
# All three write watchdogs share one confirmation window
# ---------------------------------------------------------------------------


class TestWriteConfirmTimeout:
    """Every write channel polls for WRITE_CONFIRM_TIMEOUT_S before giving up."""

    @pytest.mark.asyncio
    async def test_system_mode_polls_for_the_shared_window(self):
        """check_system_mode polls one second at a time up to the window."""
        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State("climate.trv1", HVACMode.OFF)

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                last_hvac_mode=HVACMode.HEAT,
                system_mode_received=False,
            )
        }
        durations, sleep_patch = _sleep_recorder()

        with sleep_patch:
            await check_system_mode(mock_self, "climate.trv1")

        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1

    @pytest.mark.asyncio
    async def test_target_temperature_polls_for_the_shared_window(self):
        """check_target_temperature polls one second at a time up to the window."""
        mock_hass = MagicMock()
        mock_hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 20.0}
        )

        mock_self = ThermostatStandIn()
        mock_self.device_name = "test_thermostat"
        mock_self.hass = mock_hass
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                commanded_setpoint=21.0,
                target_temperature_received=False,
            )
        }
        durations, sleep_patch = _sleep_recorder()

        with sleep_patch:
            await _watch_last_write(mock_self, "climate.trv1")

        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1

    @pytest.mark.asyncio
    async def test_calibration_polls_for_the_shared_window(self):
        """check_calibration polls one second at a time up to the window."""
        mock_self = TestCheckCalibration._mock_self()
        durations, sleep_patch = _sleep_recorder()

        with (
            patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-1.0),
            sleep_patch,
        ):
            await check_calibration(mock_self, "climate.trv1")

        assert durations.count(1) == WRITE_CONFIRM_TIMEOUT_S + 1


def _ramses_zone_awaiting_heat(mode_setpoint):
    """Return a stand-in driving a RAMSES zone off with a heating write unconfirmed."""
    mock_state = Mock()
    mock_state.state = HVACMode.OFF
    mock_state.attributes = {
        "temperature": 22.0,
        "mode": {"mode": "permanent_override", "setpoint": mode_setpoint},
        "config": {"min_temp": 5.0, "max_temp": 35.0},
    }
    mock_hass = Mock()
    mock_hass.states.get.return_value = mock_state

    mock_self = ThermostatStandIn()
    mock_self.device_name = "test_thermostat"
    mock_self.hass = mock_hass
    trv = _trv_awaiting_writes(22.0, 22.0)
    trv.integration = "ramses_cc"
    trv.unapplied_setpoint_writes = 2
    mock_self.real_trvs = {"climate.trv1": trv}
    return mock_self, mock_state


class TestCheckTargetTemperatureRamses:
    """A RAMSES zone takes a heating setpoint once its mode leaves OFF."""

    @pytest.mark.asyncio
    async def test_a_zone_whose_mode_stays_at_the_off_threshold_is_not_confirmed(self):
        mock_self, _state = _ramses_zone_awaiting_heat(mode_setpoint=5.0)

        async def _sleep(_duration):
            await asyncio.sleep(0)

        with (
            patch.object(controlling_module, "WRITE_CONFIRM_TIMEOUT_S", 3),
            _waits_as_sleeps(_sleep),
        ):
            await _watch_last_write(mock_self, "climate.trv1")

        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.unapplied_setpoint_writes == 2

    @pytest.mark.asyncio
    async def test_a_zone_is_confirmed_once_its_mode_takes_the_setpoint(self):
        mock_self, mock_state = _ramses_zone_awaiting_heat(mode_setpoint=5.0)

        async def _sleep(duration):
            if duration == 1:
                mock_state.state = HVACMode.HEAT
                mock_state.attributes = {
                    **mock_state.attributes,
                    "mode": {"mode": "permanent_override", "setpoint": 22.0},
                }
            await asyncio.sleep(0)

        with _waits_as_sleeps(_sleep):
            await _watch_last_write(mock_self, "climate.trv1")

        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.unapplied_setpoint_writes == 0
        assert trv.target_temperature_received is True
