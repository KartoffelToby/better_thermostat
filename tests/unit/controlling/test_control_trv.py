"""Tests for control_trv function in utils/controlling.py.

This is the most complex function in controlling.py with ~600 lines of code.
It has two main paths:
1. Unavailable TRV path (lines 263-591)
2. Available TRV path (lines 593-838)

Absorbed tests from:
- tests/unit/test_boost_mode.py (boost mode valve control & safety overrides)
- tests/unit/test_race_condition_lock_coverage.py (parallel TRV lock protection)
- tests/test_grouped_trv_calibration.py (calibration_received flag reset)
- tests/unit/test_unavailable_trv_no_operations.py (unavailable skip logic)
"""

import asyncio
from collections.abc import Coroutine
from dataclasses import replace
import importlib
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from homeassistant.components.climate.const import PRESET_BOOST, HVACAction, HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.adapters import delegate, generic, ramses_cc
from custom_components.better_thermostat.climate import _refresh_trv_model
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import running_kernel_state
from custom_components.better_thermostat.core.desired import (
    DesiredState,
    HeatingBlock,
    TrvDesired,
)
from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.core.fsm.mode import ModeState
from custom_components.better_thermostat.core.fsm.reachability import ReachabilityState
from custom_components.better_thermostat.core.fsm.window import WindowPhase, WindowState
from custom_components.better_thermostat.core.offset_limit import OffsetAtLimit
from custom_components.better_thermostat.core.recorder import FlightRecorder
from custom_components.better_thermostat.core.snapshot import (
    HvacMode as CoreHvacMode,
    TrvReported,
    parse_hvac_mode as _parse_mode,
)
from custom_components.better_thermostat.model_fixes import TRVZB, ZWA021
from custom_components.better_thermostat.trv import UnreadReport
from custom_components.better_thermostat.utils.const import (
    CONF_HOMEMATICIP,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    HOMEMATICIP_MIN_WRITE_INTERVAL_S,
    MIN_WRITE_INTERVAL_S,
    SETPOINT_RETRY_BACKOFF_MAX_S,
    SETPOINT_UNAPPLIED_WRITES_LIMIT,
    TaskManager,
    _heating_rests_dual_role_device,
    _held_report_control_inputs,
    _mode_switched_during_cycle,
    _schedule_budget_retry,
    _setpoint_turned_during_cycle,
    check_calibration,
    check_target_temperature,
    compute_control_cycle,
    control_trv,
    desired_diverges,
)
from custom_components.better_thermostat.utils.helpers import resolve_inbound_setpoint
from custom_components.better_thermostat.utils.watcher import get_device_errors
from tests import stub_adapter
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    make_snapshot,
    release_device,
    trv_record,
)

# The quirk module of a model that ignores its calibration offset.
IGNORED_OFFSET_QUIRK = importlib.import_module(
    "custom_components.better_thermostat.model_fixes.20480"
)

# The Kasa KE100, which ignores its offset over Matter only.
KE100_QUIRK = importlib.import_module(
    "custom_components.better_thermostat.model_fixes.KE100"
)

# All delegate / helper functions that control_trv calls.  We patch them at the
# *controlling* module level because that is where they are imported. The two
# halves of a TRV mode write are patched in the delegate, where
# ``write_hvac_mode`` calls them.
_CTRL = "custom_components.better_thermostat.utils.controlling"
_HELPERS = "custom_components.better_thermostat.utils.helpers"
_DELEGATE = "custom_components.better_thermostat.adapters.delegate"
_PATCHES = {
    "convert_outbound_states": f"{_CTRL}.convert_outbound_states",
    "set_hvac_mode": f"{_DELEGATE}.set_hvac_mode",
    "set_temperature": f"{_CTRL}.set_temperature",
    "set_calibration_offset": f"{_CTRL}.set_calibration_offset",
    "set_valve": f"{_CTRL}.set_valve",
    "get_calibration_offset": f"{_CTRL}.get_calibration_offset",
    "override_set_hvac_mode": f"{_DELEGATE}.override_set_hvac_mode",
    "override_set_temperature": f"{_CTRL}.override_set_temperature",
}


@pytest.fixture(autouse=True)
def _no_helper_entity_is_disabled():
    """The entity registry marks none of the TRVs' helper entities disabled.

    The stand-in Home Assistant carries no registry of its own; an empty
    real one answers every helper lookup with "no entry", which the write
    path treats as enabled.
    """
    with patch(f"{_HELPERS}.er.async_get", return_value=make_entity_registry()):
        yield


def _close_coro(coro, **kwargs):
    """Close coroutine to avoid RuntimeWarning."""
    if inspect.iscoroutine(coro):
        coro.close()
    return Mock()


def _kernel_state_for(mock_self):
    """Kernel regions mirroring the mock's flag attributes (like production)."""
    state = running_kernel_state()
    parsed = _parse_mode(str(mock_self.bt_hvac_mode))
    if parsed is not None:
        state = replace(state, mode=ModeState(hvac_mode=parsed))
    if mock_self.window_open:
        state = replace(state, window=WindowState(phase=WindowPhase.OPEN))
    return state


def _make_mock_self(trv_state=None, trv_attrs=None, real_trvs=None, **kwargs):
    """Create a mock BetterThermostat instance with common defaults.

    Parameters
    ----------
    trv_state : str or None
        The state to return from hass.states.get(). If None, returns None.
    trv_attrs : dict or None
        Attributes for the mock TRV state object.
    real_trvs : dict or None
        The real_trvs dict. If None, a minimal default is created.
    **kwargs : dict
        Additional attributes to set on mock_self (e.g. window_open, call_for_heat).
    """
    if trv_state is not None:
        mock_state = Mock()
        mock_state.state = trv_state
        mock_state.attributes = trv_attrs or {}
    else:
        mock_state = None

    mock_hass = Mock()
    mock_hass.states.get.return_value = mock_state
    mock_hass.services = Mock()
    mock_hass.services.async_call = AsyncMock()

    mock_self = ThermostatStandIn()
    mock_self.window_sensor_entity_id = None
    mock_self.bt_target_temperature_step = None
    mock_self.attr_hvac_action = None
    mock_self.hass = mock_hass
    mock_self.device_name = "test_thermostat"
    mock_self._temperature_lock = asyncio.Lock()
    mock_self.calculate_heating_power = AsyncMock()
    mock_self.bt_hvac_mode = kwargs.pop("bt_hvac_mode", HVACMode.HEAT)
    mock_self.window_open = kwargs.pop("window_open", False)
    mock_self.call_for_heat = kwargs.pop("call_for_heat", True)
    mock_self.cooler_entity_id = kwargs.pop("cooler_entity_id", None)
    mock_self.preset_mode = kwargs.pop("preset_mode", None)
    mock_self.room_temperature = kwargs.pop("room_temperature", 20.0)
    mock_self.heat_target_temperature = kwargs.pop("heat_target_temperature", 22.0)
    mock_self.context = kwargs.pop("context", None)
    mock_self.ignore_states = kwargs.pop("ignore_states", False)
    mock_self.task_manager = Mock(create_task=Mock(side_effect=_close_coro))
    mock_self.clock = FakeClock()
    mock_self.flight_recorder = FlightRecorder()
    mock_self.control_queue_task = asyncio.Queue(maxsize=1)
    mock_self.startup_running = False
    mock_self.in_maintenance = False
    mock_self.degraded_mode = False
    mock_self.outdoor_sensor_entity_id = None
    mock_self.flow_sensor_entity_id = None
    mock_self.weather_entity_id = None
    mock_self.room_temperature_filtered = None
    mock_self.temperature_slope = None
    mock_self.cool_target_temperature = None
    mock_self.tolerance = kwargs.pop("tolerance", 0.0)
    mock_self.bt_min_temp = 5.0
    mock_self.bt_max_temp = 30.0

    if real_trvs is None:
        real_trvs = {"climate.trv1": _default_trv_config()}
    mock_self.real_trvs = real_trvs

    # Set any additional attributes
    for key, value in kwargs.items():
        setattr(mock_self, key, value)

    mock_self.kernel_state = _kernel_state_for(mock_self)

    return mock_self


def _default_trv_config(**overrides):
    """Return a default real_trvs entry (a Trv) for a single TRV."""
    return replace(
        trv_record(
            entity_id="climate.trv1",
            ignore_trv_states=False,
            hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
            min_temp=5.0,
            max_temp=30.0,
            commanded_setpoint=20.0,
            last_hvac_mode=HVACMode.HEAT,
            last_calibration=0.0,
            system_mode_received=False,
            target_temperature_received=False,
            calibration_received=False,
            hvac_mode=HVACMode.HEAT,
            advanced={
                "calibration_mode": CalibrationMode.NO_CALIBRATION,
                "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                "no_off_system_mode": False,
            },
        ),
        **overrides,
    )


def _with_valve_channel(trv):
    """Give ``trv`` a writable valve number entity to take valve positions."""
    trv.valve_position_entity = "number.trv1_valve_opening_degree"
    trv.valve_position_writable = True
    trv.adapter = SimpleNamespace(
        CAPABILITIES=stub_adapter.CAPABILITIES, set_valve=AsyncMock()
    )
    return trv


# ---------------------------------------------------------------------------
# Unavailable TRV path
# ---------------------------------------------------------------------------


class TestControlTrvUnavailablePath:
    """Test control_trv function when TRV is unavailable.

    When a TRV is unavailable, control_trv still calls convert_outbound_states
    and processes valve/temperature/mode changes, then sleeps 3s and returns True.
    """

    @pytest.mark.asyncio
    async def test_trv_none_returns_true(self):
        """Test that None TRV state enters unavailable path and returns True."""
        mock_self = _make_mock_self(trv_state=None)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            # Return None so the HVAC mode change condition short-circuits
            # (_new_hvac_mode is not None → False).  When _trv is None the
            # unavailable path cannot compare _trv.state without crashing.

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True
            assert mock_self.real_trvs["climate.trv1"].ignore_trv_states is False

    @pytest.mark.asyncio
    async def test_trv_unavailable_returns_true(self):
        """Test that unavailable TRV returns True (no retry)."""
        mock_self = _make_mock_self(trv_state=STATE_UNAVAILABLE)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True

    @pytest.mark.asyncio
    async def test_offline_trv_schedules_reachability_retry(self):
        """Skipping an offline TRV schedules the region's retry.

        Consumes the reachability region's retry_at: a follow-up
        control cycle is scheduled for the retry window.
        """
        mock_self = _make_mock_self(trv_state=STATE_UNAVAILABLE)
        mock_self.kernel_state = replace(
            mock_self.kernel_state,
            reachability={
                "climate.trv1": ReachabilityState(
                    offline_since=100.0, retry_count=0, retry_at=130.0
                )
            },
        )
        mock_self.real_trvs["climate.trv1"].reachability_retry_pending = False

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True
            trv = mock_self.real_trvs["climate.trv1"]
            assert trv.reachability_retry_pending is True
            assert mock_self.task_manager.create_task.called

    @pytest.mark.asyncio
    async def test_unavailable_trv_no_operations_called(self):
        """Unavailable TRV should return True immediately without calling any operations."""
        mock_self = _make_mock_self(trv_state=STATE_UNAVAILABLE)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            result = await control_trv(mock_self, "climate.trv1")

            assert result is True
            mock_convert.assert_not_called()
            mock_set_hvac.assert_not_called()
            mock_set_temperature.assert_not_called()
            mock_set_valve.assert_not_called()

    @pytest.mark.asyncio
    async def test_trv_unknown_returns_true(self):
        """Test that unknown TRV returns True (no retry)."""
        mock_self = _make_mock_self(trv_state=STATE_UNKNOWN)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True

    @pytest.mark.asyncio
    async def test_convert_outbound_states_fails_returns_true(self):
        """Unavailable TRV with convert error should return True (no retry)."""
        mock_self = _make_mock_self(trv_state=STATE_UNAVAILABLE)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = "ERROR"

            result = await control_trv(mock_self, "climate.trv1")

            # Expected: True (no retry for unavailable TRVs)
            assert result is True

    @pytest.mark.asyncio
    async def test_boost_mode_sets_max_temperature_unavailable(self):
        """Test that boost mode sets temperature to max_temp for unavailable TRV.

        In the unavailable path, boost mode sets _temperature to max_temp (30).
        Note: the unavailable path also computes a valve bal dict for boost,
        but the set_valve call is inside the DIRECT_VALVE_BASED elif branch
        which is skipped because the boost if-branch was already taken.
        """
        mock_self = _make_mock_self(
            trv_state=STATE_UNAVAILABLE,
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    advanced={
                        "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                        "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                        "no_off_system_mode": False,
                    }
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "local_temperature_calibration": 0.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True
            # Boost sets temperature to max_temp (30.0)
            mock_set_temperature.assert_called_once()
            args = mock_set_temperature.call_args[0]
            assert args[2] == 30.0

    @pytest.mark.asyncio
    async def test_boost_mode_sets_max_temperature(self):
        """Boost on a DIRECT_VALVE_BASED TRV sets temperature to max_temp."""
        mock_self = _make_mock_self(
            trv_state=STATE_UNAVAILABLE,
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    advanced={
                        "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                        "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                        "no_off_system_mode": False,
                    }
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            await control_trv(mock_self, "climate.trv1")

            # Should call set_temperature with max_temp (30.0)
            mock_set_temperature.assert_called_once()
            args = mock_set_temperature.call_args[0]
            assert args[2] == 30.0  # max_temp

    @pytest.mark.asyncio
    async def test_boost_mode_offset_does_not_override_temperature(self):
        """Boost on an offset-mode TRV keeps the calibrated setpoint, not max."""
        mock_self = _make_mock_self(
            trv_state=STATE_UNAVAILABLE,
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    advanced={
                        "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                        "calibration": CalibrationOutput.LOCAL_BASED,
                        "no_off_system_mode": False,
                    }
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "local_temperature_calibration": -1.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            await control_trv(mock_self, "climate.trv1")

            mock_set_temperature.assert_called_once()
            args = mock_set_temperature.call_args[0]
            assert args[2] == 22.0  # calibrated setpoint, not max_temp
            mock_set_valve.assert_not_called()

    @pytest.mark.asyncio
    async def test_ignore_trv_states_flag_set_and_reset(self):
        """Test that ignore_trv_states flag is set during processing and reset after."""
        mock_self = _make_mock_self(trv_state=STATE_UNAVAILABLE)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")

            # After completion, flag should be reset
            assert mock_self.real_trvs["climate.trv1"].ignore_trv_states is False


# ---------------------------------------------------------------------------
# Available TRV path
# ---------------------------------------------------------------------------


class TestControlTrvAvailablePath:
    """Test control_trv function when TRV is available.

    This tests the available TRV path (after the unavailable check).
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        (
            "integration",
            "reported_mode",
            "reported_setpoint",
            "mode_setpoint",
            "expect_write",
        ),
        [
            # Stale mode setpoint: force restore
            ("ramses_cc", HVACMode.OFF, 22.0, 5.0, True),
            # System HeatingOff: skip
            ("ramses_cc", HVACMode.OFF, 22.0, 22.0, False),
            # Setpoint mismatch: normal write
            ("ramses_cc", HVACMode.OFF, 20.0, 20.0, True),
            # Already HEAT: skip
            ("ramses_cc", HVACMode.HEAT, 22.0, 22.0, False),
            # Non-RAMSES: unchanged
            ("generic", HVACMode.OFF, 22.0, 22.0, False),
        ],
    )
    async def test_ramses_restores_heat_when_setpoint_already_matches(
        self, integration, reported_mode, reported_setpoint, mode_setpoint, expect_write
    ):
        """Only RAMSES OFF -> HEAT forces a write despite matching temperatures."""
        entity_id = "climate.trv1"
        mock_self = _make_mock_self(
            trv_state=reported_mode,
            trv_attrs={
                "temperature": reported_setpoint,
                "mode": {"setpoint": mode_setpoint},
                "config": {"min_temp": 5.0, "max_temp": 35.0},
            },
            call_for_heat=True,
            heat_target_temperature=22.0,
            real_trvs={
                entity_id: _default_trv_config(
                    integration=integration,
                    hvac_mode=reported_mode,
                    last_hvac_mode=reported_mode,
                )
            },
        )

        with (
            patch(
                _PATCHES["convert_outbound_states"],
                return_value={"temperature": 22.0, "system_mode": HVACMode.HEAT},
            ),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            # This test targets the control-path write/skip decision, not
            # RAMSES zone-bounds validation (covered by separate tests).
            patch(
                f"{_CTRL}.setpoint_on_device_grid",
                side_effect=lambda _bt, _entity_id, value: value,
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            assert await control_trv(mock_self, entity_id) is True

        if expect_write:
            mock_set_temperature.assert_awaited_once_with(mock_self, entity_id, 22.0)
        else:
            mock_set_temperature.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_ramses_restore_the_zone_does_not_take_extends_the_unapplied_run(
        self,
    ):
        """A zone whose mode stays at the OFF threshold has not taken the writes."""
        entity_id = "climate.trv1"
        mock_self = _make_mock_self(
            trv_state=HVACMode.OFF,
            trv_attrs={
                "temperature": 22.0,
                "mode": {"setpoint": 5.0},
                "config": {"min_temp": 5.0, "max_temp": 35.0},
            },
            call_for_heat=True,
            heat_target_temperature=22.0,
            real_trvs={
                entity_id: _default_trv_config(
                    integration="ramses_cc",
                    hvac_mode=HVACMode.OFF,
                    last_hvac_mode=HVACMode.OFF,
                )
            },
        )
        mock_self.real_trvs[entity_id].unapplied_setpoint_writes = 1

        with (
            patch(
                _PATCHES["convert_outbound_states"],
                return_value={"temperature": 22.0, "system_mode": HVACMode.HEAT},
            ),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                f"{_CTRL}.setpoint_on_device_grid",
                side_effect=lambda _bt, _entity_id, value: value,
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            assert await control_trv(mock_self, entity_id) is True

        mock_set_temperature.assert_awaited_once_with(mock_self, entity_id, 22.0)
        assert mock_self.real_trvs[entity_id].unapplied_setpoint_writes == 2

    @pytest.mark.asyncio
    async def test_available_trv_normal_operation(self):
        """Test normal operation with available TRV."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True

    @pytest.mark.asyncio
    async def test_calibration_reads_the_cycle_the_trv_is_driven_by(self):
        """The calibration runs while the thermostat names the cycle it drives.

        A group controller steps once per cycle it is named, so each TRV of
        a cycle must see that cycle and not the one before.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        cycle = compute_control_cycle(mock_self)
        seen = []

        def _convert(bt, entity_id, hvac_mode):
            seen.append(bt.dispatched_control_cycle)
            return {"temperature": 21.0, "system_mode": HVACMode.HEAT}

        with (
            patch(_PATCHES["convert_outbound_states"], side_effect=_convert),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1", cycle=cycle)

        assert len(seen) == 1
        assert seen[0] is cycle

    @pytest.mark.asyncio
    async def test_unsupported_heat_mode_writes_only_the_setpoint(self):
        """A device offering no heating mode keeps its mode and gets the setpoint.

        The full outbound conversion runs so the payload really is the one a
        wall thermostat with ``[auto, cool, off]`` produces for a heat demand.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.AUTO,
            trv_attrs={"temperature": 20.0},
            call_for_heat=True,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    hvac_modes=[HVACMode.AUTO, HVACMode.COOL, HVACMode.OFF],
                    hvac_mode=HVACMode.AUTO,
                    last_hvac_mode=HVACMode.AUTO,
                )
            },
        )

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ) as mock_override_mode,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_mode,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1")

            mock_override_mode.assert_not_awaited()
            mock_set_mode.assert_not_awaited()
            mock_set_temperature.assert_awaited_once_with(
                mock_self, "climate.trv1", 22.0
            )

    @pytest.mark.asyncio
    async def test_swapped_device_without_auto_still_gets_heat(self):
        """A swapped valve offering only off/heat is switched to heat.

        The full outbound conversion runs, so this is the payload a device
        sitting in OFF receives on a heat demand.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.OFF,
            trv_attrs={"temperature": 20.0},
            call_for_heat=True,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    hvac_modes=[HVACMode.OFF, HVACMode.HEAT],
                    hvac_mode=HVACMode.OFF,
                    last_hvac_mode=HVACMode.OFF,
                    advanced={
                        "calibration_mode": CalibrationMode.NO_CALIBRATION,
                        "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                        "no_off_system_mode": False,
                        "heat_auto_swapped": True,
                    },
                )
            },
        )

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_mode,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1")

            mock_set_mode.assert_awaited_once_with(
                mock_self, "climate.trv1", HVACMode.HEAT
            )
            mock_set_temperature.assert_awaited_once_with(
                mock_self, "climate.trv1", 22.0
            )

    @pytest.mark.asyncio
    async def test_set_hvac_mode_quirk_skips_generic_adapter(self):
        """A model quirk that handles the mode suppresses the adapter call.

        The mode counts as sent: the quirk's write is not a refusal.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.OFF,
            trv_attrs={"temperature": 20.0},
            call_for_heat=True,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    hvac_modes=[HVACMode.OFF, HVACMode.HEAT],
                    hvac_mode=HVACMode.OFF,
                    last_hvac_mode=HVACMode.OFF,
                )
            },
        )

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=True
            ) as mock_override_mode,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_mode,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1")

            mock_override_mode.assert_awaited_once_with(
                mock_self, "climate.trv1", HVACMode.HEAT
            )
            mock_set_mode.assert_not_awaited()
            trv = mock_self.real_trvs["climate.trv1"]
            assert trv.last_hvac_mode == HVACMode.HEAT
            assert trv.last_hvac_mode_sent == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_set_temperature_quirk_skips_generic_adapter(self):
        """A model quirk that handles the write suppresses the adapter call."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=True
            ) as mock_override,
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")

            mock_override.assert_awaited_once_with(mock_self, "climate.trv1", 21.0)
            mock_set_temperature.assert_not_called()

    @pytest.mark.asyncio
    async def test_skip_guard_matches_across_float_rounding_grids(self):
        """An already-applied setpoint is not re-sent despite grid mismatch.

        The outbound value comes from the device step grid
        (round_by_step(20.7, 0.1) == 20.700000000000003), while the TRV
        state reads back 20.7 through the 0.01 grid. The tolerance-based
        skip guard must recognize the match and suppress the write.
        """
        from custom_components.better_thermostat.utils.helpers import round_by_step

        outbound = round_by_step(20.7, 0.1)
        assert outbound != 20.7  # the grids genuinely diverge

        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.7}
        )
        mock_self.real_trvs["climate.trv1"].target_temp_step = 0.1

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ) as mock_override,
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": outbound,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")

            mock_override.assert_not_called()
            mock_set_temperature.assert_not_called()

    @pytest.mark.asyncio
    async def test_set_temperature_falls_back_to_generic_adapter(self):
        """Without a model quirk, the generic adapter performs the write."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ) as mock_override,
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")

            mock_override.assert_awaited_once_with(mock_self, "climate.trv1", 21.0)
            mock_set_temperature.assert_awaited_once_with(
                mock_self, "climate.trv1", 21.0
            )

    @pytest.mark.asyncio
    async def test_available_trv_convert_fails_returns_false(self):
        """Test that convert failure returns False for available TRV.

        The failing worker must not back off under the TRV lock: every
        other TRV of the cycle contends for it, so a sleep taken here
        stalls the whole cycle on the one device that failed.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )

        lock_held_during_sleep = []

        async def record_lock_state(*args, **kwargs):
            lock_held_during_sleep.append(mock_self._temperature_lock.locked())

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch("asyncio.sleep", new=AsyncMock(side_effect=record_lock_state)),
        ):
            mock_convert.return_value = "ERROR"

            result = await control_trv(mock_self, "climate.trv1")

            assert result is False
            # No sleep on this path ran while holding the lock.
            assert not any(lock_held_during_sleep)

    @pytest.mark.asyncio
    async def test_boost_mode_sets_valve_in_available_path(self):
        """Boost mode should set valve to 100% for available TRVs with direct valve control."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        }
                    )
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_valve.return_value = True

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True
            mock_set_valve.assert_called_once()
            args = mock_set_valve.call_args[0]
            assert args[2] == 100

    @pytest.mark.asyncio
    async def test_grouped_trv_calibration_fix(self):
        """Test grouped TRV calibration fix.

        When get_calibration_offset matches the target calibration and
        calibration_received is False, it should be reset to True.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs={
                "climate.trv1": _default_trv_config(
                    last_calibration=2.0,
                    calibration_received=False,  # Stuck at False
                    advanced={
                        "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                        "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                        "no_off_system_mode": False,
                    },
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "local_temperature_calibration": 2.0,
                "system_mode": HVACMode.HEAT,
            }
            # Current calibration already matches target
            mock_get_offset.return_value = 2.0

            result = await control_trv(mock_self, "climate.trv1")

            # The fix should reset calibration_received to True
            assert mock_self.real_trvs["climate.trv1"].calibration_received is True
            assert result is True

    @pytest.mark.asyncio
    async def test_get_calibration_offset_none_returns_true(self):
        """Test that get_calibration_offset returning None logs error and returns True."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs={
                "climate.trv1": _default_trv_config(
                    calibration_received=True,
                    advanced={
                        "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                        "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                        "no_off_system_mode": False,
                    },
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "local_temperature_calibration": 2.0,
                "system_mode": HVACMode.HEAT,
            }
            # Fatal error: get_calibration_offset returns None
            mock_get_offset.return_value = None

            result = await control_trv(mock_self, "climate.trv1")

            # Should return True (no retry) on fatal error
            assert result is True

    @pytest.mark.asyncio
    async def test_call_for_heat_false_forces_off_mode(self):
        """Test that call_for_heat=False forces HVAC mode to OFF."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            call_for_heat=False,
            real_trvs={"climate.trv1": _default_trv_config()},
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ) as mock_override,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_hvac.return_value = None
            mock_override.return_value = False

            await control_trv(mock_self, "climate.trv1")

            # call_for_heat=False should force mode to OFF
            mock_set_hvac.assert_called_once()
            args = mock_set_hvac.call_args[0]
            assert args[2] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_check_system_mode_task_created(self):
        """Test that check_system_mode task is created when system_mode_received is True."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.OFF,  # Different from target (HEAT)
            trv_attrs={"temperature": 20.0},
            real_trvs={
                "climate.trv1": _default_trv_config(
                    last_hvac_mode=HVACMode.OFF,
                    system_mode_received=True,  # Should trigger task creation
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ) as mock_override,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_hvac.return_value = None
            mock_override.return_value = False

            await control_trv(mock_self, "climate.trv1")

            # Task should be created for check_system_mode
            mock_self.task_manager.create_task.assert_called()

    @pytest.mark.asyncio
    async def test_a_refused_mode_is_not_taken_as_the_device_mode(self):
        """A refused mode is retried, and the device keeps the mode it reports.

        The mode last commanded is what the end-of-cycle refresh caches and
        what the inbound handler compares a report against. A refused
        command recorded there would read the device's next plain report as
        a press back to its old mode and undo the user's choice.
        """
        trv = _default_trv_config(
            last_hvac_mode=HVACMode.OFF, system_mode_received=True
        )
        mock_self = _make_mock_self(
            trv_state=HVACMode.OFF,
            trv_attrs={"temperature": 20.0},
            real_trvs={"climate.trv1": trv},
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_hvac_mode"], autospec=True, return_value=False
            ) as mock_set_hvac,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")
            mock_self.clock.advance(MIN_WRITE_INTERVAL_S)
            await control_trv(mock_self, "climate.trv1")

        assert [c.args[2] for c in mock_set_hvac.await_args_list] == [
            HVACMode.HEAT,
            HVACMode.HEAT,
        ]
        assert trv.last_hvac_mode == HVACMode.OFF
        assert trv.system_mode_received is True
        assert not any(
            call.kwargs.get("name") == "bt_check_system_mode_climate.trv1"
            for call in mock_self.task_manager.create_task.call_args_list
        )

    @pytest.mark.asyncio
    async def test_a_refused_mode_on_a_trv_reading_unknown_keeps_the_old_command(self):
        """A driven Spirit reads ``unknown``; that is no mode it holds.

        The device is operated while its entity reads ``unknown``, so the
        cycle writes its mode. A refusal there leaves the mode last commanded
        where it was rather than recording ``unknown`` as one.
        """
        trv = _default_trv_config(
            model="Spirit",
            model_quirks=ZWA021,
            last_hvac_mode=HVACMode.HEAT,
            system_mode_received=True,
            advanced={
                "calibration_mode": CalibrationMode.NO_CALIBRATION,
                "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                "no_off_system_mode": False,
            },
        )
        mock_self = _make_mock_self(
            trv_state=STATE_UNKNOWN,
            trv_attrs={"temperature": 21.0, "hvac_modes": ["heat", "off"]},
            real_trvs={"climate.trv1": trv},
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["set_hvac_mode"], autospec=True, return_value=False
            ) as mock_set_hvac,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "system_mode": HVACMode.HEAT,
                "temperature": 21.0,
            }

            await control_trv(mock_self, "climate.trv1")

        mock_set_hvac.assert_awaited_once()
        assert trv.last_hvac_mode == HVACMode.HEAT

    @pytest.mark.asyncio
    async def test_dropout_after_valve_write_sends_no_hvac_mode(self):
        """A TRV that drops offline during the cycle gets no mode write.

        The mode is re-read once the valve write has awaited. An
        ``unavailable`` reading is not a reported mode: taken as one it
        makes the unchanged intent look like a change, so BT addresses a
        device that cannot answer and books the write as settled.
        """
        offline_state = Mock()
        offline_state.state = STATE_UNAVAILABLE
        offline_state.attributes = dict[str, object]()

        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        system_mode_received=True,
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        },
                    )
                )
            },
        )
        # A valve balance gives the cycle a write to await on.
        mock_self.real_trvs["climate.trv1"].calibration_balance = {
            "apply_valve": True,
            "valve_percent": 80,
        }

        live_state = mock_self.hass.states.get("climate.trv1")
        mock_self.hass.states.get = Mock(side_effect=lambda *a, **k: live_state)

        async def drop_trv_offline(*args, **kwargs):
            nonlocal live_state
            live_state = offline_state
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"], autospec=True, side_effect=drop_trv_offline
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ) as mock_override_hvac,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

        assert result is True
        mock_set_valve.assert_awaited_once()
        # The intent still matches the last mode the TRV reported.
        mock_override_hvac.assert_not_called()
        mock_set_hvac.assert_not_called()
        assert mock_self.real_trvs["climate.trv1"].system_mode_received is True

    @pytest.mark.asyncio
    async def test_a_mis_cased_controller_mode_still_writes_its_valve(self):
        """The valve write reads the mode the way the calibration does.

        The calibration matches ``MPC_Calibration`` as MPC and computes the
        valve balance for it, so the cycle writes that balance to the valve.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        system_mode_received=True,
                        advanced={
                            "calibration_mode": "MPC_Calibration",
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        },
                    )
                )
            },
        )
        mock_self.real_trvs["climate.trv1"].calibration_balance = {
            "apply_valve": True,
            "valve_percent": 80,
        }

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")

        mock_set_valve.assert_awaited_once()
        assert mock_set_valve.call_args[0][2] == 80

    @pytest.mark.asyncio
    async def test_lock_usage(self):
        """Test that _temperature_lock is acquired during TRV control.

        The lock prevents race conditions when multiple TRVs are controlled
        in parallel by control_queue's asyncio.gather().
        """
        lock = asyncio.Lock()
        lock_acquire_mock = AsyncMock(wraps=lock.acquire)
        lock.acquire = lock_acquire_mock

        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        mock_self._temperature_lock = lock

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            await control_trv(mock_self, "climate.trv1")

            # Lock should have been acquired
            lock_acquire_mock.assert_awaited()

    @pytest.mark.asyncio
    async def test_window_open_sets_mode_to_off(self):
        """Test that window open sets HVAC mode to OFF."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            window_open=True,
            real_trvs={"climate.trv1": _default_trv_config()},
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ) as mock_override,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_hvac.return_value = None
            mock_override.return_value = False

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True
            # set_hvac_mode should be called with OFF
            mock_set_hvac.assert_called_once()
            assert mock_set_hvac.call_args[0][2] == HVACMode.OFF

    @pytest.mark.asyncio
    async def test_no_off_mode_sends_min_temperature_when_off_requested(self):
        """Test that TRV without OFF mode sends min_temp when OFF is requested."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            call_for_heat=False,  # No heat needed -> OFF
            real_trvs={
                "climate.trv1": _default_trv_config(
                    hvac_modes=[HVACMode.HEAT]  # No OFF mode!
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            await control_trv(mock_self, "climate.trv1")

            # Should set temperature to min_temp (5.0) because OFF is not available
            mock_set_temperature.assert_called_once()
            args = mock_set_temperature.call_args[0]
            assert args[2] == 5.0  # min_temp
            mock_set_hvac.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_off_offered_in_the_device_spelling_switches_the_device_off(self):
        """A list naming its modes ``HVACMode.OFF`` still offers OFF.

        The cached list holds the device's own spelling, so the min_temp
        substitution must not fire for a device that does offer OFF.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            call_for_heat=False,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    hvac_modes=["HVACMode.OFF", "HVACMode.HEAT"]
                )
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            await control_trv(mock_self, "climate.trv1")

            mock_set_hvac.assert_awaited_once()
            assert mock_set_hvac.await_args is not None
            assert mock_set_hvac.await_args[0][2] == HVACMode.OFF
            for call in mock_set_temperature.call_args_list:
                assert call[0][2] != 5.0

    @pytest.mark.asyncio
    async def test_no_off_in_the_device_spelling_still_sends_min_temperature(self):
        """A device genuinely without OFF keeps taking the min_temp path."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            call_for_heat=False,
            real_trvs={
                "climate.trv1": _default_trv_config(hvac_modes=["HVACMode.HEAT"])
            },
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            await control_trv(mock_self, "climate.trv1")

            mock_set_temperature.assert_called_once()
            assert mock_set_temperature.call_args[0][2] == 5.0
            mock_set_hvac.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_none_hvac_modes_does_not_crash(self):
        """A TRV reporting no hvac_modes (None) must not crash control_trv.

        ``Trv.hvac_modes`` defaults to None and stays None when a TRV exposes
        no ``hvac_modes`` attribute. The membership check for HVACMode.OFF must
        tolerate that instead of raising TypeError; a None list is treated as
        "no OFF mode available", so an OFF request falls back to min_temp.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            call_for_heat=False,  # No heat needed -> OFF
            real_trvs={"climate.trv1": _default_trv_config(hvac_modes=None)},
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            mock_set_temperature.return_value = None

            await control_trv(mock_self, "climate.trv1")

            # None hvac_modes -> treated as no OFF mode -> min_temp (5.0) sent.
            mock_set_temperature.assert_called_once()
            assert mock_set_temperature.call_args[0][2] == 5.0
            mock_set_hvac.assert_not_awaited()


class TestControlTrvIgnoreFlagReset:
    """The ignore_trv_states flag never survives control_trv.

    While the flag is True, TRV-side user setpoint changes are dropped, so
    every exit path (return, exception, cancellation) must reset it.
    """

    @pytest.mark.asyncio
    async def test_adapter_exception_resets_ignore_trv_states(self):
        """A failing adapter write propagates but still resets the flag."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=RuntimeError("adapter failure"),
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }

            with pytest.raises(RuntimeError, match="adapter failure"):
                await control_trv(mock_self, "climate.trv1")

        assert mock_self.real_trvs["climate.trv1"].ignore_trv_states is False

    @pytest.mark.asyncio
    async def test_cancellation_resets_ignore_trv_states(self):
        """Cancelling control_trv mid-write resets the flag."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        entered_write = asyncio.Event()
        release_write = asyncio.Event()

        async def _blocking_set_temperature(*args, **kwargs):
            entered_write.set()
            await release_write.wait()

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=_blocking_set_temperature,
            ),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }

            task = asyncio.create_task(control_trv(mock_self, "climate.trv1"))
            await asyncio.wait_for(entered_write.wait(), timeout=5)
            assert mock_self.real_trvs["climate.trv1"].ignore_trv_states is True

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.ignore_trv_states is False

    @pytest.mark.asyncio
    async def test_cancel_while_waiting_for_lock_keeps_holder_flag(self):
        """Cancelling a caller queued on the lock leaves the holder's flag alone.

        Only the invocation that set ignore_trv_states may clear it. A second
        invocation cancelled while still waiting for _temperature_lock never set the
        flag, so its cleanup must not clear it for the concurrent holder that
        is mid-write.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        entered_write = asyncio.Event()
        release_write = asyncio.Event()

        async def _blocking_set_temperature(*args, **kwargs):
            entered_write.set()
            await release_write.wait()

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=_blocking_set_temperature,
            ),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }

            holder = asyncio.create_task(control_trv(mock_self, "climate.trv1"))
            await asyncio.wait_for(entered_write.wait(), timeout=5)
            trv = mock_self.real_trvs["climate.trv1"]
            assert trv.ignore_trv_states is True

            waiter = asyncio.create_task(control_trv(mock_self, "climate.trv1"))
            # Let the waiter run until it suspends on the held lock.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter

            # The holder is still mid-write; its suppression flag must survive.
            assert mock_self.real_trvs["climate.trv1"].ignore_trv_states is True

            holder.cancel()
            with pytest.raises(asyncio.CancelledError):
                await holder

        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.ignore_trv_states is False


# ---------------------------------------------------------------------------
# Boost mode with safety override (from test_boost_mode.py)
# ---------------------------------------------------------------------------


class TestOffIntentClosesTheValve:
    """An OFF intent closes the valve, during boost and on HOLD alike.

    Boost forces the valve open, but an open window or a missing call for
    heat turns the TRV off; the OFF intent outranks boost, so the valve
    gets one 0% write and never the boost opening.
    """

    @pytest.mark.asyncio
    async def test_window_open_closes_valve_during_boost(self):
        """An open window during boost writes 0% to the valve, and nothing else."""
        mock_state = Mock()
        mock_state.state = HVACMode.HEAT
        mock_state.attributes = {"temperature": 20.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.window_sensor_entity_id = None
        mock_self.bt_target_temperature_step = None
        mock_self.attr_hvac_action = None
        mock_self.hass = mock_hass
        mock_self.device_name = "test_thermostat"
        mock_self._temperature_lock = asyncio.Lock()
        mock_self.preset_mode = PRESET_BOOST
        mock_self.room_temperature = 18.0
        mock_self.heat_target_temperature = 22.0
        mock_self.bt_hvac_mode = HVACMode.HEAT
        mock_self.window_open = True  # Window is OPEN
        mock_self.call_for_heat = True
        mock_self.cooler_entity_id = None
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.task_manager = Mock()
        mock_self.task_manager.create_task = Mock(side_effect=_close_coro)
        mock_self.clock = FakeClock()
        mock_self.flight_recorder = FlightRecorder()
        mock_self.startup_running = False
        mock_self.in_maintenance = False
        mock_self.degraded_mode = False
        mock_self.ignore_states = False
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.room_temperature_filtered = None
        mock_self.temperature_slope = None
        mock_self.cool_target_temperature = None
        mock_self.tolerance = 0.0
        mock_self.bt_min_temp = 5.0
        mock_self.bt_max_temp = 30.0

        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                ignore_trv_states=False,
                max_temp=30.0,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                model_quirks=Mock(
                    override_set_hvac_mode=AsyncMock(return_value=False),
                    override_set_valve=AsyncMock(return_value=True),
                ),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                    "no_off_system_mode": False,
                },
                system_mode_received=True,
                target_temperature_received=False,
                calibration_received=False,
                last_hvac_mode=HVACMode.HEAT,
            )
        }

        mock_self.kernel_state = _kernel_state_for(mock_self)

        set_valve_calls = []

        async def track_set_valve(*args, **kwargs):
            set_valve_calls.append(args)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_valve"], autospec=True, side_effect=track_set_valve),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True

            assert [call[2] for call in set_valve_calls] == [0]

    @pytest.mark.asyncio
    async def test_boost_does_not_override_hold(self):
        """The HOLD rung outranks boost.

        During a total sensor outage no valve write happens, boost
        preset or not. The setpoint channel locks the raw user target
        (passthrough through the safety hull) instead.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _default_trv_config(
                    advanced={
                        "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                        "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                        "no_off_system_mode": False,
                    }
                )
            },
        )
        mock_self.kernel_state = replace(
            mock_self.kernel_state, control_mode=ControlModeState(mode=ControlMode.HOLD)
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            result = await control_trv(mock_self, "climate.trv1")

        assert result is True
        mock_set_valve.assert_not_called()
        # The raw target is locked on the device (22.0, not boost max).
        mock_set_temperature.assert_called_once()
        assert mock_set_temperature.call_args[0][2] == 22.0

    @pytest.mark.asyncio
    async def test_hold_still_closes_the_valve_when_switched_off(self):
        """HOLD writes no calibrated valve percentage, but it does close the valve.

        Without a usable temperature no controller runs, so the valve would
        stay at its last opening while the thermostat is off.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            bt_hvac_mode=HVACMode.OFF,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_V2_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        }
                    )
                )
            },
        )
        mock_self.real_trvs["climate.trv1"].last_valve_percent = 100
        mock_self.kernel_state = replace(
            mock_self.kernel_state, control_mode=ControlModeState(mode=ControlMode.HOLD)
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.OFF,
            }
            result = await control_trv(mock_self, "climate.trv1")

        assert result is True
        assert [call.args[2] for call in mock_set_valve.call_args_list] == [0]

    @pytest.mark.asyncio
    async def test_boost_safety_reset_stamps_the_valve_budget(self):
        """The 0% close occupies the valve budget slot.

        It bypasses the budget gate (closing is the safe direction) but
        stamps the slot like every other valve write.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            window_open=True,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        }
                    )
                )
            },
        )
        # A valve write 10 s ago keeps the budget closed; only the close,
        # which bypasses it, may run.
        mock_self.real_trvs["climate.trv1"].last_write_monotonic["valve"] = 0.0
        mock_self.clock.advance(10.0)

        set_valve_calls = []

        async def track_set_valve(*args, **kwargs):
            set_valve_calls.append(args)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_valve"], autospec=True, side_effect=track_set_valve),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            result = await control_trv(mock_self, "climate.trv1")

        assert result is True
        assert [call[2] for call in set_valve_calls] == [0]
        assert mock_self.real_trvs["climate.trv1"].last_write_monotonic["valve"] == 10.0

    @pytest.mark.asyncio
    async def test_failed_safety_reset_schedules_a_retry_cycle(self):
        """A failed 0% close is re-requested like any other write.

        The budget slot is already stamped when the delegate reports
        failure, so without a follow-up cycle the valve stays at 100%
        with HVAC OFF until some unrelated event triggers control.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            window_open=True,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        }
                    )
                )
            },
        )

        captured: list[tuple[Coroutine[object, object, object], str | None]] = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: captured.append((coro, name)) or Mock()
        )

        set_valve_calls = []

        async def failing_set_valve(*args, **kwargs):
            set_valve_calls.append(args)
            # The 0% close fails.
            return args[2] != 0

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_valve"], autospec=True, side_effect=failing_set_valve),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            result = await control_trv(mock_self, "climate.trv1")

        assert result is True
        assert [call[2] for call in set_valve_calls] == [0]

        retries = [
            (coro, name) for coro, name in captured if "budget_retry" in (name or "")
        ]
        assert len(retries) == 1
        assert mock_self.real_trvs["climate.trv1"].budget_retry_pending is True

        coro, _name = retries[0]
        with patch("asyncio.sleep", new=AsyncMock()):
            await coro
        assert mock_self.control_queue_task.get_nowait() is mock_self
        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.budget_retry_pending is False

        # Close any other captured coroutines to avoid RuntimeWarning.
        for coro, name in captured:
            if "budget_retry" not in (name or ""):
                coro.close()

    @pytest.mark.asyncio
    async def test_failed_safety_reset_retries_at_the_normal_pace_on_homematicip(self):
        """A failed 0% close is retried after the normal spacing.

        The close bypasses the budget, so its retry must not wait out the
        HomematicIP head's longer interval with the valve still open.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            window_open=True,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                            CONF_HOMEMATICIP: True,
                        }
                    )
                )
            },
        )
        mock_self.last_user_change_monotonic = None

        captured = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: captured.append((coro, name)) or Mock()
        )

        async def failing_set_valve(*args, **kwargs):
            # The 0% close fails.
            return args[2] != 0

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_valve"], autospec=True, side_effect=failing_set_valve),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        delays = []

        async def _sleep(_hass, seconds):
            delays.append(seconds)

        for coro, name in captured:
            if "budget_retry" in (name or ""):
                with patch(
                    f"{_CTRL}.wait_for_ha_timer", new=AsyncMock(side_effect=_sleep)
                ):
                    await coro
            else:
                coro.close()
        assert delays == [pytest.approx(MIN_WRITE_INTERVAL_S)]

    def _refusing_valve_room(
        self, *, window_open=False, call_for_heat=True, bt_hvac_mode=HVACMode.HEAT
    ):
        """A direct-valve room whose TRV refuses valve writes until told otherwise."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            room_temperature=18.0,
            heat_target_temperature=22.0,
            window_open=window_open,
            call_for_heat=call_for_heat,
            bt_hvac_mode=bt_hvac_mode,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        }
                    )
                )
            },
        )
        mock_self.last_user_change_monotonic = None
        return mock_self, mock_self.real_trvs["climate.trv1"]

    async def _valve_cycle(self, mock_self, valve, percent):
        """Run one control cycle commanding ``percent``; return the retry delays.

        ``valve`` is the fake valve write; it records each attempt.
        """
        captured: list[tuple[Coroutine[object, object, object], str | None]] = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: captured.append((coro, name)) or Mock()
        )
        mock_self.real_trvs["climate.trv1"].budget_retry = None
        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                f"{_CTRL}._get_valve_control",
                return_value=({"valve_percent": percent}, "test"),
            ),
            patch(_PATCHES["set_valve"], autospec=True, side_effect=valve),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")
        delays: list[float] = []

        async def _sleep(_hass, seconds):
            delays.append(seconds)

        for coro, name in captured:
            if "budget_retry" in (name or ""):
                with patch(
                    f"{_CTRL}.wait_for_ha_timer", new=AsyncMock(side_effect=_sleep)
                ):
                    await coro
            else:
                coro.close()
        return delays

    @pytest.mark.asyncio
    @pytest.mark.parametrize("percent", [0, 40], ids=["close", "opening"])
    async def test_refused_valve_writes_back_off_until_the_device_takes_one(
        self, percent
    ):
        """Each refused valve write waits twice as long as the one before.

        A cycle inside the wait writes nothing and queues its retry for when
        the wait ends. The first write the device takes ends the run, and the
        next refusal starts a new one at the normal write interval.
        """
        mock_self, trv = self._refusing_valve_room()
        refusing = True
        writes: list[float] = []

        async def valve(*args, **kwargs):
            writes.append(mock_self.clock.monotonic())
            return not refusing

        retry_delays = [await self._valve_cycle(mock_self, valve, percent)]
        for _ in range(5):
            mock_self.clock.advance(retry_delays[-1][0])
            retry_delays.append(await self._valve_cycle(mock_self, valve, percent))
        assert retry_delays == [
            [pytest.approx(30.0)],
            [pytest.approx(60.0)],
            [pytest.approx(120.0)],
            [pytest.approx(240.0)],
            [pytest.approx(300.0)],
            [pytest.approx(300.0)],
        ]
        assert len(writes) == 6

        mock_self.clock.advance(100.0)
        assert await self._valve_cycle(mock_self, valve, percent) == [
            pytest.approx(200.0)
        ]
        assert len(writes) == 6

        refusing = False
        mock_self.clock.advance(200.0)
        await self._valve_cycle(mock_self, valve, percent)
        assert len(writes) == 7
        assert trv.refused_valve_writes == 0

        refusing = True
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
        assert await self._valve_cycle(mock_self, valve, 70) == [pytest.approx(30.0)]
        assert len(writes) == 8

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "room",
        [{"window_open": True}, {"bt_hvac_mode": HVACMode.OFF}],
        ids=["open_window", "room_off"],
    )
    async def test_a_refused_safety_close_is_repeated_at_the_normal_pace(self, room):
        """The close of an open window or of a room switched off keeps its wait.

        The head would otherwise stay open for minutes into an open window or
        in a room the user switched off.
        """
        mock_self, _trv = self._refusing_valve_room(**room)

        async def valve(*args, **kwargs):
            return False

        retry_delays = [await self._valve_cycle(mock_self, valve, 0)]
        for _ in range(3):
            mock_self.clock.advance(retry_delays[-1][0])
            retry_delays.append(await self._valve_cycle(mock_self, valve, 0))
        assert retry_delays == [[pytest.approx(MIN_WRITE_INTERVAL_S)]] * 4

    @pytest.mark.asyncio
    async def test_a_refused_close_for_no_heat_demand_backs_off(self):
        """A close because nothing calls for heat is no safety close.

        It backs off like any other refused valve write.
        """
        mock_self, _trv = self._refusing_valve_room(call_for_heat=False)

        async def valve(*args, **kwargs):
            return False

        retry_delays = [await self._valve_cycle(mock_self, valve, 0)]
        for _ in range(2):
            mock_self.clock.advance(retry_delays[-1][0])
            retry_delays.append(await self._valve_cycle(mock_self, valve, 0))
        assert retry_delays == [
            [pytest.approx(30.0)],
            [pytest.approx(60.0)],
            [pytest.approx(120.0)],
        ]

    @pytest.mark.asyncio
    async def test_a_user_change_is_not_held_by_a_refusal_run(self):
        """A valve write after a user change waits only the normal write budget."""
        mock_self, _trv = self._refusing_valve_room()
        writes: list[float] = []

        async def valve(*args, **kwargs):
            writes.append(mock_self.clock.monotonic())
            return False

        for _ in range(2):
            await self._valve_cycle(mock_self, valve, 40)
            mock_self.clock.advance(MIN_WRITE_INTERVAL_S * 4)
        assert await self._valve_cycle(mock_self, valve, 40) == [
            pytest.approx(MIN_WRITE_INTERVAL_S * 4)
        ]
        assert len(writes) == 3
        mock_self.clock.advance(1.0)
        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S)
        await self._valve_cycle(mock_self, valve, 60)
        assert len(writes) == 4

    @pytest.mark.asyncio
    async def test_no_heat_call_closes_valve_during_boost(self):
        """A missing call for heat during boost writes 0% to the valve, and nothing else."""
        mock_state = Mock()
        mock_state.state = HVACMode.HEAT
        mock_state.attributes = {"temperature": 20.0}

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.window_sensor_entity_id = None
        mock_self.bt_target_temperature_step = None
        mock_self.attr_hvac_action = None
        mock_self.hass = mock_hass
        mock_self.device_name = "test_thermostat"
        mock_self._temperature_lock = asyncio.Lock()
        mock_self.preset_mode = PRESET_BOOST
        mock_self.room_temperature = 18.0
        mock_self.heat_target_temperature = 22.0
        mock_self.bt_hvac_mode = HVACMode.HEAT
        mock_self.window_open = False
        mock_self.call_for_heat = False  # No heat call
        mock_self.cooler_entity_id = None
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.task_manager = Mock()
        mock_self.task_manager.create_task = Mock(side_effect=_close_coro)
        mock_self.clock = FakeClock()
        mock_self.flight_recorder = FlightRecorder()
        mock_self.startup_running = False
        mock_self.in_maintenance = False
        mock_self.degraded_mode = False
        mock_self.ignore_states = False
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.room_temperature_filtered = None
        mock_self.temperature_slope = None
        mock_self.cool_target_temperature = None
        mock_self.tolerance = 0.0
        mock_self.bt_min_temp = 5.0
        mock_self.bt_max_temp = 30.0

        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                ignore_trv_states=False,
                max_temp=30.0,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                model_quirks=Mock(
                    override_set_hvac_mode=AsyncMock(return_value=False),
                    override_set_valve=AsyncMock(return_value=True),
                ),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                    "no_off_system_mode": False,
                },
                system_mode_received=True,
                target_temperature_received=False,
                calibration_received=False,
                last_hvac_mode=HVACMode.HEAT,
            )
        }

        mock_self.kernel_state = _kernel_state_for(mock_self)

        set_valve_calls = []

        async def track_set_valve(*args, **kwargs):
            set_valve_calls.append(args)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_valve"], autospec=True, side_effect=track_set_valve),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True

            assert [call[2] for call in set_valve_calls] == [0]


class TestValveWriteResult:
    """The valve channel acts on what the delegate answers.

    A write the delegate refused still stamped the budget slot, so the
    next cycle has to be requested explicitly. Without it the valve keeps
    the position the device never took until an unrelated event triggers
    control.
    """

    @staticmethod
    def _boost_valve_self():
        """Mock BetterThermostat whose boost drives a 100 % valve write."""
        return _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            preset_mode=PRESET_BOOST,
            room_temperature=18.0,
            heat_target_temperature=22.0,
            real_trvs={
                "climate.trv1": _with_valve_channel(
                    _default_trv_config(
                        advanced={
                            "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
                            "no_off_system_mode": False,
                        }
                    )
                )
            },
        )

    @staticmethod
    async def _run_cycle(mock_self, valve_result, write=None):
        """Run one control cycle with the delegate answering ``valve_result``.

        ``write``, when given, stands in for the delegate's answer and is
        what the valve write runs through.

        Returns the valve mock and the names of the tasks the cycle
        created.
        """
        captured = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: captured.append((coro, name)) or Mock()
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"],
                autospec=True,
                return_value=valve_result,
                side_effect=write,
            ) as mock_set_valve,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        for coro, _name in captured:
            coro.close()
        return mock_set_valve, [name for _coro, name in captured]

    @pytest.mark.asyncio
    async def test_a_refused_valve_write_schedules_a_retry_cycle(self):
        """A delegate answering False leaves a follow-up cycle queued."""
        mock_self = self._boost_valve_self()

        mock_set_valve, task_names = await self._run_cycle(mock_self, False)

        assert mock_set_valve.call_args[0][2] == 100
        assert "bt_budget_retry_climate.trv1" in task_names
        assert mock_self.real_trvs["climate.trv1"].budget_retry_pending is True

    @pytest.mark.asyncio
    async def test_an_accepted_valve_write_schedules_nothing(self):
        """A delegate answering True needs no catch-up cycle."""
        mock_self = self._boost_valve_self()

        mock_set_valve, task_names = await self._run_cycle(mock_self, True)

        assert mock_set_valve.call_args[0][2] == 100
        assert "bt_budget_retry_climate.trv1" not in task_names
        assert mock_self.real_trvs["climate.trv1"].budget_retry_pending is False

    @pytest.mark.asyncio
    async def test_a_disabled_valve_entity_is_not_pursued_until_enabled(self):
        """A valve entity disabled in Home Assistant is no valve channel.

        Disabling lasts until the user acts, so it is not a failed write:
        the cycle neither writes the position nor queues a catch-up cycle
        for it, however many cycles run. Once the entity is enabled again,
        the next cycle writes the position.
        """
        mock_self = self._boost_valve_self()
        valve = "number.trv1_valve_opening_degree"
        mock_self.real_trvs["climate.trv1"].valve_position_entity = valve
        mock_self.real_trvs["climate.trv1"].valve_position_writable = True
        disabled = make_entity_registry(
            make_registry_entry(valve, disabled_by=er.RegistryEntryDisabler.USER)
        )
        enabled = make_entity_registry(make_registry_entry(valve))

        with patch(f"{_HELPERS}.er.async_get", return_value=disabled):
            for _ in range(3):
                # Each cycle finds every write slot open, so a catch-up
                # cycle could only be asked for on the valve's behalf.
                mock_self.clock.advance(SETPOINT_RETRY_BACKOFF_MAX_S + 1)
                mock_set_valve, task_names = await self._run_cycle(mock_self, False)
                mock_set_valve.assert_not_called()
                assert "bt_budget_retry_climate.trv1" not in task_names
        assert mock_self.real_trvs["climate.trv1"].budget_retry_pending is False

        with patch(f"{_HELPERS}.er.async_get", return_value=enabled):
            mock_set_valve, _ = await self._run_cycle(mock_self, True)
        assert mock_set_valve.call_args[0][2] == 100

    @pytest.mark.asyncio
    async def test_a_quirk_still_writes_the_valve_past_a_disabled_entity(self):
        """A model quirk with its own valve write keeps the valve in reach.

        Such a quirk writes through its own channel, not the adopted valve
        entity, so disabling that entity leaves the valve position pursued
        and the quirk takes it.
        """
        mock_self = self._boost_valve_self()
        trv = mock_self.real_trvs["climate.trv1"]
        valve = "number.trv1_valve_opening_degree"
        trv.valve_position_entity = valve
        trv.valve_position_writable = True
        quirk_write = AsyncMock(return_value=True)
        trv.model_quirks = SimpleNamespace(override_set_valve=quirk_write)
        disabled = make_entity_registry(
            make_registry_entry(valve, disabled_by=er.RegistryEntryDisabler.USER)
        )

        with patch(f"{_HELPERS}.er.async_get", return_value=disabled):
            mock_set_valve, task_names = await self._run_cycle(mock_self, True)
            assert mock_set_valve.call_args[0][2] == 100
            assert "bt_budget_retry_climate.trv1" not in task_names

            assert await delegate.set_valve(mock_self, "climate.trv1", 100) is True
        quirk_write.assert_awaited_once_with(mock_self, "climate.trv1", 100)
        assert trv.last_valve_method == "override"

    OPENING = "number.trv1_valve_opening_degree"

    def _trvzb_self(self, opening=None):
        """A boosting TRVZB whose device carries the ``opening`` number entry.

        Returns the thermostat and the registry holding the TRV and, when
        given, the opening number on the TRV's device.
        """
        mock_self = self._boost_valve_self()
        mock_self.hass.services.async_call = AsyncMock()
        trv = mock_self.real_trvs["climate.trv1"]
        trv.model = "TRVZB"
        trv.model_quirks = TRVZB
        trv.adapter = SimpleNamespace(
            CAPABILITIES=stub_adapter.CAPABILITIES, set_valve=AsyncMock()
        )
        trv.valve_position_entity = None
        trv.valve_position_writable = None
        entries = [make_registry_entry("climate.trv1", device_id="trvzb")]
        if opening is not None:
            trv.valve_position_entity = opening.entity_id
            trv.valve_position_writable = True
            entries.append(opening)
        return mock_self, make_entity_registry(*entries)

    def _opening(self, **fields):
        return make_registry_entry(
            self.OPENING,
            device_id="trvzb",
            translation_key="valve_opening_degree",
            **fields,
        )

    async def _cycles(self, mock_self, registry, count):
        """Run ``count`` cycles through the real valve write; collect their tasks."""
        calls = 0
        task_names: list[str | None] = []
        with patch(f"{_HELPERS}.er.async_get", return_value=registry):
            for _ in range(count):
                mock_self.clock.advance(SETPOINT_RETRY_BACKOFF_MAX_S + 1)
                mock_set_valve, names = await self._run_cycle(
                    mock_self, None, write=delegate.set_valve
                )
                calls += mock_set_valve.await_count
                task_names += names
        return calls, task_names

    @pytest.mark.asyncio
    async def test_a_trvzb_with_its_opening_number_disabled_is_left_alone(self, caplog):
        """A TRVZB whose valve opening number is disabled has no valve channel.

        Its quirk writes only to that number, so the valve position is not
        pursued and no catch-up cycle is queued, and the disabled entity is
        named once.
        """
        mock_self, registry = self._trvzb_self(
            self._opening(disabled_by=er.RegistryEntryDisabler.USER)
        )

        calls, task_names = await self._cycles(mock_self, registry, 3)

        assert calls == 0
        assert "bt_budget_retry_climate.trv1" not in task_names
        # Only the integration's own warnings count: asyncio's warning about
        # a slow step names this test, whose name carries the word as well.
        warnings = [
            r
            for r in caplog.records
            if r.levelname == "WARNING"
            and r.name.startswith("custom_components.better_thermostat")
            and "disabled" in r.getMessage()
        ]
        assert len(warnings) == 1
        assert self.OPENING in warnings[0].getMessage()

    @pytest.mark.asyncio
    async def test_a_trvzb_without_an_opening_number_is_left_alone(self):
        """A TRVZB whose device offers no valve number has no valve channel.

        Nothing but the user adding such an entity changes that, so no
        catch-up cycle is queued for the valve.
        """
        mock_self, registry = self._trvzb_self()

        calls, task_names = await self._cycles(mock_self, registry, 3)

        assert calls == 0
        assert "bt_budget_retry_climate.trv1" not in task_names

    @pytest.mark.asyncio
    async def test_a_trvzb_with_an_enabled_opening_number_is_written(self):
        """A TRVZB's quirk writes the boost position to its opening number."""
        mock_self, registry = self._trvzb_self(self._opening())

        calls, task_names = await self._cycles(mock_self, registry, 1)

        assert calls == 1
        assert "bt_budget_retry_climate.trv1" not in task_names
        mock_self.hass.services.async_call.assert_any_await(
            "number",
            "set_value",
            {"entity_id": self.OPENING, "value": 100},
            blocking=True,
            context=mock_self.context,
        )
        assert mock_self.real_trvs["climate.trv1"].last_valve_method == "override"


class TestBudgetRetryOnARemovedThermostat:
    """A thermostat being removed starts no follow-up cycle for a deferred write."""

    def test_no_retry_is_recorded_once_the_task_manager_is_closed(self):
        """The closed manager starts no task, so no retry is left pending."""
        mock_self = _make_mock_self(real_trvs={"climate.trv1": _default_trv_config()})
        mock_self.task_manager = TaskManager()
        mock_self.task_manager.cancel_all()

        _schedule_budget_retry(mock_self, "climate.trv1", 5.0)

        assert mock_self.real_trvs["climate.trv1"].budget_retry_pending is False


# ---------------------------------------------------------------------------
# Race condition / lock coverage (from test_race_condition_lock_coverage.py)
# ---------------------------------------------------------------------------


class TestRaceConditionLockCoverage:
    """Test that parallel TRV control does not cause race conditions.

    The _temperature_lock must protect all critical operations including
    set_valve(), set_hvac_mode(), set_calibration_offset(), and set_temperature()
    to prevent shared state corruption when multiple TRVs are controlled
    concurrently via asyncio.gather().
    """

    @pytest.mark.asyncio
    async def test_parallel_trv_control_no_race_condition(self):
        """Test that parallel control_trv() calls don't cause race conditions.

        Scenario: 2 grouped TRVs controlled simultaneously.
        Expected: Both TRVs complete successfully without state corruption.
        """
        mock_state_trv1 = Mock()
        mock_state_trv1.state = HVACMode.OFF
        mock_state_trv1.attributes = {
            "temperature": 18.0,
            "current_temperature": 20.0,
            "hvac_modes": [HVACMode.HEAT, HVACMode.OFF],
        }

        mock_state_trv2 = Mock()
        mock_state_trv2.state = HVACMode.OFF
        mock_state_trv2.attributes = {
            "temperature": 18.0,
            "current_temperature": 20.0,
            "hvac_modes": [HVACMode.HEAT, HVACMode.OFF],
        }

        mock_hass = Mock()
        mock_hass.states.get.side_effect = lambda entity_id: (
            mock_state_trv1 if entity_id == "climate.trv1" else mock_state_trv2
        )

        mock_self = ThermostatStandIn()
        mock_self.window_sensor_entity_id = None
        mock_self.bt_target_temperature_step = None
        mock_self.attr_hvac_action = None
        mock_self.hass = mock_hass
        mock_self.device_name = "test_grouped_thermostat"
        mock_self._temperature_lock = asyncio.Lock()
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.task_manager = Mock(create_task=Mock(side_effect=_close_coro))
        mock_self.clock = FakeClock()
        mock_self.flight_recorder = FlightRecorder()
        mock_self.startup_running = False
        mock_self.in_maintenance = False
        mock_self.degraded_mode = False
        mock_self.ignore_states = False
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.room_temperature_filtered = None
        mock_self.temperature_slope = None
        mock_self.cool_target_temperature = None
        mock_self.tolerance = 0.0
        mock_self.bt_min_temp = 5.0
        mock_self.bt_max_temp = 30.0
        mock_self.preset_mode = None
        mock_self.cooler_entity_id = None
        mock_self.room_temperature = 20.0
        mock_self.heat_target_temperature = 22.0
        mock_self.bt_hvac_mode = HVACMode.HEAT
        mock_self.window_open = False
        mock_self.call_for_heat = True

        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                ignore_trv_states=False,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                min_temp=5.0,
                max_temp=30.0,
                commanded_setpoint=18.0,
                last_hvac_mode=HVACMode.OFF,
                system_mode_received=True,
                target_temperature_received=True,
                calibration_received=False,
                model_quirks=Mock(override_set_hvac_mode=AsyncMock(return_value=False)),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                },
            ),
            "climate.trv2": trv_record(
                entity_id="climate.trv2",
                ignore_trv_states=False,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                min_temp=5.0,
                max_temp=30.0,
                commanded_setpoint=18.0,
                last_hvac_mode=HVACMode.OFF,
                system_mode_received=True,
                target_temperature_received=True,
                calibration_received=False,
                model_quirks=Mock(override_set_hvac_mode=AsyncMock(return_value=False)),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                },
            ),
        }

        mock_self.kernel_state = _kernel_state_for(mock_self)

        execution_log = []
        lock_acquired_count = 0
        original_lock_acquire = mock_self._temperature_lock.acquire

        async def tracked_acquire(*args, **kwargs):
            nonlocal lock_acquired_count
            lock_acquired_count += 1
            execution_log.append(f"lock_acquire_{lock_acquired_count}")
            result = await original_lock_acquire(*args, **kwargs)
            execution_log.append(f"lock_acquired_{lock_acquired_count}")
            return result

        mock_self._temperature_lock.acquire = tracked_acquire

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac_mode,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "local_temperature_calibration": 0.0,
                "system_mode": HVACMode.HEAT,
            }

            async def delayed_set_valve(*args, **kwargs):
                execution_log.append(f"set_valve_start_{args[1]}")
                await asyncio.sleep(0.01)
                execution_log.append(f"set_valve_end_{args[1]}")
                return True

            async def delayed_set_hvac_mode(*args, **kwargs):
                execution_log.append(f"set_hvac_mode_start_{args[1]}")
                await asyncio.sleep(0.01)
                execution_log.append(f"set_hvac_mode_end_{args[1]}")

            async def delayed_set_calibration_offset(*args, **kwargs):
                execution_log.append(f"set_calibration_offset_start_{args[1]}")
                await asyncio.sleep(0.01)
                execution_log.append(f"set_calibration_offset_end_{args[1]}")
                return True

            async def delayed_set_temperature(*args, **kwargs):
                execution_log.append(f"set_temp_start_{args[1]}")
                await asyncio.sleep(0.01)
                execution_log.append(f"set_temp_end_{args[1]}")

            mock_set_valve.side_effect = delayed_set_valve
            mock_set_hvac_mode.side_effect = delayed_set_hvac_mode
            mock_set_calibration_offset.side_effect = delayed_set_calibration_offset
            mock_set_temperature.side_effect = delayed_set_temperature

            results = await asyncio.gather(
                control_trv(mock_self, "climate.trv1"),
                control_trv(mock_self, "climate.trv2"),
                return_exceptions=True,
            )

            assert results[0] is True
            assert results[1] is True

            total_calls = (
                mock_set_temperature.call_count
                + mock_set_hvac_mode.call_count
                + mock_set_calibration_offset.call_count
                + mock_set_valve.call_count
            )
            assert total_calls >= 2, (
                f"Expected at least 2 operation calls, got {total_calls}"
            )

            # Check for interleaving of operations
            operation_events = [
                e for e in execution_log if "set_hvac_mode" in e or "set_temp" in e
            ]

            if len(operation_events) >= 4:
                starts = [e for e in operation_events if "start" in e]
                ends = [e for e in operation_events if "end" in e]

                if len(starts) >= 2 and len(ends) >= 2:
                    for i, event in enumerate(operation_events):
                        if "end" in event:
                            starts_before = sum(
                                1 for e in operation_events[:i] if "start" in e
                            )
                            ends_before = sum(
                                1 for e in operation_events[:i] if "end" in e
                            )
                            if starts_before > ends_before + 1:
                                raise AssertionError(
                                    f"Race condition detected: {starts_before} "
                                    f"operations started before this one ended.\n"
                                    f"  Event: {event}\n"
                                    f"  Events before: {operation_events[:i]}"
                                )

    @pytest.mark.asyncio
    async def test_shared_state_corruption_in_parallel_execution(self):
        """Test that shared state doesn't get corrupted during parallel execution."""
        mock_state = Mock()
        mock_state.state = HVACMode.HEAT
        mock_state.attributes = {
            "temperature": 22.0,
            "current_temperature": 20.0,
            "hvac_modes": [HVACMode.HEAT, HVACMode.OFF],
        }

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.window_sensor_entity_id = None
        mock_self.bt_target_temperature_step = None
        mock_self.attr_hvac_action = None
        mock_self.hass = mock_hass
        mock_self.device_name = "test_thermostat"
        mock_self._temperature_lock = asyncio.Lock()
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.task_manager = Mock(create_task=Mock(side_effect=_close_coro))
        mock_self.clock = FakeClock()
        mock_self.flight_recorder = FlightRecorder()
        mock_self.startup_running = False
        mock_self.in_maintenance = False
        mock_self.degraded_mode = False
        mock_self.ignore_states = False
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.room_temperature_filtered = None
        mock_self.temperature_slope = None
        mock_self.cool_target_temperature = None
        mock_self.tolerance = 0.0
        mock_self.bt_min_temp = 5.0
        mock_self.bt_max_temp = 30.0
        mock_self.preset_mode = None
        mock_self.cooler_entity_id = None
        mock_self.room_temperature = 20.0
        mock_self.heat_target_temperature = 22.0
        mock_self.bt_hvac_mode = HVACMode.HEAT
        mock_self.window_open = False
        mock_self.call_for_heat = True

        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                ignore_trv_states=False,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                min_temp=5.0,
                max_temp=30.0,
                last_hvac_mode=HVACMode.HEAT,
                system_mode_received=False,
                target_temperature_received=False,
                calibration_received=False,
                model_quirks=Mock(override_set_hvac_mode=AsyncMock(return_value=False)),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                },
            ),
            "climate.trv2": trv_record(
                entity_id="climate.trv2",
                ignore_trv_states=False,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                min_temp=5.0,
                max_temp=30.0,
                last_hvac_mode=HVACMode.HEAT,
                system_mode_received=False,
                target_temperature_received=False,
                calibration_received=False,
                model_quirks=Mock(override_set_hvac_mode=AsyncMock(return_value=False)),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                },
            ),
        }

        mock_self.kernel_state = _kernel_state_for(mock_self)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "local_temperature_calibration": 0.0,
                "system_mode": HVACMode.HEAT,
            }

            results = await asyncio.gather(
                control_trv(mock_self, "climate.trv1"),
                control_trv(mock_self, "climate.trv2"),
                return_exceptions=True,
            )

            assert results[0] is True
            assert results[1] is True
            assert mock_self.real_trvs["climate.trv1"].ignore_trv_states is False
            assert mock_self.real_trvs["climate.trv2"].ignore_trv_states is False

    @pytest.mark.asyncio
    async def test_lock_protects_critical_sections(self):
        """Test that lock actually protects all critical operations."""
        mock_state = Mock()
        mock_state.state = HVACMode.HEAT
        mock_state.attributes = {
            "temperature": 22.0,
            "current_temperature": 20.0,
            "hvac_modes": [HVACMode.HEAT, HVACMode.OFF],
        }

        mock_hass = Mock()
        mock_hass.states.get.return_value = mock_state

        mock_self = ThermostatStandIn()
        mock_self.window_sensor_entity_id = None
        mock_self.bt_target_temperature_step = None
        mock_self.attr_hvac_action = None
        mock_self.hass = mock_hass
        mock_self.device_name = "test_thermostat"
        mock_self._temperature_lock = asyncio.Lock()
        mock_self.calculate_heating_power = AsyncMock()
        mock_self.task_manager = Mock(create_task=Mock(side_effect=_close_coro))
        mock_self.clock = FakeClock()
        mock_self.flight_recorder = FlightRecorder()
        mock_self.startup_running = False
        mock_self.in_maintenance = False
        mock_self.degraded_mode = False
        mock_self.ignore_states = False
        mock_self.outdoor_sensor_entity_id = None
        mock_self.flow_sensor_entity_id = None
        mock_self.weather_entity_id = None
        mock_self.room_temperature_filtered = None
        mock_self.temperature_slope = None
        mock_self.cool_target_temperature = None
        mock_self.tolerance = 0.0
        mock_self.bt_min_temp = 5.0
        mock_self.bt_max_temp = 30.0
        mock_self.preset_mode = None
        mock_self.cooler_entity_id = None
        mock_self.room_temperature = 20.0
        mock_self.heat_target_temperature = 22.0
        mock_self.bt_hvac_mode = HVACMode.HEAT
        mock_self.window_open = False
        mock_self.call_for_heat = True
        mock_self.real_trvs = {
            "climate.trv1": trv_record(
                entity_id="climate.trv1",
                ignore_trv_states=False,
                hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
                min_temp=5.0,
                max_temp=30.0,
                last_hvac_mode=HVACMode.HEAT,
                system_mode_received=False,
                target_temperature_received=False,
                calibration_received=False,
                model_quirks=Mock(override_set_hvac_mode=AsyncMock(return_value=False)),
                advanced={
                    "calibration_mode": CalibrationMode.MPC_CALIBRATION,
                    "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                },
            )
        }

        mock_self.kernel_state = _kernel_state_for(mock_self)

        lock_state_during_operations = []

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_valve"], autospec=True, return_value=True
            ) as mock_set_valve,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac_mode,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "local_temperature_calibration": 0.0,
                "system_mode": HVACMode.HEAT,
            }

            async def check_lock_on_set_valve(*args, **kwargs):
                lock_state_during_operations.append(
                    ("set_valve", mock_self._temperature_lock.locked())
                )
                return True

            async def check_lock_on_set_hvac_mode(*args, **kwargs):
                lock_state_during_operations.append(
                    ("set_hvac_mode", mock_self._temperature_lock.locked())
                )

            async def check_lock_on_set_calibration_offset(*args, **kwargs):
                lock_state_during_operations.append(
                    ("set_calibration_offset", mock_self._temperature_lock.locked())
                )
                return True

            async def check_lock_on_set_temperature(*args, **kwargs):
                lock_state_during_operations.append(
                    ("set_temperature", mock_self._temperature_lock.locked())
                )

            mock_set_valve.side_effect = check_lock_on_set_valve
            mock_set_hvac_mode.side_effect = check_lock_on_set_hvac_mode
            mock_set_calibration_offset.side_effect = (
                check_lock_on_set_calibration_offset
            )
            mock_set_temperature.side_effect = check_lock_on_set_temperature

            result = await control_trv(mock_self, "climate.trv1")

            assert result is True

            for operation, locked in lock_state_during_operations:
                assert locked is True, (
                    f"Operation {operation} ran WITHOUT lock protection! "
                    f"This causes race conditions in parallel execution."
                )

    @pytest.mark.asyncio
    async def test_deferred_setpoint_settles_outside_the_lock(self):
        """A budget-deferred setpoint must not hold the TRV lock while settling.

        Every TRV of a cycle contends for the same _temperature_lock, so a
        settle sleep taken inside it serialises the whole cycle on the
        slowest deferral instead of overlapping them.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 18.0},
            room_temperature=18.0,
            heat_target_temperature=22.0,
        )
        # A setpoint write 10 s ago keeps the budget closed, so the
        # differing target below is deferred rather than written.
        mock_self.real_trvs["climate.trv1"].last_write_monotonic["setpoint"] = 0.0
        mock_self.clock.advance(10.0)

        lock_held_during_sleep = []

        async def record_lock_state(*args, **kwargs):
            lock_held_during_sleep.append(mock_self._temperature_lock.locked())

        set_temperature_calls = []

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=lambda *a, **k: set_temperature_calls.append(a),
            ),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(
                f"{_CTRL}.wait_for_ha_timer",
                new=AsyncMock(side_effect=record_lock_state),
            ),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "system_mode": HVACMode.HEAT,
            }
            result = await control_trv(mock_self, "climate.trv1")

        assert result is True
        # The write was deferred, not sent.
        assert set_temperature_calls == []
        # The settle sleep ran, and never while holding the lock.
        assert lock_held_during_sleep
        assert not any(lock_held_during_sleep)
        assert mock_self._temperature_lock.locked() is False


# ---------------------------------------------------------------------------
# Grouped TRV calibration (from test_grouped_trv_calibration.py)
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_bt_grouped():
    """Create a mock BetterThermostat instance for grouped TRV testing."""
    bt = ThermostatStandIn()
    bt.window_sensor_entity_id = None
    bt.bt_target_temperature_step = None
    bt.attr_hvac_action = None
    bt.hass = MagicMock()
    bt.clock = FakeClock()
    bt.flight_recorder = FlightRecorder()
    bt.preset_mode = None
    bt.startup_running = False
    bt.in_maintenance = False
    bt.degraded_mode = False
    bt.ignore_states = False
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.cooler_entity_id = None
    bt.room_temperature_filtered = None
    bt.temperature_slope = None
    bt.cool_target_temperature = None
    bt.tolerance = 0.0
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 30.0
    bt.device_name = "Test Thermostat"
    bt.bt_hvac_mode = "heat"
    bt.heat_target_temperature = 21.0
    bt.room_temperature = 20.0
    bt.window_open = False
    bt.call_for_heat = True
    bt.tolerance = 0.5
    bt._temperature_lock = asyncio.Lock()
    bt.calculate_heating_power = AsyncMock()

    bt.kernel_state = _kernel_state_for(bt)
    bt.task_manager = Mock(create_task=Mock(side_effect=_close_coro))
    bt.real_trvs = {
        "climate.trv_1": trv_record(
            entity_id="climate.trv_1",
            calibration_received=True,
            last_calibration=2.0,
            current_temperature=20.0,
            hvac_modes=["heat", "off"],
            min_temp=5.0,
            max_temp=30.0,
            ignore_trv_states=False,
            advanced={
                "calibration": 0,  # LOCAL_BASED
                "calibration_mode": 0,  # DEFAULT
            },
        ),
        "climate.trv_2": trv_record(
            entity_id="climate.trv_2",
            calibration_received=True,
            last_calibration=2.0,
            current_temperature=20.0,
            hvac_modes=["heat", "off"],
            min_temp=5.0,
            max_temp=30.0,
            ignore_trv_states=False,
            advanced={"calibration": 0, "calibration_mode": 0},
        ),
        "climate.trv_3": trv_record(
            entity_id="climate.trv_3",
            calibration_received=False,  # Stuck at False!
            last_calibration=2.0,
            current_temperature=20.0,
            hvac_modes=["heat", "off"],
            min_temp=5.0,
            max_temp=30.0,
            ignore_trv_states=False,
            advanced={"calibration": 0, "calibration_mode": 0},
        ),
    }
    return bt


class TestGroupedTrvCalibration:
    """Tests for calibration_received flag reset with grouped TRVs.

    Issue #1410: When controlling multiple TRVs as a group with offset calibration,
    not all TRVs receive updated calibration simultaneously. The calibration_received
    flag can get stuck at False, blocking future calibration updates.
    """

    async def test_confirmed_command_releases_the_gate_and_writes_the_new_intent(
        self, mock_bt_grouped
    ):
        """A device holding its last command accepts a changed intent.

        The report equals the value last written, so the unacknowledged
        write is confirmed; the gate opens and the new intent goes out
        instead of the channel stalling on a flag nobody clears.
        """
        entity_id = "climate.trv_3"

        mock_trv_state = MagicMock()
        mock_trv_state.state = "heat"
        mock_trv_state.attributes = {"temperature": 21.0}
        mock_bt_grouped.hass.states.get.return_value = mock_trv_state

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_get_offset.return_value = 2.0  # confirms last_calibration
            mock_set_calibration_offset.return_value = True
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 3.0,  # the intent moved
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            assert mock_bt_grouped.real_trvs[entity_id].calibration_received is False

            await control_trv(mock_bt_grouped, entity_id)

            mock_set_calibration_offset.assert_awaited_once_with(
                mock_bt_grouped, entity_id, 3.0
            )
            trv = mock_bt_grouped.real_trvs[entity_id]
            assert trv.calibration_received is False

    async def test_calibration_sent_when_received_true_and_differs(
        self, mock_bt_grouped
    ):
        """Test that calibration is sent when flag is True and values differ."""
        entity_id = "climate.trv_1"

        mock_trv_state = MagicMock()
        mock_trv_state.state = "heat"
        mock_trv_state.attributes = {"temperature": 21.0}
        mock_bt_grouped.hass.states.get.return_value = mock_trv_state

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_get_offset.return_value = 2.0
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 3.0,  # Different!
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            assert mock_bt_grouped.real_trvs[entity_id].calibration_received is True

            await control_trv(mock_bt_grouped, entity_id)

            mock_set_calibration_offset.assert_called_once_with(
                mock_bt_grouped, entity_id, 3.0
            )
            trv = mock_bt_grouped.real_trvs[entity_id]
            assert trv.calibration_received is False

    async def test_no_offset_is_pursued_on_a_head_that_ignores_it(
        self, mock_bt_grouped
    ):
        """A model that ignores its offset is neither read nor written one.

        Pursuing the offset would take a write-budget slot every cycle for a
        write the delegate refuses, and queue a catch-up cycle behind it.
        """
        entity_id = "climate.trv_1"
        trv = mock_bt_grouped.real_trvs[entity_id]
        trv.model_quirks = IGNORED_OFFSET_QUIRK
        # Set where the quirks are loaded, as for every TRV.
        trv.calibration_offset_ignored = True

        mock_trv_state = MagicMock()
        mock_trv_state.state = "heat"
        mock_trv_state.attributes = {"temperature": 21.0}
        mock_bt_grouped.hass.states.get.return_value = mock_trv_state

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=2.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 3.0,
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            await control_trv(mock_bt_grouped, entity_id)

            mock_get_offset.assert_not_called()
            mock_set_calibration_offset.assert_not_called()

    @pytest.mark.parametrize(
        ("platform", "pursued"), [("matter", False), ("tplink", True)]
    )
    async def test_the_offset_of_a_ke100_is_pursued_off_matter_only(
        self, mock_bt_grouped, platform, pursued
    ):
        """A KE100 is read and written an offset through TP-Link, not over Matter.

        The answer is settled the way initialisation settles it, from the
        TRV's entity registry entry, and the cycle follows it.
        """
        entity_id = "climate.trv_1"
        trv = mock_bt_grouped.real_trvs[entity_id]
        trv.model = "KE100"
        trv.model_quirks = KE100_QUIRK

        mock_bt_grouped.hass.states.get.return_value = State(
            entity_id, "heat", {"temperature": 21.0}
        )

        registry = make_entity_registry(
            make_registry_entry(entity_id, platform=platform)
        )
        with (
            patch.object(er, "async_get", return_value=registry),
            patch(
                "custom_components.better_thermostat.climate.get_device_model",
                autospec=True,
                return_value="KE100",
            ),
        ):
            await _refresh_trv_model(mock_bt_grouped, entity_id)

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=2.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 3.0,
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            await control_trv(mock_bt_grouped, entity_id)

        if pursued:
            mock_get_offset.assert_awaited_once()
            mock_set_calibration_offset.assert_awaited_once_with(
                mock_bt_grouped, entity_id, 3.0
            )
        else:
            mock_get_offset.assert_not_called()
            mock_set_calibration_offset.assert_not_called()

    async def test_unreadable_device_offset_writes_against_the_stored_command(
        self, mock_bt_grouped
    ):
        """An unparseable device offset leaves the stored command as reference.

        The report neither confirms nor contradicts the last command, so
        the new offset is compared with the stored one and written, and
        the cycle still performs the setpoint write.
        """
        entity_id = "climate.trv_1"
        mock_bt_grouped.real_trvs[entity_id].last_calibration = 0.0

        mock_trv_state = MagicMock()
        mock_trv_state.state = "heat"
        mock_trv_state.attributes = {"temperature": 20.0}
        mock_bt_grouped.hass.states.get.return_value = mock_trv_state

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["set_calibration_offset"], autospec=True, return_value=True
            ) as mock_set_calibration_offset,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_get_offset.return_value = "not-a-number"
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 3.0,
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            result = await control_trv(mock_bt_grouped, entity_id)

            assert result is True
            mock_set_calibration_offset.assert_called_once_with(
                mock_bt_grouped, entity_id, 3.0
            )
            mock_set_temperature.assert_awaited_once_with(
                mock_bt_grouped, entity_id, 21.0
            )

    @pytest.mark.parametrize(
        ("step", "reported", "released"),
        [(0.5, 2.5, True), (0.5, 2.6, False), (1.0, 3.0, True), (1.0, 3.1, False)],
    )
    async def test_confirmation_window_is_one_device_step(
        self, mock_bt_grouped, step, reported, released
    ):
        """A report within one of the device's own offset steps confirms.

        The window is symmetric because the gate cannot tell a truncated
        count from a device holding its previous value one step away,
        and one step is the smallest correction the channel issues; a
        report beyond one step is a lost write.
        """
        entity_id = "climate.trv_3"
        mock_bt_grouped.real_trvs[entity_id].local_calibration_step = step

        mock_trv_state = MagicMock()
        mock_trv_state.state = "heat"
        mock_trv_state.attributes = {"temperature": 21.0}
        mock_bt_grouped.hass.states.get.return_value = mock_trv_state

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_get_offset.return_value = reported
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 2.0,
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            assert mock_bt_grouped.real_trvs[entity_id].calibration_received is False

            await control_trv(mock_bt_grouped, entity_id)

            assert mock_bt_grouped.real_trvs[entity_id].calibration_received is released

    async def test_calibration_tolerance_outside_half_degree(self, mock_bt_grouped):
        """Test that calibration outside 0.5 degree tolerance is not matching."""
        entity_id = "climate.trv_3"

        mock_trv_state = MagicMock()
        mock_trv_state.state = "heat"
        mock_trv_state.attributes = {"temperature": 21.0}
        mock_bt_grouped.hass.states.get.return_value = mock_trv_state

        with (
            patch(
                _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
            ) as mock_get_offset,
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_get_offset.return_value = 2.6
            mock_convert.return_value = {
                "temperature": 21.0,
                "local_temperature_calibration": 2.0,
                "local_temperature": 20.0,
                "system_mode": "heat",
            }

            assert mock_bt_grouped.real_trvs[entity_id].calibration_received is False

            await control_trv(mock_bt_grouped, entity_id)

            trv = mock_bt_grouped.real_trvs[entity_id]
            assert trv.calibration_received is False


class TestControlTrvOnADualRoleEntity:
    """The outbound mode a device that carries both roles receives.

    HEAT_COOL is the mode a room with a cooler runs in, and it names a pair of
    targets Better Thermostat holds. Handing that mode to a device that can act
    on both sides of it hands the room to that device's own thermostat.
    """

    SHARED_ID = "climate.reversible_ac"

    @classmethod
    def _make_shared_self(cls, device_modes, *, heat_auto_swapped=False):
        """Build a mock whose cooler is also the controlled thermostat."""
        trv = trv_record(
            entity_id=cls.SHARED_ID,
            ignore_trv_states=False,
            hvac_modes=device_modes,
            min_temp=16.0,
            max_temp=30.0,
            commanded_setpoint=21.0,
            last_hvac_mode=HVACMode.HEAT,
            current_temperature=19.0,
            hvac_mode=HVACMode.HEAT,
            advanced={
                "calibration_mode": CalibrationMode.NO_CALIBRATION,
                "calibration": CalibrationOutput.TARGET_TEMP_BASED,
                "no_off_system_mode": False,
                "heat_auto_swapped": heat_auto_swapped,
            },
        )
        # The device reports OFF, so every candidate outbound mode differs
        # from it and reaches set_hvac_mode where the test can read it.
        return _make_mock_self(
            trv_state=HVACMode.OFF,
            trv_attrs={"temperature": 21.0},
            real_trvs={cls.SHARED_ID: trv},
            bt_hvac_mode=HVACMode.HEAT,
            cooler_entity_id=cls.SHARED_ID,
            heat_target_temperature=21.0,
        )

    @staticmethod
    async def _outbound_system_mode(mock_self, entity_id):
        """Run one control_trv cycle and return the mode it wrote out."""
        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, entity_id)
            if not mock_set_hvac.await_args_list:
                return None
            return mock_set_hvac.await_args_list[-1].args[2]

    @pytest.mark.asyncio
    async def test_dual_role_entity_is_sent_heat_not_heat_cool(self):
        """An air conditioner that advertises heat_cool receives heat in a heating cycle.

        The room is on, which a room with a cooler publishes as heat_cool. The
        device's own thermostat would otherwise run the room against its own
        pair of setpoints for the whole cycle the heating channel owns it.
        """
        mock_self = self._make_shared_self(
            [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
        )

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.HEAT
        )

    @pytest.mark.asyncio
    async def test_a_heat_cool_only_device_is_still_sent_heat_cool(self):
        """A device without a heat mode keeps the translation it depends on."""
        mock_self = self._make_shared_self([HVACMode.OFF, HVACMode.HEAT_COOL])

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.HEAT_COOL
        )

    @pytest.mark.asyncio
    async def test_heat_auto_swapped_is_still_honoured_for_a_dual_role_entity(self):
        """The quirk that maps heat onto auto still reaches the device."""
        mock_self = self._make_shared_self(
            [HVACMode.OFF, HVACMode.AUTO], heat_auto_swapped=True
        )

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.AUTO
        )

    @pytest.mark.asyncio
    async def test_a_distinct_trv_offering_heat_cool_receives_heat(self):
        """A radiator that is not the cooler is sent heat in a heat_cool room.

        A radiator that offers heat_cool as well would run its own thermostat
        in it, so it is driven in the mode it heats in.
        """
        mock_self = self._make_shared_self(
            [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
        )
        mock_self.cooler_entity_id = "climate.split_unit"

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.HEAT
        )

    @classmethod
    def _make_resting_room(cls, reported_mode, *, room, last_hvac_mode=HVACMode.HEAT):
        """Build a heat_cool room at 16-18 °C whose cooler is the controlled AC."""
        mock_self = cls._make_shared_self(
            [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
        )
        mock_self.hass.states.get.return_value.state = reported_mode
        mock_self.hass.states.get.return_value.attributes = {"temperature": 18.0}
        mock_self.heat_target_temperature = 16.0
        mock_self.cool_target_temperature = 18.0
        mock_self.room_temperature = room
        mock_self.real_trvs[cls.SHARED_ID].last_hvac_mode = last_hvac_mode
        mock_self.real_trvs[cls.SHARED_ID].hvac_mode = reported_mode
        return mock_self

    @pytest.mark.asyncio
    async def test_a_room_needing_no_heat_switches_the_ac_off_not_to_heat(self):
        """The heating channel switches a reversible AC off between the targets.

        The cooling channel has just stood down at 17.6 °C in a 16-18 °C room.
        Held in its heating mode at its lowest setpoint, the unit heats the
        room back into the cooling band, and the two channels hand it heat and
        cool in turn.
        """
        mock_self = self._make_resting_room(HVACMode.COOL, room=17.6)

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.OFF
        )

    @pytest.mark.asyncio
    async def test_a_room_below_the_heating_target_switches_the_ac_to_heat(self):
        """A room that needs heat has the AC switched from OFF into heat."""
        mock_self = self._make_resting_room(
            HVACMode.OFF, room=15.8, last_hvac_mode=HVACMode.OFF
        )

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.HEAT
        )

    @pytest.mark.asyncio
    async def test_a_radiator_in_a_room_needing_no_heat_stays_in_heat(self):
        """Only the device carrying both roles is switched off; a TRV is not."""
        mock_self = self._make_resting_room(HVACMode.OFF, room=17.6)
        mock_self.cooler_entity_id = "climate.split_unit"

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.HEAT
        )

    _CANNOT_SWITCH_OFF = pytest.mark.parametrize(
        ("no_off_system_mode", "device_modes"),
        [
            (True, [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]),
            (False, [HVACMode.HEAT, HVACMode.COOL]),
            (False, None),
        ],
        ids=["declared_no_off", "off_not_offered", "modes_unreported"],
    )

    def _make_cooled_room_without_off(self, no_off_system_mode, device_modes):
        """Build the resting room whose AC cannot switch off and has been cooling."""
        mock_self = self._make_resting_room(
            HVACMode.COOL, room=17.6, last_hvac_mode=HVACMode.COOL
        )
        trv = mock_self.real_trvs[self.SHARED_ID]
        trv.advanced["no_off_system_mode"] = no_off_system_mode
        trv.hvac_modes = device_modes
        return mock_self

    @_CANNOT_SWITCH_OFF
    def test_an_ac_that_cannot_switch_off_is_not_rested(
        self, no_off_system_mode, device_modes
    ):
        """An AC without OFF keeps its heating mode between the targets.

        In place of OFF such a device receives its lowest setpoint without a
        mode, so an AC the cooling channel left in COOL would keep cooling the
        room at that setpoint.
        """
        mock_self = self._make_cooled_room_without_off(no_off_system_mode, device_modes)

        assert _heating_rests_dual_role_device(mock_self, self.SHARED_ID) is False

    @pytest.mark.parametrize(
        ("no_off_system_mode", "device_modes"),
        [
            (True, [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]),
            (False, [HVACMode.HEAT, HVACMode.COOL]),
        ],
        ids=["declared_no_off", "off_not_offered"],
    )
    @pytest.mark.asyncio
    async def test_an_ac_that_cannot_switch_off_is_taken_out_of_cool_into_heat(
        self, no_off_system_mode, device_modes
    ):
        """An AC without OFF that has been cooling is switched to heat."""
        mock_self = self._make_cooled_room_without_off(no_off_system_mode, device_modes)

        assert await self._outbound_system_mode(mock_self, self.SHARED_ID) == (
            HVACMode.HEAT
        )

    @pytest.mark.parametrize(
        ("room", "last_hvac_mode", "tolerance", "rests"),
        [
            # Switched off: heating starts below the target minus the tolerance.
            (16.0, HVACMode.OFF, 0.0, True),
            (15.9, HVACMode.OFF, 0.0, False),
            (15.6, HVACMode.OFF, 0.5, True),
            (15.4, HVACMode.OFF, 0.5, False),
            # Taken over from the cooling channel: the same edge.
            (16.0, HVACMode.COOL, 0.0, True),
            # Heating: held until the target plus the band's missing width.
            (16.1, HVACMode.HEAT, 0.0, False),
            (16.2, HVACMode.HEAT, 0.0, True),
            (15.9, HVACMode.HEAT, 0.5, False),
            (16.0, HVACMode.HEAT, 0.5, True),
        ],
    )
    def test_the_heating_band_of_a_device_carrying_both_roles(
        self, room, last_hvac_mode, tolerance, rests
    ):
        """Heating starts at the room's heating edge and holds a minimum band."""
        mock_self = self._make_resting_room(
            HVACMode.OFF, room=room, last_hvac_mode=last_hvac_mode
        )
        mock_self.tolerance = tolerance

        assert _heating_rests_dual_role_device(mock_self, self.SHARED_ID) is rests

    @pytest.mark.parametrize(
        ("target_offset", "room", "rests"),
        [
            # +2 lifts the edge to the regulation target 17.5, one step below
            # the cooling target 18.
            (2.0, 17.0, False),
            (2.0, 17.5, True),
            # -2 lowers it to 14.
            (-2.0, 14.0, True),
            (-2.0, 13.9, False),
        ],
    )
    def test_the_heating_edge_follows_the_target_offset(
        self, target_offset, room, rests
    ):
        """The device heats up to the target the offset regulates to."""
        mock_self = self._make_resting_room(
            HVACMode.OFF, room=room, last_hvac_mode=HVACMode.OFF
        )
        mock_self.tolerance = 0.0
        mock_self.target_offset = target_offset

        assert _heating_rests_dual_role_device(mock_self, self.SHARED_ID) is rests

    def test_a_room_without_a_temperature_keeps_the_heating_mode(self):
        """No reading, no decision: the device is not switched off on a guess."""
        mock_self = self._make_resting_room(HVACMode.HEAT, room=None)

        assert _heating_rests_dual_role_device(mock_self, self.SHARED_ID) is False

    @pytest.mark.parametrize(
        ("reported_mode", "diverges"), [(HVACMode.OFF, False), (HVACMode.HEAT, True)]
    )
    def test_the_reconciler_holds_a_resting_ac_off(self, reported_mode, diverges):
        """An AC switched off between the targets is converged, not a lost write."""
        mock_self = self._make_resting_room(
            reported_mode, room=17.6, last_hvac_mode=HVACMode.OFF
        )
        mock_self.real_trvs[self.SHARED_ID].system_mode_received = True
        mock_self.real_trvs[self.SHARED_ID].commanded_setpoint = 18.0
        snapshot, desired = compute_control_cycle(mock_self, record=False, commit=False)

        assert desired_diverges(mock_self, snapshot, desired) is diverges

    def test_the_cooling_setpoint_on_a_resting_ac_is_no_lost_heating_write(self):
        """An AC switched off after cooling still shows the cooling setpoint.

        The heating channel last commanded 16 °C and writes no setpoint while
        the device is off, so a cycle could never bring the 18 °C the cooling
        channel left on it back to 16 °C.
        """
        mock_self = self._make_resting_room(
            HVACMode.OFF, room=17.6, last_hvac_mode=HVACMode.OFF
        )
        mock_self.real_trvs[self.SHARED_ID].system_mode_received = True
        mock_self.real_trvs[self.SHARED_ID].commanded_setpoint = 16.0
        snapshot, desired = compute_control_cycle(mock_self, record=False, commit=False)

        assert desired_diverges(mock_self, snapshot, desired) is False

    def test_a_heating_ac_still_has_its_setpoint_reconciled(self):
        """An AC the heating channel drives keeps its setpoint comparison."""
        mock_self = self._make_resting_room(
            HVACMode.HEAT, room=15.0, last_hvac_mode=HVACMode.HEAT
        )
        mock_self.real_trvs[self.SHARED_ID].system_mode_received = True
        mock_self.real_trvs[self.SHARED_ID].commanded_setpoint = 16.0
        snapshot, desired = compute_control_cycle(mock_self, record=False, commit=False)

        assert desired_diverges(mock_self, snapshot, desired) is True


# ---------------------------------------------------------------------------
# Offset write gate: intent, command and the device's report
# ---------------------------------------------------------------------------


def _offset_trv_config(**overrides):
    """Return a Trv configured for offset (LOCAL_BASED) calibration."""
    return replace(
        trv_record(
            entity_id="climate.trv1",
            ignore_trv_states=False,
            hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
            min_temp=5.0,
            max_temp=30.0,
            commanded_setpoint=20.0,
            last_hvac_mode=HVACMode.HEAT,
            hvac_mode=HVACMode.HEAT,
            system_mode_received=False,
            target_temperature_received=False,
            calibration_received=True,
            last_calibration=0.0,
            min_local_calibration=-7.0,
            max_local_calibration=7.0,
            local_calibration_step=0.5,
            local_temperature_calibration_entity="number.trv1_offset",
            advanced={
                "calibration_mode": CalibrationMode.DEFAULT,
                "calibration": CalibrationOutput.LOCAL_BASED,
                "no_off_system_mode": False,
            },
        ),
        **overrides,
    )


def _make_offset_self(**overrides):
    """Mock BetterThermostat driving one offset-calibrated TRV."""
    return _make_mock_self(
        trv_state=HVACMode.HEAT,
        trv_attrs={"temperature": 20.0},
        real_trvs={"climate.trv1": _offset_trv_config(**overrides)},
    )


async def _run_offset_cycle(
    mock_self,
    desired_offset,
    reported_offset,
    set_calibration_offset=None,
    system_mode=None,
    on_offset_read=None,
    convert_side_effect=None,
    cycle=None,
):
    """Run one control_trv cycle for the offset-calibrated TRV.

    ``on_offset_read`` runs when the cycle reads the device's offset, which
    is the last thing the cycle awaits before it writes the offset.
    ``convert_side_effect`` replaces the outbound payload when a test has to
    observe what the converter writes onto the TRV during the cycle.
    """

    def read_offset(*_args):
        if on_offset_read is not None:
            on_offset_read()
        return reported_offset

    if set_calibration_offset is None:
        set_calibration_offset = AsyncMock(return_value=True)
    with (
        patch(_PATCHES["convert_outbound_states"]) as mock_convert,
        patch(
            _PATCHES["get_calibration_offset"], autospec=True, side_effect=read_offset
        ) as mock_get_offset,
        patch(
            _PATCHES["set_calibration_offset"],
            autospec=True,
            side_effect=set_calibration_offset,
        ),
        patch(_PATCHES["set_temperature"], autospec=True),
        patch(_PATCHES["set_hvac_mode"], autospec=True),
        patch(_PATCHES["set_valve"], autospec=True, return_value=True),
        patch(_PATCHES["override_set_hvac_mode"], autospec=True, return_value=False),
        patch(_PATCHES["override_set_temperature"], autospec=True, return_value=False),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        if convert_side_effect is None:
            mock_convert.return_value = {
                "temperature": 20.0,
                "local_temperature_calibration": desired_offset,
                "local_temperature": 20.0,
                "system_mode": system_mode or HVACMode.HEAT,
            }
        else:
            mock_convert.side_effect = convert_side_effect
        await control_trv(mock_self, "climate.trv1", cycle=cycle)
    return set_calibration_offset, mock_get_offset


def _accepted_write(mock_self):
    """Bookkeeping of an accepted write: the command and the intent.

    The adapter records the value it put on the wire and the delegate
    the value asked for, both before the device has said anything.
    """

    async def _set_calibration_offset(_self, entity_id, calibration_offset):
        trv = mock_self.real_trvs[entity_id]
        trv.last_calibration = calibration_offset
        trv.last_calibration_requested = calibration_offset
        return True

    return AsyncMock(side_effect=_set_calibration_offset)


class TestOffsetWriteGate:
    """The offset channel re-asserts what the device did not take."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("system_mode", [HVACMode.HEAT, HVACMode.OFF])
    async def test_hybrid_follows_its_own_limit_instead_of_the_offset_repair(
        self, system_mode
    ):
        """Hybrid clears the offset-at-limit repair and follows the setpoint one.

        An off room has no shift to judge, so the setpoint run ends as well.
        """
        mock_self = _make_offset_self()
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.calibration_offset_at_limit_reported = True
        trv.hybrid_compensation_at_limit = OffsetAtLimit(30.0, 0.0)
        hybrid_limit = 30.0

        def convert_with_hybrid_limit(*_args, **_kwargs):
            trv.hybrid_setpoint_limit = hybrid_limit
            return {
                "temperature": 20.0,
                "local_temperature_calibration": -5.0,
                "local_temperature": 20.0,
                "system_mode": system_mode,
            }

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await _run_offset_cycle(
                mock_self,
                desired_offset=-5.0,
                reported_offset=-5.0,
                system_mode=system_mode,
                convert_side_effect=convert_with_hybrid_limit,
            )

        assert not trv.calibration_offset_at_limit_reported
        if system_mode == HVACMode.HEAT:
            assert trv.hybrid_compensation_at_limit is not None
            assert trv.hybrid_compensation_at_limit.limit == hybrid_limit
        else:
            assert trv.hybrid_compensation_at_limit is None

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_offset_write_sends_the_held_setpoint(self):
        """A refused −5 leaves the TRV at 0, so the setpoint must carry that gap."""
        mock_self = _make_offset_self(
            min_local_calibration=-5.0,
            max_local_calibration=5.0,
            current_temperature=26.0,
            last_calibration=0.0,
            calibration_in_reading=0.0,
            calibration=CalibrationOutput.HYBRID,
        )
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        mock_self.hvac_action = HVACAction.HEATING
        trv = mock_self.real_trvs["climate.trv1"]
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.calibration = CalibrationOutput.HYBRID
        written = []

        async def refuse_offset(*_args, **_kwargs):
            return False

        async def capture_temperature(_self, _entity_id, temperature):
            written.append(temperature)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(
                _PATCHES["set_calibration_offset"],
                autospec=True,
                side_effect=refuse_offset,
            ),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=capture_temperature,
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 22.5,
                "local_temperature_calibration": -5.0,
                "local_temperature": 26.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert written
        assert written[-1] == pytest.approx(27.5)
        assert trv.last_calibration == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_hybrid_refreshes_offset_metadata_before_split_control(self):
        mock_self = _make_offset_self()
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.offset_metadata_loaded = False
        refreshed = AsyncMock(return_value=True)

        with (
            patch(
                "custom_components.better_thermostat.utils.controlling.hybrid_offset_channel_open",
                return_value=True,
            ),
            patch(
                "custom_components.better_thermostat.utils.controlling.refresh_hybrid_offset_metadata",
                refreshed,
            ),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            await _run_offset_cycle(mock_self, desired_offset=-5.0, reported_offset=0.0)

        refreshed.assert_awaited_once_with(mock_self, "climate.trv1")

    @pytest.mark.asyncio
    async def test_refreshed_offset_bounds_reach_the_safety_hull(self):
        """A late ±10 channel must not be clamped to the startup ±7 snapshot."""
        mock_self = _make_offset_self(
            min_local_calibration=-7.0, max_local_calibration=7.0, last_calibration=0.0
        )
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.offset_metadata_loaded = False
        written = []

        async def refresh(_self, entity_id):
            trv.min_local_calibration = -10.0
            trv.max_local_calibration = 10.0
            trv.offset_metadata_loaded = True
            return True

        async def capture_offset(_self, _entity_id, calibration_offset):
            written.append(calibration_offset)
            trv.last_calibration = calibration_offset
            trv.last_calibration_requested = calibration_offset
            return True

        with (
            patch(
                "custom_components.better_thermostat.utils.controlling.hybrid_offset_channel_open",
                return_value=True,
            ),
            patch(
                "custom_components.better_thermostat.utils.controlling.refresh_hybrid_offset_metadata",
                side_effect=refresh,
            ),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            await _run_offset_cycle(
                mock_self,
                desired_offset=-9.5,
                reported_offset=0.0,
                set_calibration_offset=capture_offset,
            )

        assert written
        assert written[-1] == pytest.approx(-9.5)

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_write_keeps_the_off_minimum_setpoint(self):
        """Room OFF on a no-OFF TRV must keep the minimum setpoint after a refused write."""
        mock_self = _make_offset_self(
            hvac_modes=[HVACMode.HEAT],
            min_temp=5.0,
            last_calibration=0.0,
            calibration_in_reading=0.0,
            current_temperature=26.0,
        )
        mock_self.bt_hvac_mode = HVACMode.OFF
        mock_self.hvac_action = HVACAction.HEATING
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {
            **trv.advanced,
            "calibration": CalibrationOutput.HYBRID,
            "no_off_system_mode": True,
        }
        written = []

        async def refuse_offset(*_args, **_kwargs):
            return False

        async def capture_temperature(_self, _entity_id, temperature):
            written.append(temperature)
            return True

        cycle = (
            make_snapshot(
                hvac_mode=CoreHvacMode.OFF,
                trvs={
                    "climate.trv1": TrvReported(
                        entity_id="climate.trv1",
                        min_temp=5.0,
                        max_temp=30.0,
                        min_local_calibration=-5.0,
                        max_local_calibration=5.0,
                    )
                },
            ),
            DesiredState(
                call_for_heat=False,
                heating_blocked_by=HeatingBlock.HVAC_OFF,
                trvs={
                    "climate.trv1": TrvDesired(
                        entity_id="climate.trv1",
                        hvac_mode=CoreHvacMode.OFF,
                        setpoint=5.0,
                    )
                },
            ),
        )
        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(
                _PATCHES["set_calibration_offset"],
                autospec=True,
                side_effect=refuse_offset,
            ),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=capture_temperature,
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 5.0,
                "local_temperature_calibration": -5.0,
                "local_temperature": 26.0,
                "system_mode": None,
            }
            await control_trv(mock_self, "climate.trv1", cycle=cycle)

        assert written
        assert written[-1] == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_write_records_the_held_setpoint_limit(self):
        """Tracking must see the replacement setpoint, not the original split."""
        mock_self = _make_offset_self(
            min_local_calibration=-5.0,
            max_local_calibration=5.0,
            current_temperature=30.0,
            last_calibration=0.0,
            calibration_in_reading=0.0,
            max_temp=30.0,
        )
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        mock_self.hvac_action = HVACAction.HEATING
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}

        async def refuse_offset(*_args, **_kwargs):
            return False

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(
                _PATCHES["set_calibration_offset"],
                autospec=True,
                side_effect=refuse_offset,
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 26.5,
                "local_temperature_calibration": -5.0,
                "local_temperature": 30.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert trv.hybrid_compensation_at_limit is not None
        assert trv.hybrid_compensation_at_limit.limit == pytest.approx(30.0)

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_pid_cycle_advances_the_integral_once(self):
        """A refused Hybrid write must reuse the first PID result of the cycle."""
        from custom_components.better_thermostat.utils.calibration.pid import (
            PIDState,
            build_pid_loop_key,
        )

        class _StateMgr:
            def __init__(self):
                self.pid = {}

            @property
            def state(self):
                return self

            def set_pid(self, key, pid):
                self.pid[key] = pid

            def reset_pid_states(self, prefix):
                return 0

        mock_self = _make_offset_self(
            min_local_calibration=-5.0,
            max_local_calibration=5.0,
            current_temperature=26.0,
            last_calibration=0.0,
            calibration_in_reading=0.0,
        )
        mock_self.unique_id = "uid"
        mock_self.contact_open = False
        mock_self.door_open = False
        mock_self.schedule_save_state = lambda: None
        mock_self.state_mgr = _StateMgr()
        mock_self.temperature_slope = None
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        mock_self.hvac_action = HVACAction.HEATING
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {
            **trv.advanced,
            "calibration": CalibrationOutput.HYBRID,
            "calibration_mode": CalibrationMode.PID_CALIBRATION,
        }
        loop_key = build_pid_loop_key(mock_self, "climate.trv1")
        mock_self.state_mgr.pid[loop_key] = PIDState(pid_integral=1.0)
        from custom_components.better_thermostat.calibration import BALANCE_STRATEGIES

        strategy = BALANCE_STRATEGIES[CalibrationMode.PID_CALIBRATION]
        calls = {"count": 0}
        original = strategy.compute

        def _count(bt_arg, entity_id):
            calls["count"] += 1
            return original(bt_arg, entity_id)

        async def refuse_offset(*_args, **_kwargs):
            return False

        object.__setattr__(strategy, "compute", _count)
        try:
            with (
                patch(
                    _PATCHES["get_calibration_offset"], autospec=True, return_value=0.0
                ),
                patch(
                    _PATCHES["set_calibration_offset"],
                    autospec=True,
                    side_effect=refuse_offset,
                ),
                patch(_PATCHES["set_temperature"], autospec=True),
                patch(_PATCHES["set_hvac_mode"], autospec=True),
                patch(_PATCHES["set_valve"], autospec=True, return_value=True),
                patch(
                    _PATCHES["override_set_hvac_mode"],
                    autospec=True,
                    return_value=False,
                ),
                patch(
                    _PATCHES["override_set_temperature"],
                    autospec=True,
                    return_value=False,
                ),
                patch(
                    "custom_components.better_thermostat.calibration.calibration_entity_disabled",
                    return_value=False,
                ),
                patch("asyncio.sleep", new=AsyncMock()),
                patch("custom_components.better_thermostat.utils.watcher.ir"),
            ):
                await control_trv(mock_self, "climate.trv1")
        finally:
            object.__setattr__(strategy, "compute", original)

        assert trv.hybrid_unlimited_offset is not None
        assert mock_self.state_mgr.pid[loop_key].pid_integral != pytest.approx(1.0)
        assert calls["count"] == 1

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_write_uses_the_reported_held_offset(self):
        """The replacement setpoint follows the offset the device reports."""
        mock_self = _make_offset_self(
            min_local_calibration=-5.0,
            max_local_calibration=5.0,
            current_temperature=26.0,
            last_calibration=-5.0,
            calibration_in_reading=0.0,
        )
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        mock_self.hvac_action = HVACAction.HEATING
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.hybrid_unlimited_offset = -6.5
        written = []

        async def refuse_offset(*_args, **_kwargs):
            return False

        async def capture_temperature(_self, _entity_id, temperature):
            written.append(temperature)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(
                _PATCHES["set_calibration_offset"],
                autospec=True,
                side_effect=refuse_offset,
            ),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=capture_temperature,
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 22.5,
                "local_temperature_calibration": -5.0,
                "local_temperature": 26.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert written
        assert written[-1] == pytest.approx(27.5)

    @pytest.mark.asyncio
    async def test_a_closed_offset_gate_still_pairs_the_hybrid_setpoint(self):
        """While the offset write is unconfirmed, the setpoint follows the held offset."""
        mock_self = _make_offset_self(
            min_local_calibration=-5.0,
            max_local_calibration=5.0,
            current_temperature=26.0,
            last_calibration=-5.0,
            calibration_in_reading=0.0,
            calibration_received=False,
        )
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        mock_self.hvac_action = HVACAction.HEATING
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.hybrid_unlimited_offset = -6.5
        written = []

        async def capture_temperature(_self, _entity_id, temperature):
            written.append(temperature)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=capture_temperature,
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 22.5,
                "local_temperature_calibration": -5.0,
                "local_temperature": 26.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert written
        assert written[-1] == pytest.approx(27.5)

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_write_keeps_the_setpoint_when_none_can_be_derived(
        self,
    ):
        mock_self = _make_offset_self()
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        written = []

        async def refuse_offset(*_args, **_kwargs):
            return False

        async def capture_temperature(_self, _entity_id, temperature):
            written.append(temperature)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(
                _PATCHES["set_calibration_offset"],
                autospec=True,
                side_effect=refuse_offset,
            ),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=capture_temperature,
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(
                "custom_components.better_thermostat.utils.controlling.hybrid_setpoint_for_held_offset",
                return_value=None,
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 22.5,
                "local_temperature_calibration": -5.0,
                "local_temperature": 26.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert written
        assert written[-1] == pytest.approx(22.5)

    @pytest.mark.asyncio
    async def test_a_deferred_hybrid_offset_write_sends_the_held_setpoint(self):
        mock_self = _make_offset_self(last_calibration=0.0)
        mock_self.hvac_action = HVACAction.HEATING
        mock_self.room_temperature = 19.5
        mock_self.heat_target_temperature = 21.0
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.HYBRID}
        trv.current_temperature = 26.0
        trv.calibration_in_reading = 0.0
        trv.min_local_calibration = -5.0
        trv.max_local_calibration = 5.0
        trv.last_write_monotonic["offset"] = mock_self.clock.monotonic()
        written = []

        async def capture_temperature(_self, _entity_id, temperature):
            written.append(temperature)
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["get_calibration_offset"], autospec=True, return_value=0.0),
            patch(_PATCHES["set_calibration_offset"], autospec=True, return_value=True),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=capture_temperature,
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_valve"], autospec=True, return_value=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            patch("custom_components.better_thermostat.utils.watcher.ir"),
        ):
            mock_convert.return_value = {
                "temperature": 22.5,
                "local_temperature_calibration": -5.0,
                "local_temperature": 26.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert written
        assert written[-1] == pytest.approx(27.5)

    @pytest.mark.asyncio
    async def test_hybrid_clears_limit_tracking_when_the_room_is_off_without_an_off_mode(
        self,
    ):
        """Room OFF still ends Hybrid tracking when the TRV has no OFF mode."""
        mock_self = _make_offset_self()
        mock_self.bt_hvac_mode = HVACMode.OFF
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration = CalibrationOutput.HYBRID
        trv.advanced = {
            **trv.advanced,
            "calibration": CalibrationOutput.HYBRID,
            "no_off_system_mode": True,
        }
        trv.calibration_offset_at_limit_reported = True
        trv.hybrid_compensation_at_limit = OffsetAtLimit(30.0, 0.0)

        def convert_with_hybrid_limit(*_args, **_kwargs):
            trv.hybrid_setpoint_limit = 30.0
            return {
                "temperature": 5.0,
                "local_temperature_calibration": -5.0,
                "local_temperature": 20.0,
                "system_mode": None,
            }

        cycle = (
            make_snapshot(
                hvac_mode=CoreHvacMode.OFF,
                trvs={"climate.trv1": TrvReported(entity_id="climate.trv1")},
            ),
            DesiredState(
                call_for_heat=False,
                heating_blocked_by=HeatingBlock.HVAC_OFF,
                trvs={
                    "climate.trv1": TrvDesired(
                        entity_id="climate.trv1",
                        hvac_mode=CoreHvacMode.OFF,
                        setpoint=5.0,
                    )
                },
            ),
        )
        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await _run_offset_cycle(
                mock_self,
                desired_offset=-5.0,
                reported_offset=-5.0,
                system_mode=None,
                convert_side_effect=convert_with_hybrid_limit,
                cycle=cycle,
            )

        assert not trv.calibration_offset_at_limit_reported
        assert trv.hybrid_compensation_at_limit is None

    @pytest.mark.asyncio
    async def test_a_disabled_calibration_entity_is_not_pursued_until_enabled(self):
        """A calibration entity disabled in Home Assistant is no offset channel.

        Disabling lasts until the user acts, so the cycle neither reads nor
        writes the offset and takes no write slot for it. Once the entity
        is enabled again, the next cycle writes the offset.
        """
        mock_self = _make_offset_self()
        captured: list[str | None] = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: (
                (coro.close(), captured.append(name)) and Mock()
            )
        )
        offset_entity = "number.trv1_offset"
        disabled = make_entity_registry(
            make_registry_entry(
                offset_entity, disabled_by=er.RegistryEntryDisabler.USER
            )
        )
        enabled = make_entity_registry(make_registry_entry(offset_entity))

        with patch(f"{_HELPERS}.er.async_get", return_value=disabled):
            for _ in range(3):
                mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
                set_calibration_offset, get_offset = await _run_offset_cycle(
                    mock_self, desired_offset=-2.0, reported_offset=0.0
                )
                set_calibration_offset.assert_not_awaited()
                get_offset.assert_not_called()
        assert "offset" not in mock_self.real_trvs["climate.trv1"].last_write_monotonic
        assert "bt_budget_retry_climate.trv1" not in captured

        with patch(f"{_HELPERS}.er.async_get", return_value=enabled):
            set_calibration_offset, _ = await _run_offset_cycle(
                mock_self, desired_offset=-2.0, reported_offset=0.0
            )
        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", -2.0)

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_no_offset_is_written_once_the_devices_are_released(self, scope):
        """A release that comes in while the offset is read stops its write.

        The cycle decided before the release, and the devices are the
        user's from the release on.
        """
        mock_self = _make_offset_self(calibration_received=True, last_calibration=0.0)

        def release():
            release_device(mock_self, "climate.trv1", scope)

        set_calibration_offset, get_offset = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=0.0, on_offset_read=release
        )

        get_offset.assert_called_once()
        set_calibration_offset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unconfirmed_offset_is_written_once_the_report_confirms(self):
        """An unacknowledged write leaves the channel open.

        The device reports exactly what it was last told, so nothing is
        in flight; the pending intent must reach it.
        """
        mock_self = _make_offset_self(calibration_received=False, last_calibration=0.0)

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=0.0
        )

        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", -2.0)

    @pytest.mark.asyncio
    async def test_write_arms_the_confirmation_watchdog(self):
        """A write closes the gate and schedules the release that reopens it."""
        mock_self = _make_offset_self(calibration_received=False, last_calibration=0.0)
        tasks: list[str | None] = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: (
                (coro.close(), tasks.append(name)) and Mock()
            )
        )

        await _run_offset_cycle(mock_self, desired_offset=-2.0, reported_offset=0.0)

        assert mock_self.real_trvs["climate.trv1"].calibration_received is False
        assert "bt_check_calibration_climate.trv1" in tasks

    @pytest.mark.asyncio
    async def test_silently_dropped_write_is_reasserted_every_released_cycle(self):
        """A device that keeps reporting the old offset is written to again.

        The divergence arm never wedges: each cycle that finds the gate
        open and the report away from the command re-sends the command.
        """
        mock_self = _make_offset_self(calibration_received=True, last_calibration=0.0)
        set_calibration_offset = _accepted_write(mock_self)

        for _ in range(3):
            mock_self.real_trvs["climate.trv1"].calibration_received = True
            await _run_offset_cycle(
                mock_self,
                desired_offset=-2.0,
                reported_offset=0.0,
                set_calibration_offset=set_calibration_offset,
            )
            mock_self.clock.advance(31.0)

        assert set_calibration_offset.await_count == 3

    @pytest.mark.asyncio
    async def test_converged_offset_is_not_rewritten(self):
        """Intent, command and report agreeing produces no write."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-2.0,
            last_calibration_requested=-2.0,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=-2.0
        )

        set_calibration_offset.assert_not_awaited()
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True

    @pytest.mark.asyncio
    async def test_declared_clamp_is_not_rewritten(self):
        """An adapter clamp the device honours is convergence, not a miss.

        The device holds the clamped command it was given, so the intent
        that exceeded its range must not be re-sent on every cycle.
        """
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-3.0,
            last_calibration_requested=-5.0,
        )
        set_calibration_offset = AsyncMock(return_value=True)

        for _ in range(5):
            await _run_offset_cycle(
                mock_self,
                desired_offset=-5.0,
                reported_offset=-3.0,
                set_calibration_offset=set_calibration_offset,
            )
            mock_self.clock.advance(31.0)

        set_calibration_offset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_new_intent_past_a_clamp_is_written_once(self):
        """A changed intent still reaches a device resting at its clamp."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-3.0,
            last_calibration_requested=-5.0,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-6.0, reported_offset=-3.0
        )

        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", -6.0)

    @pytest.mark.asyncio
    async def test_dropped_write_is_reasserted_against_an_unchanged_intent(self):
        """The report, not the intent, decides whether the command arrived."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-2.0,
            last_calibration_requested=-2.0,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=0.0
        )

        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", -2.0)

    @pytest.mark.asyncio
    async def test_report_beyond_a_step_counts_as_diverged(self):
        """On a fine grid a small deviation is already a lost write."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-2.0,
            last_calibration_requested=-2.0,
            local_calibration_step=0.1,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=-1.7
        )

        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", -2.0)

    @pytest.mark.asyncio
    async def test_report_within_a_step_counts_as_confirmed(self):
        """On a coarse grid a whole step of deviation is still the command."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-2.0,
            last_calibration_requested=-2.0,
            local_calibration_step=1.0,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=-3.0
        )

        set_calibration_offset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_report_one_step_below_the_command_is_not_rewritten(self):
        """A truncated offset count is the command, not a dropped write.

        A value written as 6.3 arrives as ``int(6.3 / 0.1) == 62`` counts
        on a 0.1 K device, so it holds and reports 6.2 for as long as the
        intent stands. Rewriting it would send the same command every
        cycle and wait out the confirmation window each time.
        """
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=6.3,
            last_calibration_requested=6.3,
            local_calibration_step=0.1,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=6.3, reported_offset=6.2
        )

        set_calibration_offset.assert_not_awaited()
        assert mock_self.real_trvs["climate.trv1"].calibration_received is True

    @pytest.mark.asyncio
    async def test_report_two_steps_below_the_command_is_rewritten(self):
        """Two steps of distance is a dropped write on a 0.1 K grid."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=6.3,
            last_calibration_requested=6.3,
            local_calibration_step=0.1,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=6.3, reported_offset=6.1
        )

        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", 6.3)

    @pytest.mark.asyncio
    async def test_failed_write_keeps_the_gate_open_and_retries(self):
        """A write the adapter refused arms nothing and is retried."""
        mock_self = _make_offset_self(calibration_received=True, last_calibration=0.0)
        tasks: list[str | None] = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: (
                (coro.close(), tasks.append(name)) and Mock()
            )
        )
        set_calibration_offset = AsyncMock(return_value=False)

        await _run_offset_cycle(
            mock_self,
            desired_offset=-2.0,
            reported_offset=0.0,
            set_calibration_offset=set_calibration_offset,
        )

        assert mock_self.real_trvs["climate.trv1"].calibration_received is True
        assert not [
            name for name in tasks if (name or "").startswith("bt_check_calibration")
        ]

        mock_self.clock.advance(31.0)
        await _run_offset_cycle(
            mock_self,
            desired_offset=-2.0,
            reported_offset=0.0,
            set_calibration_offset=set_calibration_offset,
        )

        assert set_calibration_offset.await_count == 2

    @pytest.mark.asyncio
    async def test_no_calibration_mode_leaves_the_channel_alone(self):
        """NO_CALIBRATION reads no offset, writes none and arms nothing."""
        mock_self = _make_offset_self(
            calibration_received=False,
            last_calibration=0.0,
            advanced={
                "calibration_mode": CalibrationMode.NO_CALIBRATION,
                "calibration": CalibrationOutput.LOCAL_BASED,
                "no_off_system_mode": False,
            },
        )
        tasks: list[str | None] = []
        mock_self.task_manager.create_task = Mock(
            side_effect=lambda coro, name=None: (
                (coro.close(), tasks.append(name)) and Mock()
            )
        )

        set_calibration_offset, get_offset = await _run_offset_cycle(
            mock_self, desired_offset=-2.0, reported_offset=0.0
        )

        set_calibration_offset.assert_not_awaited()
        get_offset.assert_not_awaited()
        assert not [
            name for name in tasks if (name or "").startswith("bt_check_calibration")
        ]

    @pytest.mark.asyncio
    async def test_off_mode_leaves_the_channel_alone(self):
        """An OFF TRV keeps its offset even when the report diverged."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=-2.0,
            last_calibration_requested=-2.0,
        )

        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self,
            desired_offset=-2.0,
            reported_offset=0.0,
            system_mode=HVACMode.OFF,
        )

        set_calibration_offset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_declared_step_finer_than_the_reported_grid_converges(self):
        """A device rounding coarser than it declares is written once.

        The device declares a 0.01 K offset step but publishes its offset
        on a 0.05 K grid. Half the declared step is narrower than that
        grid, so without the floor every cycle would read the rounding as
        a divergence and re-assert the same command forever.
        """
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=0.0,
            last_calibration_requested=0.0,
            local_calibration_step=0.01,
        )
        reported = {"value": 0.0}

        async def _write_and_round(_self, entity_id, calibration_offset):
            """Take the command and publish it on the device's own grid."""
            trv = mock_self.real_trvs[entity_id]
            trv.last_calibration = calibration_offset
            trv.last_calibration_requested = calibration_offset
            reported["value"] = round(round(calibration_offset / 0.05) * 0.05, 6)
            return True

        set_calibration_offset = AsyncMock(side_effect=_write_and_round)
        for _ in range(20):
            mock_self.real_trvs["climate.trv1"].calibration_received = True
            await _run_offset_cycle(
                mock_self,
                desired_offset=-2.32,
                reported_offset=reported["value"],
                set_calibration_offset=set_calibration_offset,
            )
            mock_self.clock.advance(31.0)

        assert set_calibration_offset.await_count == 1

    @pytest.mark.asyncio
    async def test_each_write_arms_a_watchdog_for_its_own_command(self):
        """Every accepted write takes the next generation."""
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=0.0,
            last_calibration_requested=0.0,
        )
        watchdog = Mock(return_value=None)

        with patch(f"{_CTRL}.check_calibration", new=watchdog):
            for _ in range(3):
                mock_self.real_trvs["climate.trv1"].calibration_received = True
                await _run_offset_cycle(
                    mock_self, desired_offset=-2.0, reported_offset=0.0
                )
                mock_self.clock.advance(31.0)

        assert [call.args[2] for call in watchdog.call_args_list] == [1, 2, 3]
        assert mock_self.real_trvs["climate.trv1"].calibration_write_generation == 3

    @pytest.mark.asyncio
    async def test_a_superseded_watchdog_does_not_reopen_the_gate(self):
        """The gate stays closed while the newest command is unconfirmed.

        A control cycle can confirm a command in-cycle and immediately
        write a newer one, leaving the earlier watchdog winding down. Its
        release must not open the channel for the write still in flight.
        """
        mock_self = _make_offset_self(
            calibration_received=False,
            last_calibration=-2.0,
            last_calibration_requested=-2.0,
        )
        trv = mock_self.real_trvs["climate.trv1"]
        trv.calibration_write_generation = 1
        earlier_watchdog = check_calibration(mock_self, "climate.trv1", 1)

        # The cycle confirms -2.0 and writes -3.0, arming the newer watchdog.
        set_calibration_offset, _ = await _run_offset_cycle(
            mock_self, desired_offset=-3.0, reported_offset=-2.0
        )

        set_calibration_offset.assert_awaited_once_with(mock_self, "climate.trv1", -3.0)
        assert trv.calibration_received is False
        assert trv.calibration_write_generation == 2

        with patch(f"{_CTRL}.get_calibration_offset", autospec=True, return_value=-2.0):
            assert await earlier_watchdog is True

        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.calibration_received is False


SELECT_CALIBRATION_ENTITY = "select.trv1_calibration"
# A calibration select on a 3 K grid: an offset between two options reaches
# the device as the nearer one.
SELECT_OPTIONS = ["-6.0k", "-3.0k", "0.0k", "3.0k", "6.0k"]


class _SnappingSelect:
    """A calibration select that holds exactly the option it was handed."""

    def __init__(self, selected="0.0k"):
        """Start the entity on the option it currently holds.

        Parameters
        ----------
        selected : str
            Option the entity holds before the first write.
        """
        self.selected = selected
        self.written = []

    @property
    def reported(self):
        """Return the offset in Kelvin the entity publishes."""
        return float(self.selected.replace("k", ""))

    def state(self):
        """Return the entity state the adapter reads its options off."""
        return State(
            SELECT_CALIBRATION_ENTITY, self.selected, {"options": list(SELECT_OPTIONS)}
        )

    async def async_call(self, domain, service, data, **kwargs):
        """Apply a select_option call and ignore every other service.

        Parameters
        ----------
        domain : str
            Service domain of the call.
        service : str
            Service name within that domain.
        data : dict
            Service data; carries the option for a select_option call.
        **kwargs : dict
            Blocking and context arguments the caller passes on.
        """
        if domain == "select" and service == "select_option":
            self.written.append(data["option"])
            self.selected = data["option"]


class TestSnappingSelectOffsetConverges:
    """A device that snaps the offset onto its own option list settles.

    The adapter, not the device, decides which option carries the offset,
    so the command the gate confirms against is the option's value. The
    intent stays what the cycle asked for, so an unchanged intent does not
    re-arm the write once the device holds the snapped option.
    """

    def _wire(self, device):
        """Return a thermostat whose calibration entity is ``device``.

        Parameters
        ----------
        device : _SnappingSelect
            The calibration select standing in for the TRV's offset channel.

        Returns
        -------
        Mock
            A stand-in for the Better Thermostat climate entity instance.
        """
        mock_self = _make_offset_self(
            calibration_received=True,
            last_calibration=0.0,
            last_calibration_requested=0.0,
            local_temperature_calibration_entity=SELECT_CALIBRATION_ENTITY,
            # A select publishes no step, so discovery falls back to 1.0.
            local_calibration_step=1.0,
        )
        mock_self.real_trvs["climate.trv1"].adapter = generic
        trv_state = mock_self.hass.states.get.return_value
        mock_self.hass.states.get.side_effect = lambda entity_id: (
            device.state() if entity_id == SELECT_CALIBRATION_ENTITY else trv_state
        )
        mock_self.hass.services.async_call = AsyncMock(side_effect=device.async_call)
        return mock_self

    @pytest.mark.asyncio
    async def test_the_snapped_option_is_written_once(self):
        """Five cycles against a device holding the snapped option write once."""
        device = _SnappingSelect()
        mock_self = self._wire(device)
        trv = mock_self.real_trvs["climate.trv1"]
        # The real write path: the delegate records the intent and the
        # adapter the command.
        set_calibration_offset = AsyncMock(side_effect=delegate.set_calibration_offset)

        for _ in range(5):
            # The watchdog releases the gate at the end of its window.
            trv.calibration_received = True
            await _run_offset_cycle(
                mock_self,
                desired_offset=-2.0,
                reported_offset=device.reported,
                set_calibration_offset=set_calibration_offset,
            )
            mock_self.clock.advance(31.0)

        assert device.written == ["-3.0k"]
        assert trv.last_calibration == -3.0
        assert trv.last_calibration_requested == -2.0

    @pytest.mark.asyncio
    async def test_a_new_intent_still_reaches_the_device(self):
        """A cycle asking for another option writes it."""
        device = _SnappingSelect()
        mock_self = self._wire(device)
        trv = mock_self.real_trvs["climate.trv1"]
        set_calibration_offset = AsyncMock(side_effect=delegate.set_calibration_offset)

        for desired in (-2.0, 2.0):
            trv.calibration_received = True
            await _run_offset_cycle(
                mock_self,
                desired_offset=desired,
                reported_offset=device.reported,
                set_calibration_offset=set_calibration_offset,
            )
            mock_self.clock.advance(31.0)

        assert device.written == ["-3.0k", "3.0k"]


# ---------------------------------------------------------------------------
# Echo bookkeeping across control cycles
# ---------------------------------------------------------------------------


class TestEchoSetpointBookkeeping:
    """The writes a device may still echo follow the control cycle."""

    @pytest.mark.asyncio
    async def test_the_writes_since_the_confirmed_one_are_remembered(self):
        """A confirmed write and the one after it are both remembered.

        The cycle writes 26.0 and the device confirms it, so 26.0 becomes the
        confirmed setpoint and the write list empties. The next cycle writes
        25.0; a device that holds on to 26.0 then reports a value BT wrote,
        so 26.0 stays known next to the new command.
        """
        trv_attrs = {"temperature": 20.0}
        mock_self = _make_mock_self(trv_state=HVACMode.HEAT, trv_attrs=trv_attrs)
        trv = mock_self.real_trvs["climate.trv1"]

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 26.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")
            assert trv.echo_setpoint_values() == [26.0]

            trv_attrs["temperature"] = 26.0
            await check_target_temperature(
                mock_self, "climate.trv1", trv.last_setpoint_write_id, 26.0
            )
            assert trv.confirmed_setpoint == 26.0
            assert trv.echo_setpoint_values() == []

            mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
            mock_convert.return_value = {
                "temperature": 25.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert trv.commanded_setpoint == 25.0
        assert trv.confirmed_setpoint == 26.0
        assert trv.echo_setpoint_values() == [25.0]

    @pytest.mark.asyncio
    async def test_each_write_in_a_cycle_takes_a_rising_id(self):
        """The id the watchdog captures is the one of the write it follows."""
        trv_attrs = {"temperature": 20.0}
        mock_self = _make_mock_self(trv_state=HVACMode.HEAT, trv_attrs=trv_attrs)
        trv = mock_self.real_trvs["climate.trv1"]

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 23.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")
            # The watchdog task is created inside that cycle, so this is the
            # id it reads at entry.
            awaited_write_id = trv.last_setpoint_write_id

            for value in (24.0, 25.0):
                mock_self.clock.advance(SETPOINT_RETRY_BACKOFF_MAX_S + 1)
                mock_convert.return_value = {
                    "temperature": value,
                    "system_mode": HVACMode.HEAT,
                }
                await control_trv(mock_self, "climate.trv1")

        assert trv.echo_setpoint_values() == [23.0, 24.0, 25.0]
        assert trv.last_setpoint_write_id > awaited_write_id

    @pytest.mark.asyncio
    async def test_the_value_the_delegate_sends_is_the_one_remembered(self):
        """Only the value on the device's grid may echo.

        The cycle asks for 20.7 on a device with a 0.5 step; 20.5 is what
        goes out and what the device can report back.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        trv = mock_self.real_trvs["climate.trv1"]
        trv.target_temp_step = 0.5
        trv.adapter = MagicMock()
        trv.adapter.set_temperature = AsyncMock(return_value=True)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.7,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        trv.adapter.set_temperature.assert_awaited_once_with(
            mock_self, "climate.trv1", pytest.approx(20.5)
        )
        assert trv.commanded_setpoint == pytest.approx(20.5)
        assert trv.echo_setpoint_values() == [pytest.approx(20.5)]


# ---------------------------------------------------------------------------
# Setpoint watchdogs across a failing write
# ---------------------------------------------------------------------------


def _collect_setpoint_watchdogs(mock_self):
    """Keep the setpoint watchdogs a cycle starts and close every other task."""
    watchdogs = []

    def _create_task(coro, **kwargs):
        if kwargs.get("name", "").startswith("bt_check_target_temp_"):
            watchdogs.append(coro)
            return Mock()
        return _close_coro(coro)

    mock_self.task_manager = Mock(create_task=Mock(side_effect=_create_task))
    return watchdogs


def _watched_write(watchdog):
    """The write id and setpoint a watchdog was started for."""
    arguments = watchdog.cr_frame.f_locals
    return arguments["write_id"], arguments["setpoint"]


class TestSetpointWatchdogAcrossAFailingWrite:
    """The newest setpoint write always has a watchdog of its own."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", [HomeAssistantError, ServiceValidationError])
    async def test_a_write_that_raises_is_still_watched(self, error):
        """A write whose service call raises still releases the channel.

        The cycle writes 23.0; the next writes 24.0 and the call raises, yet
        the device takes the value. The 24.0 write is watched like any other,
        so the device's report of it releases ``target_temperature_received`` and
        the next cycle, finding 24.0 in place, leaves the channel open.
        """
        trv_attrs = {"temperature": 20.0}
        mock_self = _make_mock_self(trv_state=HVACMode.HEAT, trv_attrs=trv_attrs)
        trv = mock_self.real_trvs["climate.trv1"]
        watchdogs = _collect_setpoint_watchdogs(mock_self)
        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(
                _PATCHES["set_temperature"],
                autospec=True,
                side_effect=[None, error("device timed out")],
            ) as set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 23.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

            mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
            mock_convert.return_value = {
                "temperature": 24.0,
                "system_mode": HVACMode.HEAT,
            }
            with pytest.raises(error):
                await control_trv(mock_self, "climate.trv1")

            assert [_watched_write(watchdog) for watchdog in watchdogs][-1] == (
                trv.last_setpoint_write_id,
                24.0,
            )

            trv_attrs["temperature"] = 24.0
            for watchdog in watchdogs:
                await watchdog
            assert trv.target_temperature_received is True

            mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
            await control_trv(mock_self, "climate.trv1")

        assert set_temperature.await_count == 2
        trv = mock_self.real_trvs["climate.trv1"]
        assert trv.target_temperature_received is True
        assert trv.confirmed_setpoint == 24.0

    @pytest.mark.asyncio
    async def test_a_successful_write_is_watched_once(self):
        """A write that goes out starts exactly one watchdog, for its own id."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        trv = mock_self.real_trvs["climate.trv1"]
        watchdogs = _collect_setpoint_watchdogs(mock_self)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 23.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        assert [_watched_write(watchdog) for watchdog in watchdogs] == [
            (trv.last_setpoint_write_id, 23.0)
        ]
        for watchdog in watchdogs:
            watchdog.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("max_temp", "intent", "sent", "remembered"),
        [
            # The intent is put onto the device's grid and inside its range
            # before the write, so the intent and the value sent are one
            # entry.
            pytest.param(30.0, 20.7, 20.5, [22.0, 20.5], id="rounded_onto_the_grid"),
            pytest.param(
                25.0, 27.0, 25.0, [22.0, 25.0], id="clamped_to_the_device_maximum"
            ),
        ],
    )
    async def test_the_value_a_failed_write_sent_is_remembered(
        self, max_temp, intent, sent, remembered
    ):
        """The value a write sent is a known write whether or not its call raises.

        After a write of 22.0, the cycle asks for ``intent`` on a device with
        a 0.5 step and a maximum of ``max_temp``; the delegate sends ``sent``
        and the call raises. The value sent is remembered and watched under its own id, so a report of it after a later write
        of 21.0 is BT's own write coming back, not a knob turn.
        """
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        mock_self.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        trv = mock_self.real_trvs["climate.trv1"]
        trv.target_temp_step = 0.5
        trv.max_temp = max_temp

        async def _refuse_the_sent_value(_self, _entity_id, temperature):
            if temperature == sent:
                raise ServiceValidationError("refused")
            return True

        trv.adapter = MagicMock()
        trv.adapter.set_temperature = AsyncMock(side_effect=_refuse_the_sent_value)
        watchdogs = _collect_setpoint_watchdogs(mock_self)

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

            mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
            mock_convert.return_value = {
                "temperature": intent,
                "system_mode": HVACMode.HEAT,
            }
            with pytest.raises(ServiceValidationError):
                await control_trv(mock_self, "climate.trv1")
            echo_after_the_failed_write = trv.echo_setpoint_values()
            watched_after_the_failed_write = _watched_write(watchdogs[-1])
            id_after_the_failed_write = trv.last_setpoint_write_id

            mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
            mock_convert.return_value = {
                "temperature": 21.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        for watchdog in watchdogs:
            watchdog.close()
        report = resolve_inbound_setpoint(
            mock_self,
            State("climate.trv1", HVACMode.HEAT, {"temperature": sent}),
            keys=("temperature",),
            known_values=(
                trv.commanded_setpoint,
                trv.confirmed_setpoint,
                *trv.echo_setpoint_values(),
            ),
            step=0.5,
            log_source="test",
        )

        assert echo_after_the_failed_write == pytest.approx(remembered)
        assert watched_after_the_failed_write == (
            id_after_the_failed_write,
            pytest.approx(sent),
        )
        assert report is not None
        assert report.is_echo is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "first_write_applied",
        [False, True],
        ids=["first_write_lost", "first_write_applied"],
    )
    async def test_ramses_bounds_change_during_retry_recovers(
        self, first_write_applied
    ):
        """A withheld retry must recover without losing earlier write history."""
        entity_id = "climate.trv1"
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT, trv_attrs={"temperature": 20.0}
        )
        trv = mock_self.real_trvs[entity_id]
        trv.integration = "ramses_cc"
        trv.adapter = ramses_cc
        trv.target_temp_step = 0.5

        mock_self.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_self.hass.services.has_service.return_value = True

        min_temp = 5.0
        device_setpoint = 20.0
        service_setpoints = []

        def zone_state():
            return State(
                entity_id,
                HVACMode.HEAT,
                {
                    "temperature": device_setpoint,
                    "zone_index": 0,
                    "config": {"min_temp": 5.0, "max_temp": 35.0},
                    "setpoint_bounds": {"min_temp": min_temp, "max_temp": 30.0},
                    "target_temp_step": 0.5,
                },
            )

        mock_self.hass.states.get.side_effect = lambda _: zone_state()

        async def write_service(domain, service, data, **kwargs):
            nonlocal device_setpoint

            assert domain == "ramses_cc"
            assert service == "set_zone_mode"
            assert data["entity_id"] == entity_id

            setpoint = data["setpoint"]
            service_setpoints.append(setpoint)

            if len(service_setpoints) == 1:
                if first_write_applied:
                    device_setpoint = setpoint
                raise HomeAssistantError("Service response lost")

            device_setpoint = setpoint

        mock_self.hass.services.async_call = AsyncMock(side_effect=write_service)

        async def fast_sleep(_seconds):
            nonlocal min_temp

            # The controller changes its bounds during retry backoff.
            if service_setpoints == [6.0]:
                min_temp = 7.0

        watchdogs = _collect_setpoint_watchdogs(mock_self)
        registry = make_entity_registry(
            make_registry_entry(entity_id, platform="ramses_cc")
        )

        with (
            patch.object(er, "async_get", return_value=registry),
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock(side_effect=fast_sleep)),
        ):
            mock_convert.return_value = {
                "temperature": 6.0,
                "system_mode": HVACMode.HEAT,
            }

            # First attempt fails; retry is withheld at the new 7°C minimum.
            await control_trv(mock_self, entity_id)

            assert min_temp == 7.0
            assert service_setpoints == [6.0]
            assert device_setpoint == (6.0 if first_write_applied else 20.0)
            assert trv.commanded_setpoint == 6.0
            assert trv.echo_setpoint_values() == [6.0]
            assert len(watchdogs) == 1
            assert _watched_write(watchdogs[0])[1] == 6.0

            # The next control cycle recalculates against the new bounds.
            mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
            await control_trv(mock_self, entity_id)

            assert service_setpoints == [6.0, 7.0]
            assert trv.commanded_setpoint == 7.0
            assert device_setpoint == 7.0
            assert len(watchdogs) == 2
            assert _watched_write(watchdogs[1]) == (trv.last_setpoint_write_id, 7.0)

            # The earlier, possibly delivered 6°C command remains known.
            report = resolve_inbound_setpoint(
                mock_self,
                State(entity_id, HVACMode.HEAT, {"temperature": 6.0}),
                keys=("temperature",),
                known_values=(
                    trv.commanded_setpoint,
                    trv.confirmed_setpoint,
                    *trv.echo_setpoint_values(),
                ),
                step=0.5,
                log_source="test",
            )
            assert report is not None
            assert report.is_echo is True

            # The old watchdog yields to the newer command.
            await watchdogs[0]

            # The new watchdog confirms the actual 7°C device state.
            await watchdogs[1]

            assert trv.target_temperature_received is True
            assert trv.confirmed_setpoint == 7.0


# ---------------------------------------------------------------------------
# HomematicIP write pacing
# ---------------------------------------------------------------------------


def _paced_trv(entity_id, *, homematicip):
    """Return a TRV holding 20 °C whose config marks it HomematicIP or not."""
    return trv_record(
        entity_id=entity_id,
        ignore_trv_states=False,
        hvac_modes=[HVACMode.HEAT, HVACMode.OFF],
        min_temp=5.0,
        max_temp=30.0,
        commanded_setpoint=20.0,
        last_hvac_mode=HVACMode.HEAT,
        hvac_mode=HVACMode.HEAT,
        advanced={
            "calibration_mode": CalibrationMode.NO_CALIBRATION,
            "calibration": CalibrationOutput.TARGET_TEMP_BASED,
            "no_off_system_mode": False,
            CONF_HOMEMATICIP: homematicip,
        },
    )


class TestHomematicIPWritePacing:
    """A HomematicIP head is written at its own pace, the others at theirs."""

    PLAIN = "climate.plain"
    HMIP = "climate.hmip"
    HMIP_PEER = "climate.hmip_peer"

    @pytest.fixture(autouse=True)
    def _close_unrun_retries(self):
        """Close the budget retries a test leaves without running them."""
        self._retries = []
        yield
        for coro, _name, _task in self._retries:
            coro.close()

    def _room(self, heads):
        """Return a thermostat driving ``heads`` (entity id -> homematicip).

        Each head holds 20 °C and takes every setpoint written to it. Only
        the budget retries the cycles queue are kept, for the test to run,
        each with the task handle it was given; every other task a cycle
        creates, such as a confirmation watchdog, is closed at once.
        """
        real_trvs = {
            entity_id: _paced_trv(entity_id, homematicip=flag)
            for entity_id, flag in heads.items()
        }
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs=real_trvs,
        )
        self._states = {
            entity_id: State(entity_id, HVACMode.HEAT, {"temperature": 20.0})
            for entity_id in heads
        }
        mock_self.hass.states.get.side_effect = self._states.get
        created = self._retries

        def _capture(coro, name=None, **kwargs):
            task = Mock()
            if (name or "").startswith("bt_budget_retry_"):
                created.append((coro, name, task))
            else:
                coro.close()
            return task

        mock_self.task_manager = Mock(create_task=Mock(side_effect=_capture))
        mock_self.last_user_change_monotonic = None
        return mock_self, created

    async def _cycle(self, mock_self, entity_ids, target, written):
        """Run one control cycle over ``entity_ids`` asking for ``target``."""

        async def _record(_self, entity_id, value):
            written.append((entity_id, value))
            self._states[entity_id] = State(
                entity_id, HVACMode.HEAT, {"temperature": value}
            )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True, side_effect=_record),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": target,
                "system_mode": HVACMode.HEAT,
            }
            for entity_id in entity_ids:
                await control_trv(mock_self, entity_id)

    @staticmethod
    async def _retry_delays(created, entity_id):
        """Run the budget retries queued for ``entity_id``; return their waits.

        A retry whose task was cancelled never wakes, so it is not run.
        """
        delays = []

        async def _sleep(_hass, seconds):
            delays.append(seconds)

        for coro, name, task in created:
            if name == f"bt_budget_retry_{entity_id}" and not task.cancel.called:
                with patch(
                    f"{_CTRL}.wait_for_ha_timer", new=AsyncMock(side_effect=_sleep)
                ):
                    await coro
            else:
                coro.close()
        created.clear()
        return delays

    @pytest.mark.asyncio
    async def test_a_mixed_room_paces_only_the_homematicip_head(self):
        """The plain head follows the normal pace, the HomematicIP head its own.

        A new target half a minute after the last write reaches the plain
        head at once. The HomematicIP head receives it only once its own
        interval has passed: the write is deferred, not dropped, and the
        retry queued for it wakes when the interval opens.
        """
        mock_self, created = self._room({self.PLAIN: False, self.HMIP: True})
        heads = [self.PLAIN, self.HMIP]
        written: list[tuple[str, float]] = []

        await self._cycle(mock_self, heads, 22.0, written)
        assert written == [(self.PLAIN, 22.0), (self.HMIP, 22.0)]
        await self._retry_delays(created, self.HMIP)

        mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)
        written.clear()
        await self._cycle(mock_self, heads, 23.0, written)
        assert written == [(self.PLAIN, 23.0)]
        delays = await self._retry_delays(created, self.HMIP)
        assert delays == [
            pytest.approx(HOMEMATICIP_MIN_WRITE_INTERVAL_S - MIN_WRITE_INTERVAL_S - 1)
        ]
        assert mock_self.control_queue_task.get_nowait() is mock_self

        mock_self.clock.advance(delays[0])
        written.clear()
        await self._cycle(mock_self, [self.HMIP], 23.0, written)
        assert written == [(self.HMIP, 23.0)]

    @pytest.mark.asyncio
    async def test_an_all_homematicip_room_is_paced_per_head(self):
        """Every HomematicIP head waits its own interval between writes."""
        mock_self, created = self._room({self.HMIP: True, self.HMIP_PEER: True})
        heads = [self.HMIP, self.HMIP_PEER]
        written: list[tuple[str, float]] = []

        await self._cycle(mock_self, heads, 22.0, written)
        mock_self.clock.advance(HOMEMATICIP_MIN_WRITE_INTERVAL_S - 1)
        await self._cycle(mock_self, heads, 23.0, written)
        assert written == [(self.HMIP, 22.0), (self.HMIP_PEER, 22.0)]

        mock_self.clock.advance(1)
        await self._cycle(mock_self, heads, 23.0, written)
        assert written[2:] == [(self.HMIP, 23.0), (self.HMIP_PEER, 23.0)]
        await self._retry_delays(created, "")

    @pytest.mark.asyncio
    async def test_a_user_change_reaches_the_homematicip_head_at_the_normal_pace(self):
        """The user's own change is written within the normal interval.

        A minute after the last write the user sets a new target, and the
        HomematicIP head receives it at once. The controller's next
        recomputation a minute later waits for the head's own interval again.
        """
        mock_self, created = self._room({self.HMIP: True})
        written: list[tuple[str, float]] = []

        await self._cycle(mock_self, [self.HMIP], 22.0, written)
        mock_self.clock.advance(60.0)
        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        await self._cycle(mock_self, [self.HMIP], 23.0, written)
        assert written == [(self.HMIP, 22.0), (self.HMIP, 23.0)]
        await self._retry_delays(created, "")

        mock_self.clock.advance(60.0)
        await self._cycle(mock_self, [self.HMIP], 23.5, written)
        assert written[2:] == []
        delays = await self._retry_delays(created, self.HMIP)
        assert delays == [pytest.approx(HOMEMATICIP_MIN_WRITE_INTERVAL_S - 60.0)]

    @pytest.mark.asyncio
    async def test_a_second_user_change_waits_for_the_normal_spacing(self):
        """Two user changes ten seconds apart coalesce on the normal spacing.

        The second change is deferred, not lost: it lands once the normal
        interval after the first write has passed.
        """
        mock_self, created = self._room({self.HMIP: True})
        written: list[tuple[str, float]] = []

        await self._cycle(mock_self, [self.HMIP], 22.0, written)
        mock_self.clock.advance(60.0)
        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        await self._cycle(mock_self, [self.HMIP], 23.0, written)
        await self._retry_delays(created, "")

        mock_self.clock.advance(10.0)
        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        await self._cycle(mock_self, [self.HMIP], 24.0, written)
        assert written == [(self.HMIP, 22.0), (self.HMIP, 23.0)]
        delays = await self._retry_delays(created, self.HMIP)
        assert delays == [pytest.approx(MIN_WRITE_INTERVAL_S - 10.0)]

        mock_self.clock.advance(delays[0])
        await self._cycle(mock_self, [self.HMIP], 24.0, written)
        assert written[2:] == [(self.HMIP, 24.0)]

    @pytest.mark.asyncio
    async def test_a_user_change_brings_a_pending_retry_forward(self):
        """A retry queued at the HomematicIP pace yields to a user change.

        Ten seconds after the last write the controller asks for a new
        target and is deferred for the rest of the head's own interval.
        Five seconds later the user sets a target; the retry must wake once
        the normal spacing has passed, not when the controller's slot opens.
        """
        mock_self, created = self._room({self.HMIP: True})
        written: list[tuple[str, float]] = []

        await self._cycle(mock_self, [self.HMIP], 22.0, written)
        await self._retry_delays(created, "")

        mock_self.clock.advance(10.0)
        await self._cycle(mock_self, [self.HMIP], 23.0, written)
        mock_self.clock.advance(5.0)
        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        await self._cycle(mock_self, [self.HMIP], 24.0, written)
        assert written == [(self.HMIP, 22.0)]
        tasks = [task for _coro, name, task in created if name.endswith(self.HMIP)]
        assert [task.cancel.called for task in tasks] == [True, False]

        delays = await self._retry_delays(created, self.HMIP)
        assert delays == [pytest.approx(MIN_WRITE_INTERVAL_S - 15.0)]

        mock_self.clock.advance(delays[0])
        await self._cycle(mock_self, [self.HMIP], 24.0, written)
        assert written[1:] == [(self.HMIP, 24.0)]


class TestPressesDuringACycle:
    """A press held during the cycle keeps the cycle's write off the device."""

    @staticmethod
    def _pressed_trv(*, child_lock: bool = False, before: str = HVACMode.OFF):
        trv = _default_trv_config(last_hvac_mode=HVACMode.OFF, hvac_mode=HVACMode.OFF)
        trv.advanced = {**(trv.advanced or {}), "child_lock": child_lock}
        trv.unread_report = UnreadReport(
            state_before=State(
                "climate.trv1", before, attributes={"temperature": 20.0}
            ),
            hvac_mode_before=None,
        )
        return trv

    def test_a_switch_at_the_device_is_left_for_the_end_of_the_cycle(self):
        """A mode neither reported before nor sent is a switch at the device."""
        mock_self = _make_mock_self()
        trv = self._pressed_trv()
        assert (
            _mode_switched_during_cycle(mock_self, "climate.trv1", trv, HVACMode.HEAT)
            is True
        )

    def test_a_locked_device_is_switched_back(self):
        """A child lock turns a switch at the device back at once."""
        mock_self = _make_mock_self()
        trv = self._pressed_trv(child_lock=True)
        assert (
            _mode_switched_during_cycle(mock_self, "climate.trv1", trv, HVACMode.HEAT)
            is False
        )

    @pytest.mark.parametrize(
        ("before", "reported"),
        [
            pytest.param(STATE_UNAVAILABLE, HVACMode.HEAT, id="came_back"),
            pytest.param(HVACMode.OFF, STATE_UNKNOWN, id="reports_no_mode"),
        ],
    )
    def test_a_mode_the_device_did_not_switch_to_is_written(self, before, reported):
        """A device that came back, or that names no mode, was not switched."""
        mock_self = _make_mock_self()
        trv = self._pressed_trv(before=before)
        assert (
            _mode_switched_during_cycle(mock_self, "climate.trv1", trv, reported)
            is False
        )

    def test_a_locked_device_is_turned_back(self):
        """A child lock turns a setpoint turned at the device back at once."""
        trv = self._pressed_trv(child_lock=True)
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 25.0},
            real_trvs={"climate.trv1": trv},
        )
        assert _setpoint_turned_during_cycle(mock_self, "climate.trv1") is False

    def test_a_mode_the_handler_ignores_is_written_over(self):
        """A switch to a mode the end of the cycle ignores leaves nothing to read."""
        mock_self = _make_mock_self()
        trv = self._pressed_trv(before=HVACMode.HEAT)
        assert (
            _mode_switched_during_cycle(mock_self, "climate.trv1", trv, HVACMode.AUTO)
            is False
        )

    def test_a_setpoint_a_device_switched_on_with_is_not_a_turn(self):
        """The setpoint a device switches on with is its own, not a turn."""
        trv = self._pressed_trv(before=HVACMode.OFF)
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 25.0},
            real_trvs={"climate.trv1": trv},
        )
        assert _setpoint_turned_during_cycle(mock_self, "climate.trv1") is False

    def test_a_turn_on_a_device_that_is_on_is_a_turn(self):
        """A setpoint neither held before nor written is a turn at the device."""
        trv = self._pressed_trv(before=HVACMode.HEAT)
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 25.0},
            real_trvs={"climate.trv1": trv},
        )
        assert _setpoint_turned_during_cycle(mock_self, "climate.trv1") is True

    @pytest.mark.asyncio
    async def test_an_open_window_switches_off_a_device_switched_on_meanwhile(self):
        """An open window writes off over a device switched on during the cycle."""
        trv = self._pressed_trv(before=HVACMode.OFF)
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            window_open=True,
            real_trvs={"climate.trv1": trv},
        )

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            assert await control_trv(mock_self, "climate.trv1") is True

        mock_set_hvac.assert_called_once()
        assert mock_set_hvac.call_args[0][2] == HVACMode.OFF

    def test_wake_up_after_cycle_switch_on_is_not_treated_as_a_user_turn(self):
        """A setpoint moved after a switch-on from off does not pause setpoint writes."""
        trv = self._pressed_trv(before=HVACMode.HEAT)
        trv.unread_report = UnreadReport(
            state_before=State(
                "climate.trv1", HVACMode.HEAT, attributes={"temperature": 7.0}
            ),
            hvac_mode_before=HVACMode.OFF,
        )
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 25.5},
            real_trvs={"climate.trv1": trv},
        )
        assert _setpoint_turned_during_cycle(mock_self, "climate.trv1") is False

        trv.unread_report = UnreadReport(
            state_before=State(
                "climate.trv1", HVACMode.HEAT, attributes={"temperature": 7.0}
            ),
            hvac_mode_before=HVACMode.HEAT,
        )
        trv.switched_on_during_cycle = True
        assert _setpoint_turned_during_cycle(mock_self, "climate.trv1") is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("held_mode", "still_waking"),
        [(HVACMode.AUTO, True), (HVACMode.OFF, False)],
        ids=["correction", "switch_on"],
    )
    async def test_only_a_refused_switch_on_ends_the_wake_up(
        self, held_mode, still_waking
    ):
        """A refused correction leaves a TRV woken before it in its wake-up time."""
        trv = _default_trv_config(
            last_hvac_mode=HVACMode.HEAT, hvac_mode=held_mode, system_mode_received=True
        )
        trv.woken_at = 100.0
        mock_self = _make_mock_self(
            trv_state=held_mode,
            trv_attrs={"temperature": 20.0},
            real_trvs={"climate.trv1": trv},
        )
        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["set_hvac_mode"], autospec=True, return_value=False
            ) as refuse,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
        ):
            mock_convert.return_value = {
                "temperature": 20.0,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, "climate.trv1")

        refuse.assert_called_once()
        assert (trv.woken_at is not None) is still_waking

    @pytest.mark.asyncio
    async def test_control_trv_refreshes_setpoints_after_switching_mode_on(self):
        """A setpoint change during mode switch-on is corrected in the same cycle."""
        trv = _default_trv_config(
            last_hvac_mode=HVACMode.OFF,
            hvac_mode=HVACMode.OFF,
            commanded_setpoint=22.0,
            system_mode_received=True,
        )
        mock_self = _make_mock_self(
            trv_state=HVACMode.OFF,
            trv_attrs={"temperature": 22.0},
            heat_target_temperature=22.0,
            real_trvs={"climate.trv1": trv},
        )
        live_state = State(
            "climate.trv1", HVACMode.OFF, attributes={"temperature": 22.0}
        )
        mock_self.hass.states.get.side_effect = lambda _entity_id: live_state

        async def _switch_on(_bt, _entity_id, mode):
            nonlocal live_state
            if mode == HVACMode.HEAT:
                live_state = State(
                    "climate.trv1", HVACMode.HEAT, attributes={"temperature": 25.5}
                )
            return True

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True, side_effect=_switch_on),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": 22.0,
                "system_mode": HVACMode.HEAT,
            }
            assert await control_trv(mock_self, "climate.trv1") is True

        mock_set_temperature.assert_awaited_once_with(mock_self, "climate.trv1", 22.0)


# ---------------------------------------------------------------------------
# Mode write pacing
# ---------------------------------------------------------------------------


class TestModeWritePacing:
    """A mode the device has not taken is written again at the channel's pace.

    The device below reports OFF and refuses every mode written to it, so
    each cycle finds it off the mode the room wants.
    """

    @pytest.fixture(autouse=True)
    def _close_unrun_retries(self):
        """Close the budget retries a test leaves without running them."""
        self._retries = []
        yield
        for coro, _name in self._retries:
            coro.close()

    def _room(self, *, homematicip, reported=HVACMode.OFF, **room):
        trv = _paced_trv("climate.trv1", homematicip=homematicip)
        trv.last_hvac_mode = reported
        trv.hvac_mode = reported
        mock_self = _make_mock_self(
            trv_state=reported,
            trv_attrs={"temperature": 20.0},
            real_trvs={"climate.trv1": trv},
            **room,
        )
        retries = self._retries

        def _capture(coro, name=None, **kwargs):
            if (name or "").startswith("bt_budget_retry_"):
                retries.append((coro, name))
            else:
                coro.close()
            return Mock()

        mock_self.task_manager = Mock(create_task=Mock(side_effect=_capture))
        mock_self.last_user_change_monotonic = None
        return mock_self, trv

    async def _cycle(self, mock_self, mode, *, accepted=False):
        """Run one control cycle asking for ``mode``; return the modes sent."""
        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["set_hvac_mode"], autospec=True, return_value=accepted
            ) as mock_set_hvac,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {"temperature": 20.0, "system_mode": mode}
            await control_trv(mock_self, "climate.trv1")
        return [c.args[2] for c in mock_set_hvac.await_args_list]

    async def _retry_delays(self):
        """Run the queued budget retries; return how long each waits."""
        delays = []

        async def _sleep(_hass, seconds):
            delays.append(seconds)

        for coro, _name in self._retries:
            with patch(f"{_CTRL}.wait_for_ha_timer", new=AsyncMock(side_effect=_sleep)):
                await coro
        self._retries.clear()
        return delays

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("homematicip", "interval"),
        [
            pytest.param(False, MIN_WRITE_INTERVAL_S, id="plain"),
            pytest.param(True, HOMEMATICIP_MIN_WRITE_INTERVAL_S, id="homematicip"),
        ],
    )
    async def test_a_refused_mode_waits_for_the_write_budget(
        self, homematicip, interval
    ):
        """The mode is written again once the channel's interval has passed.

        The cycle inside the interval writes nothing and queues the retry
        that wakes when the interval opens.
        """
        mock_self, _trv = self._room(homematicip=homematicip)

        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]
        mock_self.clock.advance(interval - 10.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == []
        assert await self._retry_delays() == [pytest.approx(10.0)]

        mock_self.clock.advance(10.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]

    @pytest.mark.asyncio
    async def test_another_mode_goes_out_at_once(self):
        """A mode other than the one last sent is no repeat and is not held."""
        mock_self, _trv = self._room(homematicip=True)
        mock_self.real_trvs["climate.trv1"].last_hvac_mode = HVACMode.HEAT
        mock_self.hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 20.0}
        )

        assert await self._cycle(mock_self, HVACMode.OFF) == [HVACMode.OFF]
        mock_self.real_trvs["climate.trv1"].last_hvac_mode = HVACMode.OFF
        mock_self.hass.states.get.return_value = State(
            "climate.trv1", HVACMode.OFF, {"temperature": 20.0}
        )
        mock_self.clock.advance(1.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]

    @pytest.mark.asyncio
    async def test_a_mode_the_device_took_and_left_goes_out_at_once(self):
        """A device seen holding the mode sent diverges anew when it leaves it."""
        mock_self, trv = self._room(homematicip=False)

        assert await self._cycle(mock_self, HVACMode.HEAT, accepted=True) == [
            HVACMode.HEAT
        ]
        trv.last_hvac_mode_sent = None
        trv.system_mode_received = True
        mock_self.clock.advance(1.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]

    @pytest.mark.asyncio
    async def test_a_homematicip_head_that_took_and_left_the_mode_waits_its_interval(
        self,
    ):
        """On a HomematicIP head the mode it took and left is a repeat (#2968).

        The head's interval holds the write, and the retry queued for it
        wakes when the interval opens.
        """
        mock_self, trv = self._room(homematicip=True)

        assert await self._cycle(mock_self, HVACMode.HEAT, accepted=True) == [
            HVACMode.HEAT
        ]
        trv.last_hvac_mode_sent = None
        trv.system_mode_received = True
        mock_self.clock.advance(1.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == []
        assert await self._retry_delays() == [
            pytest.approx(HOMEMATICIP_MIN_WRITE_INTERVAL_S - 1.0)
        ]

        mock_self.clock.advance(HOMEMATICIP_MIN_WRITE_INTERVAL_S - 1.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]

    @pytest.mark.asyncio
    async def test_a_user_change_reaches_a_homematicip_head_at_the_normal_pace(self):
        """After a user change the head's own interval does not hold the mode."""
        mock_self, _trv = self._room(homematicip=True)

        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S)
        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]
        await self._retry_delays()

    @pytest.mark.asyncio
    async def test_an_open_window_repeats_off_at_the_normal_pace_on_homematicip(self):
        """The OFF of an open window waits the normal spacing, not the head's.

        The head refuses OFF and keeps reporting HEAT, so it would heat into
        the open window for the whole HomematicIP interval.
        """
        mock_self, _trv = self._room(
            homematicip=True, reported=HVACMode.HEAT, window_open=True
        )

        assert await self._cycle(mock_self, HVACMode.OFF) == [HVACMode.OFF]
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S - 10.0)
        assert await self._cycle(mock_self, HVACMode.OFF) == []
        assert await self._retry_delays() == [pytest.approx(10.0)]

        mock_self.clock.advance(10.0)
        assert await self._cycle(mock_self, HVACMode.OFF) == [HVACMode.OFF]
        await self._retry_delays()

    @pytest.mark.asyncio
    async def test_a_head_that_keeps_leaving_off_for_the_window_is_paced(self):
        """The OFF a head keeps leaving goes out at a slowing pace.

        The head takes every OFF and is back in HEAT five seconds later. The
        first time it leaves OFF the write goes out at once; every further
        write of the run waits twice as long as the one before, up to the
        head's own interval.
        """
        mock_self, trv = self._room(
            homematicip=True, reported=HVACMode.HEAT, window_open=True
        )

        async def _left_off(after):
            trv.last_hvac_mode_sent = None
            trv.system_mode_received = True
            mock_self.clock.advance(after)
            return await self._cycle(mock_self, HVACMode.OFF, accepted=True)

        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        assert await _left_off(5.0) == [HVACMode.OFF]
        for wait in (60.0, 120.0, 240.0, 480.0, 600.0, 600.0):
            assert await _left_off(5.0) == []
            assert await self._retry_delays() == [pytest.approx(wait - 5.0)]
            assert await _left_off(wait - 5.0) == [HVACMode.OFF]

    @pytest.mark.asyncio
    async def test_a_head_that_held_its_mode_long_is_answered_at_once_again(self):
        """A head that leaves its mode long after the last write starts anew."""
        mock_self, trv = self._room(homematicip=True)

        for _ in range(3):
            assert await self._cycle(mock_self, HVACMode.HEAT, accepted=True) == [
                HVACMode.HEAT
            ]
            assert trv.mode_write_run == 1
            assert trv.mode_write_run_mode == HVACMode.HEAT
            trv.last_hvac_mode_sent = None
            trv.system_mode_received = True
            mock_self.clock.advance(2 * HOMEMATICIP_MIN_WRITE_INTERVAL_S)

    @pytest.mark.asyncio
    async def test_a_mode_write_held_by_its_wait_is_not_sent(self):
        """A write the wait holds back is not sent, even once the budget opens.

        The wait is read a moment before the interval ends and the budget a
        moment after it. The write waits for its retry and is counted into
        its run when it goes out.
        """
        mock_self, trv = self._room(homematicip=True)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]
        assert trv.mode_write_run == 1

        wait_remaining = importlib.import_module(_CTRL)._mode_write_wait_remaining

        def _read_before_the_budget(bt, *args, **kwargs):
            bt.clock.monotonic_value -= 0.002
            try:
                return wait_remaining(bt, *args, **kwargs)
            finally:
                bt.clock.monotonic_value += 0.002

        mock_self.clock.advance(HOMEMATICIP_MIN_WRITE_INTERVAL_S + 0.001)
        with patch(
            f"{_CTRL}._mode_write_wait_remaining", side_effect=_read_before_the_budget
        ):
            assert await self._cycle(mock_self, HVACMode.HEAT) == []
        assert await self._retry_delays() == [pytest.approx(0.001)]

        mock_self.clock.advance(0.001)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]
        assert trv.mode_write_run == 2

    @pytest.mark.asyncio
    async def test_a_window_opened_again_switches_off_at_once(self):
        """The OFF of a window opened again starts a run of its own.

        The head left two OFFs of the open window. The window closes while
        the head reports HEAT, so the room wants HEAT and nothing is written.
        When the window opens again, the OFF goes out at once instead of
        waiting as the third write of the earlier run.
        """
        mock_self, trv = self._room(
            homematicip=True, reported=HVACMode.HEAT, window_open=True
        )

        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        trv.last_hvac_mode_sent = None
        trv.system_mode_received = True
        mock_self.clock.advance(5.0)
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        assert trv.mode_write_run == 2
        trv.last_hvac_mode_sent = None
        trv.system_mode_received = True

        mock_self.window_open = False
        mock_self.kernel_state = _kernel_state_for(mock_self)
        mock_self.clock.advance(10.0)
        assert await self._cycle(mock_self, HVACMode.HEAT, accepted=True) == []

        mock_self.window_open = True
        mock_self.kernel_state = _kernel_state_for(mock_self)
        mock_self.clock.advance(5.0)
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        assert trv.mode_write_run == 1
        await self._retry_delays()

    @pytest.mark.asyncio
    async def test_a_device_seen_holding_the_sent_mode_has_taken_it(self):
        """A cycle that finds the sent mode reported ends the repeat.

        The device's report did not pass the inbound handler, so only the
        cycle sees that it holds the mode; once it leaves the mode again the
        next write goes out at once.
        """
        mock_self, trv = self._room(homematicip=True)

        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]
        trv.last_hvac_mode = HVACMode.HEAT
        mock_self.hass.states.get.return_value = State(
            "climate.trv1", HVACMode.HEAT, {"temperature": 20.0}
        )
        mock_self.clock.advance(1.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == []
        assert trv.last_hvac_mode_sent is None

        trv.last_hvac_mode = HVACMode.OFF
        mock_self.hass.states.get.return_value = State(
            "climate.trv1", HVACMode.OFF, {"temperature": 20.0}
        )
        mock_self.clock.advance(1.0)
        assert await self._cycle(mock_self, HVACMode.HEAT) == [HVACMode.HEAT]

    @staticmethod
    def _report(
        mock_self: MagicMock,
        mode: HVACMode,
        setpoint: float,
        hvac_action: HVACAction = HVACAction.IDLE,
    ) -> None:
        """Have the head report ``mode`` at ``setpoint`` and ``hvac_action``."""
        mock_self.hass.states.get.return_value = State(
            "climate.trv1", mode, {"temperature": setpoint, "hvac_action": hvac_action}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "room",
        [
            pytest.param({"bt_hvac_mode": HVACMode.OFF}, id="room_off"),
            pytest.param({"window_open": True}, id="window_open"),
            pytest.param({"call_for_heat": False}, id="no_call_for_heat"),
        ],
    )
    async def test_a_homematicip_head_dropping_back_from_off_waits_its_interval(
        self, room
    ):
        """A head that took OFF and keeps dropping back to HEAT gets one OFF per interval.

        The head shows OFF at 4.5 °C a moment after the write and reports
        HEAT at 5.0 °C, idle, a few seconds later, every six seconds. It has
        taken the OFF, so the OFF goes out again only once the head's
        interval has passed.
        """
        mock_self, trv = self._room(homematicip=True, reported=HVACMode.HEAT, **room)
        self._report(mock_self, HVACMode.HEAT, 20.0)

        writes = await self._cycle(mock_self, HVACMode.OFF, accepted=True)
        flap = 6.0
        for _ in range(int(HOMEMATICIP_MIN_WRITE_INTERVAL_S // flap) - 1):
            mock_self.clock.advance(2.0)
            self._report(mock_self, HVACMode.OFF, 4.5)
            trv.system_mode_received = True
            writes += await self._cycle(mock_self, HVACMode.OFF, accepted=True)
            await self._retry_delays()
            mock_self.clock.advance(flap - 2.0)
            self._report(mock_self, HVACMode.HEAT, 5.0)
            writes += await self._cycle(mock_self, HVACMode.OFF, accepted=True)
            await self._retry_delays()
        assert writes == [HVACMode.OFF]

        mock_self.clock.advance(flap)
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        await self._retry_delays()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "room",
        [
            pytest.param({"window_open": True}, id="window_open"),
            pytest.param({"call_for_heat": False}, id="no_call_for_heat"),
        ],
    )
    async def test_a_homematicip_head_not_showing_off_gets_off_at_the_normal_pace(
        self, room
    ):
        """A head still showing HEAT after an accepted OFF is switched off at the normal pace.

        The head answers the write but keeps reporting HEAT, so it may heat
        into the open window; the OFF is not held for the head's interval.
        """
        mock_self, _trv = self._room(homematicip=True, reported=HVACMode.HEAT, **room)
        self._report(mock_self, HVACMode.HEAT, 20.0)

        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S - 10.0)
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == []
        assert await self._retry_delays() == [pytest.approx(10.0)]

        mock_self.clock.advance(10.0)
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        await self._retry_delays()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "hvac_action",
        [
            pytest.param(HVACAction.HEATING, id="heating"),
            pytest.param(HVACAction.IDLE, id="idle"),
        ],
    )
    @pytest.mark.parametrize(
        "room",
        [
            pytest.param({"window_open": True}, id="window_open"),
            pytest.param({"call_for_heat": False}, id="no_call_for_heat"),
        ],
    )
    async def test_a_homematicip_head_back_above_its_minimum_gets_off_at_the_normal_pace(
        self, room, hvac_action
    ):
        """A head back in HEAT above its minimum after taking OFF is switched off at the normal pace.

        The head takes each OFF and reports HEAT at 21 °C five seconds later:
        it was switched back on at the device. A setpoint above the head's
        minimum heats into the open window whether or not the head says it
        is heating yet, so the OFF goes out at once the first time and then
        at the slowing pace of a run, not at the head's own interval.
        """
        mock_self, trv = self._room(homematicip=True, reported=HVACMode.HEAT, **room)
        self._report(mock_self, HVACMode.HEAT, 20.0)

        async def _back_on(after):
            trv.last_hvac_mode_sent = None
            trv.system_mode_received = True
            mock_self.clock.advance(after)
            self._report(mock_self, HVACMode.HEAT, 21.0, hvac_action)
            return await self._cycle(mock_self, HVACMode.OFF, accepted=True)

        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        assert await _back_on(5.0) == [HVACMode.OFF]
        for wait in (60.0, 120.0):
            assert await _back_on(5.0) == []
            assert await self._retry_delays() == [pytest.approx(wait - 5.0)]
            assert await _back_on(wait - 5.0) == [HVACMode.OFF]

    @pytest.mark.asyncio
    async def test_a_homematicip_head_heating_at_its_minimum_gets_off_at_the_normal_pace(
        self,
    ):
        """A head back in HEAT at its minimum that says it is heating is switched off at the normal pace."""
        mock_self, trv = self._room(
            homematicip=True, reported=HVACMode.HEAT, window_open=True
        )
        self._report(mock_self, HVACMode.HEAT, 20.0)

        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        mock_self.clock.advance(2.0)
        self._report(mock_self, HVACMode.OFF, 4.5)
        trv.system_mode_received = True
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == []
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S - 2.0)
        self._report(mock_self, HVACMode.HEAT, 5.0, HVACAction.HEATING)
        assert await self._cycle(mock_self, HVACMode.OFF, accepted=True) == [
            HVACMode.OFF
        ]
        await self._retry_delays()


# ---------------------------------------------------------------------------
# Setpoint on the device's grid
# ---------------------------------------------------------------------------


class TestSetpointOnTheDeviceGrid:
    """A target off the TRV's grid is compared as the value the TRV holds.

    The delegate rounds every setpoint onto the TRV's step before it goes
    out, so the TRV holds and reports the rounded value. Only the adapter's
    radio write is replaced here; the delegate's rounding and clamping run.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("target", "held"),
        [
            pytest.param(21.111, 21.0, id="seventy_fahrenheit"),
            pytest.param(21.3, 21.5, id="automation_tenth"),
            pytest.param(21.0, 21.0, id="on_the_grid"),
        ],
    )
    @pytest.mark.parametrize(
        "calibration",
        [CalibrationOutput.TARGET_TEMP_BASED, CalibrationOutput.LOCAL_BASED],
    )
    async def test_a_held_target_is_not_written_again(self, target, held, calibration):
        """A TRV that holds the rounded target receives no further write."""
        trv = _default_trv_config(
            target_temp_step=0.5,
            commanded_setpoint=held,
            advanced={
                "calibration_mode": CalibrationMode.NO_CALIBRATION,
                "calibration": calibration,
                "no_off_system_mode": False,
            },
        )
        radio = []

        async def _write_on_the_radio(_self, _entity_id, value):
            radio.append(value)
            return True

        trv.adapter = SimpleNamespace(
            set_temperature=_write_on_the_radio, CAPABILITIES=generic.CAPABILITIES
        )
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": held},
            real_trvs={"climate.trv1": trv},
            heat_target_temperature=target,
        )
        mock_self.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            for _ in range(4):
                await control_trv(mock_self, "climate.trv1")
                mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)

        assert radio == []
        assert trv.commanded_setpoint == pytest.approx(held)

    @pytest.mark.asyncio
    async def test_a_target_off_the_grid_goes_out_once_on_the_grid(self):
        """The first write carries the rounded value; the next cycle sends none."""
        trv = _default_trv_config(target_temp_step=0.5)
        radio = []
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs={"climate.trv1": trv},
            heat_target_temperature=21.111,
        )
        device_state = mock_self.hass.states.get.return_value

        async def _held_by_the_device(_self, _entity_id, value):
            radio.append(value)
            device_state.attributes = {"temperature": value}
            return True

        trv.adapter = SimpleNamespace(
            set_temperature=_held_by_the_device, CAPABILITIES=generic.CAPABILITIES
        )

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ) as mock_override,
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            for _ in range(3):
                await control_trv(mock_self, "climate.trv1")
                mock_self.clock.advance(MIN_WRITE_INTERVAL_S + 1)

        assert radio == [pytest.approx(21.0)]
        assert mock_override.call_args.args[2] == pytest.approx(21.0)


# ---------------------------------------------------------------------------
# Room OFF on a TRV without an OFF mode
# ---------------------------------------------------------------------------


def _trv_without_off_mode(variant, calibration=CalibrationOutput.TARGET_TEMP_BASED):
    """A TRV that is turned off by its minimum setpoint.

    ``modes_without_off`` offers no OFF mode at all; ``flagged`` offers one
    but is configured not to use it.
    """
    return _default_trv_config(
        hvac_modes=[HVACMode.HEAT]
        if variant == "modes_without_off"
        else [HVACMode.HEAT, HVACMode.OFF],
        commanded_setpoint=21.0,
        advanced={
            "calibration_mode": CalibrationMode.NO_CALIBRATION,
            "calibration": calibration,
            "no_off_system_mode": variant == "flagged",
        },
    )


class TestRoomOffOnATrvWithoutOffMode:
    """Switching the room off sends the minimum setpoint at once."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", ["modes_without_off", "flagged"])
    @pytest.mark.parametrize(
        "calibration",
        [CalibrationOutput.TARGET_TEMP_BASED, CalibrationOutput.LOCAL_BASED],
    )
    async def test_the_hold_rung_turns_the_trv_off(self, variant, calibration):
        """With no usable temperature, a room switched off still turns the TRV off."""
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 21.0},
            real_trvs={"climate.trv1": _trv_without_off_mode(variant, calibration)},
            heat_target_temperature=21.0,
            bt_hvac_mode=HVACMode.OFF,
        )
        mock_self.kernel_state = replace(
            mock_self.kernel_state, control_mode=ControlModeState(mode=ControlMode.HOLD)
        )

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True) as mock_set_hvac_mode,
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1")

        mock_set_temperature.assert_called_once()
        assert mock_set_temperature.call_args.args[2] == pytest.approx(5.0)
        mock_set_hvac_mode.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", ["modes_without_off", "flagged"])
    async def test_the_minimum_setpoint_does_not_wait_for_the_write_budget(
        self, variant
    ):
        """A setpoint written a moment ago does not hold back the OFF write."""
        trv = _trv_without_off_mode(variant)
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 21.0},
            real_trvs={"climate.trv1": trv},
            heat_target_temperature=21.0,
            bt_hvac_mode=HVACMode.OFF,
        )
        trv.last_write_monotonic["setpoint"] = mock_self.clock.monotonic() - 1.0

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1")

        mock_set_temperature.assert_called_once()
        assert mock_set_temperature.call_args.args[2] == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_a_heating_setpoint_still_waits_for_the_write_budget(self):
        """The budget holds back an ordinary setpoint change on the same TRV."""
        trv = _trv_without_off_mode("modes_without_off")
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 21.0},
            real_trvs={"climate.trv1": trv},
            heat_target_temperature=22.0,
        )
        trv.last_write_monotonic["setpoint"] = mock_self.clock.monotonic() - 1.0

        with (
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch(_PATCHES["set_temperature"], autospec=True) as mock_set_temperature,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await control_trv(mock_self, "climate.trv1")

        mock_set_temperature.assert_not_called()


_WATCHER = "custom_components.better_thermostat.utils.watcher"


class TestUnappliedSetpointRun:
    """A setpoint the head does not take is written again, paced, and reported."""

    HEAD = "climate.head"
    TARGET = 22.0

    @pytest.fixture(autouse=True)
    def _issue_registry(self):
        """Stand in for Home Assistant's repair issue registry."""
        with patch(f"{_WATCHER}.ir") as registry:
            self.registry = registry
            yield

    def _room(self, attributes=None):
        """Return a thermostat whose one head holds 20 °C, and that head.

        The head answers with ``self.held``: given the value written, it
        returns the setpoint it reports afterwards, or None to keep
        reporting what it held. It starts out ignoring every write.
        """
        trv = _paced_trv(self.HEAD, homematicip=False)
        mock_self = _make_mock_self(
            trv_state=HVACMode.HEAT,
            trv_attrs={"temperature": 20.0},
            real_trvs={self.HEAD: trv},
        )
        self.attributes = (
            {"temperature": 20.0} if attributes is None else dict(attributes)
        )
        mock_self.hass.states.get.side_effect = lambda entity_id: (
            State(self.HEAD, HVACMode.HEAT, self.attributes)
            if entity_id == self.HEAD
            else None
        )
        mock_self.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
        mock_self.last_user_change_monotonic = None
        mock_self.devices_errors = list[str]()
        mock_self._unique_id = "entry"
        self.written: list[float] = []
        self.held = lambda value: None
        return mock_self, trv

    async def _cycle(self, mock_self, target=None):
        """Run one control cycle asking the head for ``target``."""

        async def _record(_self, _entity_id, value):
            self.written.append(value)
            reported = self.held(value)
            if reported is not None:
                self.attributes["temperature"] = reported

        with (
            patch(_PATCHES["convert_outbound_states"]) as mock_convert,
            patch(
                _PATCHES["override_set_temperature"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_temperature"], autospec=True, side_effect=_record),
            patch(
                _PATCHES["override_set_hvac_mode"], autospec=True, return_value=False
            ),
            patch(_PATCHES["set_hvac_mode"], autospec=True),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_convert.return_value = {
                "temperature": self.TARGET if target is None else target,
                "system_mode": HVACMode.HEAT,
            }
            await control_trv(mock_self, self.HEAD)

    async def _ignored_writes(self, mock_self, count):
        """Drive ``count`` writes the head ignores, each with its slot open."""
        for _ in range(count):
            await self._cycle(mock_self)
            mock_self.clock.advance(SETPOINT_RETRY_BACKOFF_MAX_S + 1)

    @pytest.mark.asyncio
    async def test_a_lost_write_goes_out_again_at_the_normal_pace(self):
        """The head did not take the write; the next free slot repeats it."""
        mock_self, trv = self._room()

        await self._cycle(mock_self)
        mock_self.clock.advance(MIN_WRITE_INTERVAL_S)
        self.held = lambda value: value
        await self._cycle(mock_self)

        assert self.written == [self.TARGET, self.TARGET]
        await self._cycle(mock_self)
        assert self.written == [self.TARGET, self.TARGET]
        assert trv.unapplied_setpoint_writes == 0

    @pytest.mark.asyncio
    async def test_each_further_write_waits_twice_as_long_up_to_an_hour(self):
        """A head that keeps ignoring the setpoint is written ever less often."""
        mock_self, _trv = self._room()
        await self._cycle(mock_self)

        expected_waits = [30.0, 60.0, 120.0, 240.0, 480.0, 960.0, 1920.0, 3600.0]
        assert expected_waits[0] == MIN_WRITE_INTERVAL_S
        assert expected_waits[-1] == SETPOINT_RETRY_BACKOFF_MAX_S
        for wait in [*expected_waits, SETPOINT_RETRY_BACKOFF_MAX_S]:
            count = len(self.written)
            mock_self.clock.advance(wait - 1)
            await self._cycle(mock_self)
            assert len(self.written) == count, f"wrote before {wait}s"
            mock_self.clock.advance(1)
            await self._cycle(mock_self)
            assert len(self.written) == count + 1, f"no write after {wait}s"

    @pytest.mark.asyncio
    async def test_a_run_at_its_limit_is_reported_once(self, caplog):
        """Six ignored writes put the head into the errors with a repair issue.

        A further cycle that finds the head off the same setpoint hands the
        registry the same issue again and logs nothing new.
        """
        mock_self, trv = self._room()

        await self._ignored_writes(mock_self, SETPOINT_UNAPPLIED_WRITES_LIMIT - 1)
        await self._cycle(mock_self)
        assert trv.setpoint_unapplied_reported is False
        assert get_device_errors(mock_self) == []
        self.registry.async_create_issue.assert_not_called()

        mock_self.clock.advance(SETPOINT_RETRY_BACKOFF_MAX_S + 1)
        await self._cycle(mock_self)
        await self._cycle(mock_self)

        trv = mock_self.real_trvs[self.HEAD]
        assert trv.setpoint_unapplied_reported is True
        assert get_device_errors(mock_self) == [self.HEAD]
        calls = self.registry.async_create_issue.call_args_list
        assert len(calls) == 2
        assert calls[0] == calls[1]
        warnings = [r for r in caplog.records if "did not take" in r.getMessage()]
        assert len(warnings) == 1
        issue = self.registry.async_create_issue.call_args.kwargs
        assert issue["issue_id"] == f"entry_setpoint_not_applied_{self.HEAD}"
        assert issue["translation_key"] == "setpoint_not_applied"
        assert issue["translation_placeholders"] == {
            "name": "test_thermostat",
            "entity": self.HEAD,
            "wanted": "22.0 °C",
            "held": "20.0 °C",
        }

    @pytest.mark.asyncio
    async def test_the_report_names_the_setpoints_in_the_system_unit(self):
        """A Fahrenheit system reads both setpoints in °F, rounded once.

        The 22 °C target goes to the head on whole degrees Fahrenheit, as
        72 °F; the head still holds 20 °C, 68 °F.
        """
        mock_self, _trv = self._room(attributes={"temperature": 68.0})
        mock_self.hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT

        await self._ignored_writes(mock_self, SETPOINT_UNAPPLIED_WRITES_LIMIT)
        await self._cycle(mock_self)

        placeholders = self.registry.async_create_issue.call_args.kwargs[
            "translation_placeholders"
        ]
        assert placeholders["wanted"] == "72.0 °F"
        assert placeholders["held"] == "68.0 °F"

    @pytest.mark.asyncio
    async def test_the_report_goes_once_the_head_holds_the_setpoint(self):
        """A head that holds the setpoint leaves the errors, and its issue goes."""
        mock_self, trv = self._room()
        await self._ignored_writes(mock_self, SETPOINT_UNAPPLIED_WRITES_LIMIT)
        await self._cycle(mock_self)
        assert trv.setpoint_unapplied_reported is True

        self.attributes["temperature"] = self.TARGET
        await self._cycle(mock_self)

        trv = mock_self.real_trvs[self.HEAD]
        assert trv.setpoint_unapplied_reported is False
        assert trv.unapplied_setpoint_writes == 0
        assert get_device_errors(mock_self) == []
        self.registry.async_delete_issue.assert_called_once_with(
            mock_self.hass,
            "better_thermostat",
            f"entry_setpoint_not_applied_{self.HEAD}",
        )

    @pytest.mark.asyncio
    async def test_a_head_holding_the_last_write_starts_a_new_run(self):
        """A head that took the last write has not refused the next target."""
        mock_self, trv = self._room()
        await self._ignored_writes(mock_self, 4)
        self.attributes["temperature"] = self.TARGET

        await self._cycle(mock_self, target=23.0)

        assert self.written[-1] == 23.0
        assert trv.unapplied_setpoint_writes == 1

    @pytest.mark.asyncio
    async def test_a_head_one_step_off_the_write_is_not_backed_off_or_reported(self):
        """A head landing one step short of each write has taken it.

        Such a head truncates the write onto its own grid. It is written
        at the normal pace as before and never reported.
        """
        mock_self, trv = self._room()
        self.held = lambda value: value - 0.5

        for _ in range(SETPOINT_UNAPPLIED_WRITES_LIMIT + 4):
            await self._cycle(mock_self)
            mock_self.clock.advance(MIN_WRITE_INTERVAL_S)

        assert len(self.written) == SETPOINT_UNAPPLIED_WRITES_LIMIT + 4
        assert trv.setpoint_unapplied_reported is False

    @pytest.mark.asyncio
    async def test_a_head_two_steps_off_the_write_is_backed_off(self):
        """Two steps short of the write is a refusal, not the device's grid."""
        mock_self, trv = self._room()
        self.held = lambda value: value - 1.0

        for _ in range(SETPOINT_UNAPPLIED_WRITES_LIMIT + 4):
            await self._cycle(mock_self)
            mock_self.clock.advance(MIN_WRITE_INTERVAL_S)

        assert len(self.written) < SETPOINT_UNAPPLIED_WRITES_LIMIT
        assert trv.unapplied_setpoint_writes > 1

    @pytest.mark.asyncio
    async def test_a_head_without_a_readable_setpoint_starts_no_run(self):
        """No report of the setpoint tells neither a refusal nor a take."""
        mock_self, trv = self._room(attributes={})

        for _ in range(SETPOINT_UNAPPLIED_WRITES_LIMIT + 4):
            await self._cycle(mock_self)
            mock_self.clock.advance(MIN_WRITE_INTERVAL_S)

        assert len(self.written) == SETPOINT_UNAPPLIED_WRITES_LIMIT + 4
        assert trv.unapplied_setpoint_writes == 0
        assert trv.setpoint_unapplied_reported is False

    @pytest.mark.asyncio
    async def test_a_user_change_is_written_without_the_backoff(self):
        """The user's new target goes out once the normal interval has passed."""
        mock_self, _trv = self._room()
        await self._ignored_writes(mock_self, SETPOINT_UNAPPLIED_WRITES_LIMIT)
        await self._cycle(mock_self)
        count = len(self.written)

        mock_self.clock.advance(MIN_WRITE_INTERVAL_S)
        await self._cycle(mock_self, target=21.0)
        assert len(self.written) == count

        mock_self.last_user_change_monotonic = mock_self.clock.monotonic()
        await self._cycle(mock_self, target=21.0)
        assert self.written[count:] == [21.0]

    @pytest.mark.asyncio
    async def test_the_watchdog_takes_the_report_back_when_the_head_confirms(self):
        """The head confirming the newest write ends the run without a cycle."""
        mock_self, trv = self._room()
        await self._ignored_writes(mock_self, SETPOINT_UNAPPLIED_WRITES_LIMIT)
        await self._cycle(mock_self)
        assert trv.setpoint_unapplied_reported is True

        self.attributes["temperature"] = self.TARGET
        with patch("asyncio.sleep", new=AsyncMock()):
            await check_target_temperature(
                mock_self, self.HEAD, trv.last_setpoint_write_id, self.TARGET
            )

        trv = mock_self.real_trvs[self.HEAD]
        assert trv.setpoint_unapplied_reported is False
        assert trv.unapplied_setpoint_writes == 0

    @pytest.mark.asyncio
    async def test_a_superseded_watchdog_leaves_the_run_alone(self):
        """An older write confirmed says nothing about the newest one."""
        mock_self, trv = self._room()
        await self._ignored_writes(mock_self, SETPOINT_UNAPPLIED_WRITES_LIMIT)
        await self._cycle(mock_self)
        older_write_id = trv.last_setpoint_write_id - 1
        run = trv.unapplied_setpoint_writes

        self.attributes["temperature"] = self.TARGET
        with patch("asyncio.sleep", new=AsyncMock()):
            await check_target_temperature(
                mock_self, self.HEAD, older_write_id, self.TARGET
            )

        assert trv.setpoint_unapplied_reported is True
        assert trv.unapplied_setpoint_writes == run

    def test_an_unavailable_head_that_refuses_is_listed_once(self):
        """The errors name each TRV once, the unavailable ones first."""
        mock_self, trv = self._room()
        other = _paced_trv("climate.other", homematicip=False)
        other.setpoint_unapplied_reported = True
        trv.setpoint_unapplied_reported = True
        mock_self.real_trvs["climate.other"] = other
        mock_self.devices_errors = ["climate.other"]

        assert get_device_errors(mock_self) == ["climate.other", self.HEAD]


def test_a_target_offset_change_is_a_changed_control_input():
    """A cycle that saw the offset move acts on the report it read afterwards."""
    entity = ThermostatStandIn()
    entity.heat_target_temperature = 21.0
    entity.cool_target_temperature = None
    entity.bt_hvac_mode = HVACMode.HEAT
    entity.target_offset = 0.0
    trv = trv_record(entity_id="climate.trv")

    before = _held_report_control_inputs(entity, trv)
    entity.target_offset = 1.0

    assert _held_report_control_inputs(entity, trv) != before
