"""Tests for watcher utility functions.

Tests the degraded mode functionality including entity availability checks,
optional vs critical sensor classification, and degraded mode state management.
"""

import asyncio
from dataclasses import replace
from unittest.mock import MagicMock, patch

from homeassistant.core import State
import pytest

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import KernelState
from custom_components.better_thermostat.core.fsm.lifecycle import (
    LifecyclePhase,
    LifecycleState,
)
from custom_components.better_thermostat.trv import Trv
from tests.factories import ThermostatStandIn, trv_record

# The battery level and battery entity a thermostat records per entity.
BatteryStates = dict[str, dict[str, str | None]]


def _answers_with(value):
    """Answer every lookup with a real state carrying ``value``.

    ``hass.states.get`` is asked for whichever entity the code under test
    reaches for, so the stand-in is built per lookup rather than shared: one
    ``State`` would carry a single entity id for all of them. A ``MagicMock``
    in its place answers any attribute at all, so a field read by the wrong
    name still comes back with something.
    """
    return lambda entity_id: State(entity_id, value)


@pytest.fixture
def mock_hass():
    """Create a mock Home Assistant instance."""
    hass = MagicMock()
    hass.states = MagicMock()
    return hass


@pytest.fixture
def mock_bt_instance(mock_hass):
    """Create a mock BetterThermostat instance."""
    bt = ThermostatStandIn()
    bt.hass = mock_hass
    bt.device_name = "Test Thermostat"
    bt.sensor_entity_id = "sensor.room_temp"
    bt.window_sensor_entity_id = "binary_sensor.window"
    # MagicMock would auto-create a truthy attribute; the default fixture has
    # no door sensor configured.
    bt.door_sensor_entity_id = None
    # Same reason as door_sensor_entity_id: the default fixture has no cooler configured.
    bt.cooler_entity_id = None
    bt.humidity_sensor_entity_id = "sensor.humidity"
    bt.outdoor_sensor_entity_id = "sensor.outdoor_temp"
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = "weather.home"
    bt.real_trvs = {
        "climate.trv_1": trv_record(entity_id="climate.trv_1"),
        "climate.trv_2": trv_record(entity_id="climate.trv_2"),
    }
    bt.devices_errors = list[str]()
    # A MagicMock would answer .get() with another MagicMock, which the
    # battery reader would take for the entity id of a battery entity and the
    # retry pause would compare against a timestamp. No battery entity is
    # mapped by default.
    bt.devices_states = BatteryStates(
        {
            "climate.trv_1": {"battery": None, "battery_id": None},
            "climate.trv_2": {"battery": None, "battery_id": None},
        }
    )
    bt._next_battery_read = dict[str, float]()
    bt._degraded_warning_emitted = False
    bt.is_removed = False
    bt.kernel_state = KernelState()
    bt.clock = FakeClock()
    bt.in_maintenance = False
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    return bt


class TestIsEntityAvailable:
    """Tests for is_entity_available function."""

    def test_returns_false_for_none_entity(self, mock_hass):
        """Test that None entity returns False."""
        from custom_components.better_thermostat.utils.watcher import (
            is_entity_available,
        )

        result = is_entity_available(mock_hass, None)
        assert result is False

    def test_returns_false_for_missing_entity(self, mock_hass):
        """Test that non-existent entity returns False."""
        from custom_components.better_thermostat.utils.watcher import (
            is_entity_available,
        )

        mock_hass.states.get.return_value = None
        result = is_entity_available(mock_hass, "sensor.nonexistent")
        assert result is False

    def test_returns_false_for_unavailable_state(self, mock_hass):
        """Test that entity with 'unavailable' state returns False."""
        from custom_components.better_thermostat.utils.watcher import (
            is_entity_available,
        )

        mock_hass.states.get.return_value = State("sensor.test", "unavailable")

        result = is_entity_available(mock_hass, "sensor.test")
        assert result is False

    def test_returns_false_for_unknown_state(self, mock_hass):
        """Test that entity with 'unknown' state returns False."""
        from custom_components.better_thermostat.utils.watcher import (
            is_entity_available,
        )

        mock_hass.states.get.return_value = State("sensor.test", "unknown")

        result = is_entity_available(mock_hass, "sensor.test")
        assert result is False

    def test_returns_true_for_valid_state(self, mock_hass):
        """Test that entity with valid state returns True."""
        from custom_components.better_thermostat.utils.watcher import (
            is_entity_available,
        )

        mock_hass.states.get.return_value = State("sensor.temperature", "21.5")

        result = is_entity_available(mock_hass, "sensor.temperature")
        assert result is True

    def test_returns_true_for_on_state(self, mock_hass):
        """Test that entity with 'on' state returns True."""
        from custom_components.better_thermostat.utils.watcher import (
            is_entity_available,
        )

        mock_hass.states.get.return_value = State("binary_sensor.window", "on")

        result = is_entity_available(mock_hass, "binary_sensor.window")
        assert result is True


class TestGetOptionalSensors:
    """Tests for get_optional_sensors function."""

    def test_returns_all_optional_sensors(self, mock_bt_instance):
        """Test that all configured optional sensors are returned."""
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        result = get_optional_sensors(mock_bt_instance)

        assert "binary_sensor.window" in result
        assert "sensor.humidity" in result
        assert "sensor.outdoor_temp" in result
        assert "weather.home" in result
        assert len(result) == 4

    def test_excludes_none_sensors(self, mock_bt_instance):
        """Test that None sensors are not included."""
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None

        result = get_optional_sensors(mock_bt_instance)

        assert "sensor.outdoor_temp" in result
        assert "weather.home" in result
        assert len(result) == 2

    def test_returns_empty_list_when_no_optional_sensors(self, mock_bt_instance):
        """Test that empty list is returned when no optional sensors configured."""
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.outdoor_sensor_entity_id = None
        mock_bt_instance.flow_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        result = get_optional_sensors(mock_bt_instance)

        assert result == []

    def test_includes_the_flow_sensor(self, mock_bt_instance):
        """A configured flow sensor is watched like the outdoor sensor."""
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.flow_sensor_entity_id = "sensor.flow"

        assert "sensor.flow" in get_optional_sensors(mock_bt_instance)

    def test_includes_the_door_sensor(self, mock_bt_instance):
        """A configured door sensor is watched like the window sensor.

        Both contact sensors count as closed while unavailable, so
        heating simply continues and degraded mode is the only thing
        that reveals the outage.
        """
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.door_sensor_entity_id = "binary_sensor.door"

        result = get_optional_sensors(mock_bt_instance)

        assert "binary_sensor.door" in result
        assert len(result) == 5

    def test_includes_the_cooler_when_configured(self, mock_bt_instance):
        """A configured cooler is watched like the optional sensors.

        The heating side keeps running while the cooler is gone, so
        degraded mode is the only thing that surfaces the outage.
        """
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.cooler_entity_id = "climate.ac"

        result = get_optional_sensors(mock_bt_instance)

        assert "climate.ac" in result
        assert len(result) == 5

    def test_excludes_the_cooler_when_not_configured(self, mock_bt_instance):
        """Without a cooler the optional list stays unchanged."""
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.cooler_entity_id = None

        result = get_optional_sensors(mock_bt_instance)

        assert result == [
            "binary_sensor.window",
            "sensor.humidity",
            "sensor.outdoor_temp",
            "weather.home",
        ]

    def test_excludes_door_sensor_when_not_configured(self, mock_bt_instance):
        """Without a door sensor the optional list stays unchanged."""
        from custom_components.better_thermostat.utils.watcher import (
            get_optional_sensors,
        )

        mock_bt_instance.door_sensor_entity_id = None

        result = get_optional_sensors(mock_bt_instance)

        assert result == [
            "binary_sensor.window",
            "sensor.humidity",
            "sensor.outdoor_temp",
            "weather.home",
        ]


class TestGetCriticalEntities:
    """Tests for get_critical_entities function."""

    def test_returns_all_trvs(self, mock_bt_instance):
        """Test that all TRVs are returned as critical entities."""
        from custom_components.better_thermostat.utils.watcher import (
            get_critical_entities,
        )

        result = get_critical_entities(mock_bt_instance)

        assert "climate.trv_1" in result
        assert "climate.trv_2" in result
        assert len(result) == 2

    def test_returns_empty_list_when_no_trvs(self, mock_bt_instance):
        """Test that empty list is returned when no TRVs configured."""
        from custom_components.better_thermostat.utils.watcher import (
            get_critical_entities,
        )

        mock_bt_instance.real_trvs = dict[str, Trv]()

        result = get_critical_entities(mock_bt_instance)

        assert result == []


class TestCheckCriticalEntities:
    """Tests for check_critical_entities function."""

    @pytest.mark.asyncio
    async def test_available_trvs_hold_no_error(self, mock_bt_instance):
        """TRVs that answer are listed nowhere and raise no repair issue."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("heat")

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert mock_bt_instance.devices_errors == []
        assert not mock_ir.async_create_issue.called

    @pytest.mark.asyncio
    async def test_an_unavailable_trv_is_recorded_as_an_error(self, mock_bt_instance):
        """An unavailable TRV lands in the error list."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_critical_entities(mock_bt_instance)

        assert len(mock_bt_instance.devices_errors) > 0

    @pytest.mark.asyncio
    async def test_a_trv_reporting_unknown_is_recorded_as_an_error(
        self, mock_bt_instance
    ):
        """An entity saying nothing leaves its device unaccounted for."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unknown")

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_critical_entities(mock_bt_instance)

        assert sorted(mock_bt_instance.devices_errors) == sorted(
            mock_bt_instance.real_trvs
        )

    @pytest.mark.asyncio
    async def test_a_model_that_reports_unknown_while_driven_stays_available(
        self, mock_bt_instance
    ):
        """A repair issue for a TRV that is taking commands is a false alarm.

        A TRV driven through a mode its climate entity does not describe
        reports ``unknown`` for as long as that mode holds, and the outage
        the watcher would announce never happened.
        """
        from custom_components.better_thermostat.model_fixes import ZWA021
        from custom_components.better_thermostat.utils.const import CalibrationOutput
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        for trv in mock_bt_instance.real_trvs.values():
            trv.model_quirks = ZWA021
            trv.advanced = {"calibration": CalibrationOutput.DIRECT_VALVE_BASED}
        mock_bt_instance.hass.states.get.side_effect = _answers_with("unknown")

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert mock_bt_instance.devices_errors == []
        assert not mock_ir.async_create_issue.called

    @pytest.mark.asyncio
    async def test_a_released_trv_going_away_raises_no_issue(self, mock_bt_instance):
        """An outage of a released device is the user's business.

        Neither the error list nor the repairs carry it, and the issue an
        earlier outage raised is withdrawn.
        """
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.devices_released = True
        mock_bt_instance.devices_errors = ["climate.trv_1"]
        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert mock_bt_instance.devices_errors == []
        assert not mock_ir.async_create_issue.called
        assert mock_ir.async_delete_issue.call_count == 2

    @pytest.mark.asyncio
    async def test_only_the_trv_released_on_its_own_raises_no_issue(
        self, mock_bt_instance
    ):
        """An outage of a TRV released on its own is the user's business.

        Both TRVs go away. The released one leaves the error list and its
        earlier issue is withdrawn; the other one is reported as before.
        """
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.released_trvs = {"climate.trv_1"}
        mock_bt_instance.devices_errors = ["climate.trv_1"]
        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert mock_bt_instance.devices_errors == ["climate.trv_2"]
        (created,) = mock_ir.async_create_issue.call_args_list
        assert created.kwargs["translation_placeholders"]["entity"] == "climate.trv_2"
        (withdrawn,) = mock_ir.async_delete_issue.call_args_list
        assert withdrawn.args[2].endswith("_missing_entity_climate.trv_1")

    @pytest.mark.asyncio
    async def test_no_issue_during_grace_period(self, mock_bt_instance):
        """Unavailable TRV during startup grace does not raise a repair issue."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")
        mock_bt_instance._critical_grace_until = (
            mock_bt_instance.clock.now() + timedelta(minutes=2)
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert len(mock_bt_instance.devices_errors) == 0
        assert not mock_ir.async_create_issue.called
        # The TRVs still count as gone: no issue of theirs is cleared.
        assert not mock_ir.async_delete_issue.called

    @pytest.mark.asyncio
    async def test_issue_after_grace_expires(self, mock_bt_instance):
        """Unavailable TRV after grace expiry raises a repair issue."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")
        # Grace expired one minute ago
        mock_bt_instance._critical_grace_until = (
            mock_bt_instance.clock.now() - timedelta(minutes=1)
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert len(mock_bt_instance.devices_errors) > 0
        assert mock_ir.async_create_issue.called

    @pytest.mark.asyncio
    async def test_warns_once_while_a_trv_stays_unavailable(
        self, mock_bt_instance, caplog
    ):
        """A continuing outage is announced when it starts, not while it lasts.

        The check runs on every trigger and on every pass of the startup wait
        loop, so an entity that stays away is seen over and over. The repair
        issue is raised once; the log line has to follow the same transition
        or it repeats for as long as the device is gone.
        """
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")
        mock_bt_instance._critical_grace_until = (
            mock_bt_instance.clock.now() - timedelta(minutes=1)
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                await check_critical_entities(mock_bt_instance)
                await check_critical_entities(mock_bt_instance)
                await check_critical_entities(mock_bt_instance)

        announced = [
            r.getMessage() for r in caplog.records if "is unavailable" in r.message
        ]
        # Three passes over the fixture's devices: one line per device that is
        # gone, not one per pass.
        trv_count = len(mock_bt_instance.real_trvs)
        assert len(announced) == len(set(announced)) == trv_count
        assert mock_ir.async_create_issue.call_count == trv_count

    @pytest.mark.asyncio
    async def test_auto_clear_issue_on_recovery(self, mock_bt_instance):
        """Issue is cleared when a previously-unavailable TRV becomes available."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("heat")
        # Simulate a previously raised error
        mock_bt_instance.devices_errors = ["climate.trv_1", "climate.trv_2"]

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert len(mock_bt_instance.devices_errors) == 0
        # Issue must be deleted for each recovered TRV
        assert mock_ir.async_delete_issue.call_count == 2

    @pytest.mark.asyncio
    async def test_clears_stale_issue_even_without_devices_errors(
        self, mock_bt_instance
    ):
        """A stale issue is cleared even when entity was never tracked as errored."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("heat")
        mock_bt_instance.devices_errors = list[str]()

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        # delete is called idempotently for every available entity
        assert mock_ir.async_delete_issue.call_count == 2

    @pytest.mark.asyncio
    async def test_partial_unavailability_clears_available(self, mock_bt_instance):
        """Available TRVs are processed even when another TRV is unavailable."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        def mock_get(entity_id):
            value = "unavailable" if entity_id == "climate.trv_1" else "heat"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get
        mock_bt_instance._critical_grace_until = (
            mock_bt_instance.clock.now() - timedelta(minutes=1)
        )
        mock_bt_instance.devices_errors = ["climate.trv_2"]

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        # trv_1 (unavailable) added to errors and issue created
        assert "climate.trv_1" in mock_bt_instance.devices_errors
        # trv_2 (available) recovered — removed from errors and issue deleted
        assert "climate.trv_2" not in mock_bt_instance.devices_errors
        assert mock_ir.async_create_issue.called
        assert mock_ir.async_delete_issue.called


class TestCheckCriticalEntitiesBattery:
    """Battery-refresh de-duplication in check_critical_entities.

    check_critical_entities runs on nearly every event, so it must not read a
    battery entity on every call. A read happens only on the first pass
    (battery still unpopulated), when a TRV recovers, or when the battery
    entity reports a level other than the stored one.
    """

    @staticmethod
    def _make_available(mock_bt_instance, batteries=None):
        """Make every TRV available and each battery entity report its level.

        ``batteries`` maps battery entity ids to the level they report; every
        other lookup answers with ``heat``.
        """
        levels = batteries or {}
        mock_bt_instance.hass.states.get.side_effect = lambda entity_id: State(
            entity_id, levels.get(entity_id, "heat")
        )
        mock_bt_instance.devices_errors = list[str]()
        return mock_bt_instance

    @staticmethod
    async def _reads(mock_bt_instance):
        """Run one critical-entity pass and report the battery reads it did."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        with (
            patch("custom_components.better_thermostat.utils.watcher.ir"),
            patch(
                "custom_components.better_thermostat.utils.watcher.get_battery_status"
            ) as read_battery,
        ):
            await check_critical_entities(mock_bt_instance)
        return read_battery.call_count

    @pytest.mark.asyncio
    async def test_no_read_when_battery_already_populated(self, mock_bt_instance):
        """Steady state: populated battery values are not read again."""
        bt = self._make_available(
            mock_bt_instance, {"sensor.b1": "80", "sensor.b2": "90"}
        )
        bt.devices_states = {
            "climate.trv_1": {"battery_id": "sensor.b1", "battery": "80"},
            "climate.trv_2": {"battery_id": "sensor.b2", "battery": "90"},
        }

        assert await self._reads(bt) == 0

    @pytest.mark.asyncio
    async def test_read_when_a_battery_reports_a_new_level(self, mock_bt_instance):
        """A battery whose entity moved on is read while its TRV stays up."""
        bt = self._make_available(
            mock_bt_instance, {"sensor.b1": "79", "sensor.b2": "90"}
        )
        bt.devices_states = {
            "climate.trv_1": {"battery_id": "sensor.b1", "battery": "80"},
            "climate.trv_2": {"battery_id": "sensor.b2", "battery": "90"},
        }

        assert await self._reads(bt) == 1

    @pytest.mark.asyncio
    async def test_read_on_initial_unpopulated_battery(self, mock_bt_instance):
        """First pass: an unpopulated battery is read once per TRV."""
        bt = self._make_available(mock_bt_instance)
        bt.devices_states = {
            "climate.trv_1": {"battery_id": "sensor.b1", "battery": None},
            "climate.trv_2": {"battery_id": "sensor.b2", "battery": None},
        }

        assert await self._reads(bt) == 2

    @pytest.mark.asyncio
    async def test_read_on_recovery_even_if_populated(self, mock_bt_instance):
        """A recovering TRV refreshes battery even if a value already exists."""
        bt = self._make_available(mock_bt_instance)
        bt.devices_errors = ["climate.trv_1", "climate.trv_2"]
        bt.devices_states = {
            "climate.trv_1": {"battery_id": "sensor.b1", "battery": "80"},
            "climate.trv_2": {"battery_id": "sensor.b2", "battery": "90"},
        }

        assert await self._reads(bt) == 2

    @pytest.mark.asyncio
    async def test_no_read_when_entity_has_no_battery(self, mock_bt_instance):
        """Entities without a battery id are never read in steady state."""
        bt = self._make_available(mock_bt_instance)
        bt.devices_states = BatteryStates(
            {
                "climate.trv_1": {"battery_id": None, "battery": None},
                "climate.trv_2": {},
            }
        )

        assert await self._reads(bt) == 0


class TestGetBatteryStatus:
    """Reading a battery entity that has nothing to report.

    A battery entity is offline exactly when its device is, which is also
    when the read is triggered, so "no level yet" is the normal case rather
    than the exception.
    """

    TRV = "climate.trv_1"

    @staticmethod
    def _reporting(mock_bt_instance, level):
        """Make the mapped battery entity report ``level`` (None: no state)."""
        mock_bt_instance.hass.states.get.side_effect = lambda entity_id: (
            None if level is None else State(entity_id, level)
        )

    def _bt(self, mock_bt_instance, level):
        """Give the TRV a mapped battery entity reporting ``level``."""
        mock_bt_instance.devices_states = {
            self.TRV: {"battery_id": "sensor.trv_1_battery", "battery": None}
        }
        self._reporting(mock_bt_instance, level)
        return mock_bt_instance

    def test_an_unavailable_battery_entity_leaves_the_reading_unset(
        self, mock_bt_instance
    ):
        """An "unavailable" battery entity has no reading to store."""
        from custom_components.better_thermostat.utils.watcher import get_battery_status

        bt = self._bt(mock_bt_instance, "unavailable")

        get_battery_status(bt, self.TRV)

        assert bt.devices_states[self.TRV]["battery"] is None

    @pytest.mark.parametrize(
        "devices_states",
        [{}, {TRV: {"battery": None}}],
        ids=["device_not_mapped", "no_battery_entity"],
    )
    def test_a_device_without_a_battery_entity_reads_nothing(
        self, mock_bt_instance, devices_states
    ):
        """A device with no battery entity mapped to it has nothing to read."""
        from custom_components.better_thermostat.utils.watcher import get_battery_status

        mock_bt_instance.devices_states = devices_states

        get_battery_status(mock_bt_instance, self.TRV)

        mock_bt_instance.hass.states.get.assert_not_called()
        mock_bt_instance.async_write_ha_state.assert_not_called()

    def test_a_battery_entity_without_a_level_yet_leaves_the_reading_unset(
        self, mock_bt_instance
    ):
        """A battery entity that has not published yet reports "unknown"."""
        from custom_components.better_thermostat.utils.watcher import get_battery_status

        bt = self._bt(mock_bt_instance, "unknown")

        get_battery_status(bt, self.TRV)

        assert bt.devices_states[self.TRV]["battery"] is None

    def test_the_battery_is_read_again_once_the_device_is_back(self, mock_bt_instance):
        """A device offline at startup still gets a battery level afterwards.

        Nothing watches the battery entity itself, so only a later pass can
        ask again. A device that was away when it was first asked has to stay
        askable.
        """
        from custom_components.better_thermostat.utils.watcher import (
            BATTERY_REREAD_DELAY_SECONDS,
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "unavailable")
        get_battery_status(bt, self.TRV)

        self._reporting(bt, "87")
        bt.clock.advance(BATTERY_REREAD_DELAY_SECONDS)
        refresh_battery_reading(bt, self.TRV, recovered=False)

        assert bt.devices_states[self.TRV]["battery"] == "87"

    def test_a_pending_retry_outranks_the_level_it_was_scheduled_over(
        self, mock_bt_instance
    ):
        """A stored level is the one from before the entity went quiet.

        The device came back and was asked; its battery entity had nothing
        to say, so the older reading is still standing. Treating that
        reading as an answer would retire the retry it was scheduled over,
        and the level would stay at the pre-outage value until the next
        outage happened to schedule another one.
        """
        from custom_components.better_thermostat.utils.watcher import (
            BATTERY_REREAD_DELAY_SECONDS,
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "87")
        get_battery_status(bt, self.TRV)
        assert bt.devices_states[self.TRV]["battery"] == "87"

        self._reporting(bt, "unavailable")
        refresh_battery_reading(bt, self.TRV, recovered=True)
        assert bt.devices_states[self.TRV]["battery"] == "87"

        self._reporting(bt, "91")
        bt.clock.advance(BATTERY_REREAD_DELAY_SECONDS)
        refresh_battery_reading(bt, self.TRV, recovered=False)

        assert bt.devices_states[self.TRV]["battery"] == "91"

    def test_a_battery_without_a_level_is_not_read_on_every_pass(
        self, mock_bt_instance
    ):
        """The retries wait, because the checks around them do not.

        Both availability checks run on nearly every event, so an entity
        that is away for an evening would otherwise cost a read on each of
        them.
        """
        from custom_components.better_thermostat.utils.watcher import (
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "unavailable")
        get_battery_status(bt, self.TRV)

        # A level is on offer again, so only the pause can keep it unread.
        self._reporting(bt, "87")
        bt.clock.advance(1.0)
        refresh_battery_reading(bt, self.TRV, recovered=False)

        assert bt.devices_states[self.TRV]["battery"] is None

    def test_a_recovering_device_is_asked_without_waiting_out_the_pause(
        self, mock_bt_instance
    ):
        """Recovery is worth a read whatever the last one found."""
        from custom_components.better_thermostat.utils.watcher import (
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "unavailable")
        get_battery_status(bt, self.TRV)

        self._reporting(bt, "87")
        refresh_battery_reading(bt, self.TRV, recovered=True)

        assert bt.devices_states[self.TRV]["battery"] == "87"

    def test_a_new_level_from_the_battery_entity_replaces_the_stored_one(
        self, mock_bt_instance
    ):
        """A battery ages while its device stays available the whole time.

        The level has to follow the battery entity on an ordinary pass, or
        it stays at whatever the first read found until the next outage.
        """
        from custom_components.better_thermostat.utils.watcher import (
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "87")
        get_battery_status(bt, self.TRV)

        self._reporting(bt, "82")
        refresh_battery_reading(bt, self.TRV, recovered=False)

        assert bt.devices_states[self.TRV]["battery"] == "82"

    def test_an_unchanged_level_is_not_written_again(self, mock_bt_instance):
        """A level already on record costs no entity state write."""
        from custom_components.better_thermostat.utils.watcher import (
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "87")
        get_battery_status(bt, self.TRV)
        bt.async_write_ha_state.reset_mock()

        refresh_battery_reading(bt, self.TRV, recovered=False)

        bt.async_write_ha_state.assert_not_called()
        assert bt.devices_states[self.TRV]["battery"] == "87"

    @pytest.mark.parametrize("live", ["unavailable", "unknown", None])
    def test_a_battery_entity_without_a_level_keeps_the_stored_one(
        self, mock_bt_instance, live
    ):
        """A battery entity with nothing to say does not replace the last level.

        Nor does it hold up the next one: the level it reports once it is back
        is read on the pass that sees it.
        """
        from custom_components.better_thermostat.utils.watcher import (
            get_battery_status,
            refresh_battery_reading,
        )

        bt = self._bt(mock_bt_instance, "87")
        get_battery_status(bt, self.TRV)
        bt.async_write_ha_state.reset_mock()

        self._reporting(bt, live)
        refresh_battery_reading(bt, self.TRV, recovered=False)

        bt.async_write_ha_state.assert_not_called()
        assert bt.devices_states[self.TRV]["battery"] == "87"

        self._reporting(bt, "80")
        bt.clock.advance(1.0)
        refresh_battery_reading(bt, self.TRV, recovered=False)

        assert bt.devices_states[self.TRV]["battery"] == "80"


class TestCheckAndUpdateDegradedMode:
    """Tests for check_and_update_degraded_mode function."""

    @pytest.mark.asyncio
    async def test_sets_degraded_mode_when_optional_sensor_unavailable(
        self, mock_bt_instance
    ):
        """Test that degraded_mode is set when an optional sensor is unavailable."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        def mock_get(entity_id):
            if entity_id == "binary_sensor.window":
                value = "unavailable"
            else:
                value = "20.0"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is True
        assert mock_bt_instance.kernel_state.control_mode.degraded is True
        assert "binary_sensor.window" in mock_bt_instance.unavailable_sensors

    @pytest.mark.asyncio
    async def test_sets_degraded_mode_when_door_sensor_unavailable(
        self, mock_bt_instance
    ):
        """A dead door sensor surfaces as degraded mode.

        It counts as closed, so heating continues and nothing else in the
        system reacts — without the annunciation the outage is invisible.
        """
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.door_sensor_entity_id = "binary_sensor.door"

        def mock_get(entity_id):
            if entity_id == "binary_sensor.door":
                value = "unavailable"
            else:
                value = "20.0"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is True
        assert mock_bt_instance.kernel_state.control_mode.degraded is True
        assert "binary_sensor.door" in mock_bt_instance.unavailable_sensors
        assert mock_ir.async_create_issue.called

    @pytest.mark.asyncio
    async def test_ladder_reaches_hold_when_all_trvs_unavailable(
        self, mock_bt_instance
    ):
        """A full TRV outage steps the ladder down to HOLD and requests control.

        Stored temperatures from before the outage must not keep the
        ladder off the HOLD rung.
        """
        from custom_components.better_thermostat.core.fsm.control_mode import (
            ControlMode,
        )
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        for trv in mock_bt_instance.real_trvs.values():
            trv.current_temperature = 21.0
        # ``in_maintenance`` is a read-only property, so the stand-in would
        # answer it with a truthy mock and suppress the control request.
        mock_bt_instance.in_maintenance = False
        mock_bt_instance.control_queue_task = asyncio.Queue(maxsize=1)

        def mock_get(entity_id):
            value = "unavailable"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_and_update_degraded_mode(mock_bt_instance)
            assert mock_bt_instance.control_queue_task.empty()
            # Downgrades commit after the down-debounce window.
            mock_bt_instance.clock.advance(121.0)
            await check_and_update_degraded_mode(mock_bt_instance)

        assert mock_bt_instance.kernel_state.control_mode.mode == ControlMode.HOLD
        assert mock_bt_instance.control_queue_task.qsize() == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reported", "rung"),
        [
            pytest.param(21.0, "sensor_fallback", id="usable"),
            pytest.param(126.5, "hold", id="marker"),
            pytest.param("not a number", "hold", id="non_numeric"),
        ],
    )
    async def test_a_trv_counts_for_the_ladder_only_on_a_temperature_it_reports(
        self, mock_bt_instance, reported, rung
    ):
        """A stored TRV reading keeps the ladder off HOLD only while the TRV confirms it.

        The handler keeps the stored reading across a report it cannot use,
        so a TRV that goes on reporting a marker or garbage would otherwise
        hold the room on SENSOR_FALLBACK with a value it no longer reports.
        """
        from custom_components.better_thermostat.core.fsm.control_mode import (
            ControlMode,
        )
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        for trv in mock_bt_instance.real_trvs.values():
            trv.current_temperature = 21.0

        def mock_get(entity_id):
            if entity_id in mock_bt_instance.real_trvs:
                return State(entity_id, "heat", {"current_temperature": reported})
            if entity_id == "sensor.room_temp":
                return State(entity_id, "unavailable")
            return State(entity_id, "20.0")

        mock_bt_instance.hass.states.get.side_effect = mock_get
        mock_bt_instance.hass.config.units.temperature_unit = "°C"

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_and_update_degraded_mode(mock_bt_instance)
            mock_bt_instance.clock.advance(121.0)
            await check_and_update_degraded_mode(mock_bt_instance)

        assert mock_bt_instance.kernel_state.control_mode.mode == ControlMode(rung)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reading", ["126.5", "-60.0", "not a number"])
    async def test_ladder_falls_back_when_the_room_sensor_reports_nonsense(
        self, mock_bt_instance, reading
    ):
        """An available room sensor without a plausible reading steps the ladder down.

        The room has no temperature to control on either way, so the TRV
        temperature takes over as it does for a lost sensor. The sensor is
        still reachable, so it is not reported as unavailable.
        """
        from custom_components.better_thermostat.core.fsm.control_mode import (
            ControlMode,
        )
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        for trv in mock_bt_instance.real_trvs.values():
            trv.current_temperature = 21.0

        def mock_get(entity_id):
            if entity_id in mock_bt_instance.real_trvs:
                return State(entity_id, "heat", {"current_temperature": 21.0})
            value = reading if entity_id == "sensor.room_temp" else "20.0"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get
        mock_bt_instance.hass.config.units.temperature_unit = "°C"

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_and_update_degraded_mode(mock_bt_instance)
            mock_bt_instance.clock.advance(121.0)
            await check_and_update_degraded_mode(mock_bt_instance)

        assert (
            mock_bt_instance.kernel_state.control_mode.mode
            == ControlMode.SENSOR_FALLBACK
        )
        assert "sensor.room_temp" not in mock_bt_instance.unavailable_sensors

    @pytest.mark.asyncio
    async def test_no_degraded_mode_when_all_sensors_available(self, mock_bt_instance):
        """Test that degraded_mode is False when all sensors are available."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("20.0")

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is False
        assert mock_bt_instance.kernel_state.control_mode.degraded is False
        assert mock_bt_instance.unavailable_sensors == []

    @pytest.mark.asyncio
    async def test_includes_room_sensor_in_unavailable_list(self, mock_bt_instance):
        """Test that room temperature sensor is added to unavailable list when unavailable."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        def mock_get(entity_id):
            if entity_id == "sensor.room_temp":
                value = "unavailable"
            else:
                value = "20.0"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is True
        assert "sensor.room_temp" in mock_bt_instance.unavailable_sensors

    # The fixture configures four optional sensors plus the room sensor.
    WATCHED_SENSORS = (
        "binary_sensor.window",
        "sensor.humidity",
        "sensor.outdoor_temp",
        "weather.home",
        "sensor.room_temp",
    )

    @staticmethod
    def _all_sensors_reporting(mock_bt_instance):
        """Make every entity lookup return an available state."""
        mock_bt_instance.hass.states.get.side_effect = lambda entity_id: State(
            entity_id, "20.0"
        )

    @staticmethod
    def _with_batteries(mock_bt_instance, *, battery, live=None):
        """Give every watched sensor a battery entity in the given read state.

        ``battery`` is the stored level and ``live`` the one the battery
        entity reports, the stored one unless given. Every other lookup
        answers with a temperature.
        """
        mock_bt_instance.devices_states = {
            entity: {"battery_id": f"{entity}_battery", "battery": battery}
            for entity in TestCheckAndUpdateDegradedMode.WATCHED_SENSORS
        }
        reported = {
            f"{entity}_battery": battery if live is None else live
            for entity in TestCheckAndUpdateDegradedMode.WATCHED_SENSORS
        }
        mock_bt_instance.hass.states.get.side_effect = lambda entity_id: State(
            entity_id, reported.get(entity_id, "20.0")
        )

    @staticmethod
    async def _run(mock_bt_instance):
        """Run one degraded-mode pass and report the battery reads it did."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        with (
            patch("custom_components.better_thermostat.utils.watcher.ir"),
            patch(
                "custom_components.better_thermostat.utils.watcher.get_battery_status"
            ) as read_battery,
        ):
            await check_and_update_degraded_mode(mock_bt_instance)
        return read_battery.call_count

    @pytest.mark.asyncio
    async def test_reads_batteries_while_they_are_still_unpopulated(
        self, mock_bt_instance
    ):
        """First pass after startup: every available sensor gets one read."""
        self._with_batteries(mock_bt_instance, battery=None, live="87")

        assert await self._run(mock_bt_instance) == len(self.WATCHED_SENSORS)

    @pytest.mark.asyncio
    async def test_does_not_reread_batteries_that_are_already_known(
        self, mock_bt_instance
    ):
        """This runs on nearly every event, so a known battery reads nothing.

        Every read costs an entity state write, and a battery whose value is
        already on record has nothing new to report.
        """
        self._with_batteries(mock_bt_instance, battery="87")

        assert await self._run(mock_bt_instance) == 0

    @pytest.mark.asyncio
    async def test_rereads_batteries_that_report_a_new_level(self, mock_bt_instance):
        """A battery ages while its sensor stays available."""
        self._with_batteries(mock_bt_instance, battery="87", live="82")

        assert await self._run(mock_bt_instance) == len(self.WATCHED_SENSORS)

    @pytest.mark.asyncio
    async def test_rereads_the_battery_of_a_sensor_that_just_recovered(
        self, mock_bt_instance
    ):
        """A sensor back from an outage may carry a stale battery reading."""
        self._with_batteries(mock_bt_instance, battery="87")
        # The previous pass found this one unavailable.
        mock_bt_instance.unavailable_sensors = ["sensor.humidity"]

        assert await self._run(mock_bt_instance) == 1

    @pytest.mark.asyncio
    async def test_skips_a_recovered_sensor_that_has_no_battery_entity(
        self, mock_bt_instance
    ):
        """Recovery alone is not a reason to read: there has to be something to read.

        ``get_battery_status`` returns immediately for an entity with no
        mapped battery, so asking for one yields nothing.
        """
        mock_bt_instance.devices_states = BatteryStates()
        self._all_sensors_reporting(mock_bt_instance)
        mock_bt_instance.unavailable_sensors = list(self.WATCHED_SENSORS)

        assert await self._run(mock_bt_instance) == 0


class TestRungChangeRequestsControl:
    """A committed ladder rung drives the devices from the new source at once.

    A calibration mode that does not recompute on its own gives the room no
    other reason to run a control cycle, so the room temperature the new rung
    selects would otherwise wait for the next unrelated trigger.
    """

    ROOM_SENSOR = "sensor.room_temp"

    @staticmethod
    def _prepare(mock_bt_instance, *, room_sensor_available):
        """Report every entity, the room sensor as given, and idle the queue."""

        def states_get(entity_id):
            if (
                entity_id == TestRungChangeRequestsControl.ROOM_SENSOR
                and not room_sensor_available
            ):
                return State(entity_id, "unavailable")
            if entity_id in mock_bt_instance.real_trvs:
                return State(entity_id, "heat", {"current_temperature": 21.0})
            return State(entity_id, "20.0")

        mock_bt_instance.hass.states.get.side_effect = states_get
        mock_bt_instance.hass.config.units.temperature_unit = "°C"
        for trv in mock_bt_instance.real_trvs.values():
            trv.current_temperature = 21.0
        mock_bt_instance.in_maintenance = False
        mock_bt_instance.control_queue_task = asyncio.Queue(maxsize=1)

    @staticmethod
    async def _pass(mock_bt_instance):
        """Run one degraded-mode pass."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_and_update_degraded_mode(mock_bt_instance)

    @pytest.mark.asyncio
    async def test_a_committed_downgrade_requests_a_control_cycle(
        self, mock_bt_instance
    ):
        """Falling back to the TRV temperatures is acted on when it commits."""
        from custom_components.better_thermostat.core.fsm.control_mode import (
            ControlMode,
        )

        self._prepare(mock_bt_instance, room_sensor_available=False)

        await self._pass(mock_bt_instance)
        assert mock_bt_instance.kernel_state.control_mode.mode == ControlMode.OPTIMAL
        assert mock_bt_instance.control_queue_task.empty()

        mock_bt_instance.clock.advance(121.0)
        await self._pass(mock_bt_instance)

        assert (
            mock_bt_instance.kernel_state.control_mode.mode
            == ControlMode.SENSOR_FALLBACK
        )
        assert mock_bt_instance.control_queue_task.qsize() == 1

    @pytest.mark.asyncio
    async def test_a_committed_recovery_requests_a_control_cycle(
        self, mock_bt_instance
    ):
        """Returning to the room sensor is acted on when it commits."""
        from custom_components.better_thermostat.core.fsm.control_mode import (
            ControlMode,
            ControlModeState,
        )

        self._prepare(mock_bt_instance, room_sensor_available=True)
        mock_bt_instance.kernel_state = replace(
            mock_bt_instance.kernel_state,
            control_mode=ControlModeState(mode=ControlMode.SENSOR_FALLBACK),
        )

        await self._pass(mock_bt_instance)
        assert (
            mock_bt_instance.kernel_state.control_mode.mode
            == ControlMode.SENSOR_FALLBACK
        )
        assert mock_bt_instance.control_queue_task.empty()

        mock_bt_instance.clock.advance(301.0)
        await self._pass(mock_bt_instance)

        assert mock_bt_instance.kernel_state.control_mode.mode == ControlMode.OPTIMAL
        assert mock_bt_instance.control_queue_task.qsize() == 1

    @pytest.mark.asyncio
    async def test_a_rung_change_during_valve_maintenance_requests_nothing(
        self, mock_bt_instance
    ):
        """Valve maintenance keeps control of the valves until it ends."""
        from custom_components.better_thermostat.core.fsm.control_mode import (
            ControlMode,
        )

        self._prepare(mock_bt_instance, room_sensor_available=False)
        mock_bt_instance.in_maintenance = True

        await self._pass(mock_bt_instance)
        mock_bt_instance.clock.advance(121.0)
        await self._pass(mock_bt_instance)

        assert (
            mock_bt_instance.kernel_state.control_mode.mode
            == ControlMode.SENSOR_FALLBACK
        )
        assert mock_bt_instance.control_queue_task.empty()


class TestRoomSensorOutageWarning:
    """The warning about falling back to the TRV internal temperature.

    The fallback is silent by design, so the warning is the only trace of it
    a user gets. The check that emits it runs on every trigger, while the
    outage it reports lasts until the sensor comes back.
    """

    ROOM_SENSOR = "sensor.room_temp"
    MESSAGE = "Room temperature sensor"

    @staticmethod
    def _room_sensor(mock_bt_instance, *, available):
        """Make the room sensor report a temperature, or drop out."""

        def states_get(entity_id):
            if entity_id == TestRoomSensorOutageWarning.ROOM_SENSOR and not available:
                return State(entity_id, "unavailable")
            return State(entity_id, "20.0")

        mock_bt_instance.hass.states.get.side_effect = states_get

    @staticmethod
    async def _pass(mock_bt_instance):
        """Run one degraded-mode pass."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            await check_and_update_degraded_mode(mock_bt_instance)

    def _warnings(self, caplog):
        """Count the room-sensor warnings logged so far."""
        return sum(self.MESSAGE in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_a_lasting_outage_is_reported_once(self, mock_bt_instance, caplog):
        """An outage is one event, however many triggers arrive during it."""
        mock_bt_instance.devices_states = BatteryStates()
        mock_bt_instance.unavailable_sensors = list[str]()
        self._room_sensor(mock_bt_instance, available=False)

        with caplog.at_level("WARNING"):
            for _ in range(3):
                await self._pass(mock_bt_instance)

        assert self._warnings(caplog) == 1

    @pytest.mark.asyncio
    async def test_a_second_outage_is_reported_again(self, mock_bt_instance, caplog):
        """Reporting once is per outage, not once for the lifetime of the entity."""
        mock_bt_instance.devices_states = BatteryStates()
        mock_bt_instance.unavailable_sensors = list[str]()

        with caplog.at_level("WARNING"):
            self._room_sensor(mock_bt_instance, available=False)
            await self._pass(mock_bt_instance)
            self._room_sensor(mock_bt_instance, available=True)
            await self._pass(mock_bt_instance)
            self._room_sensor(mock_bt_instance, available=False)
            await self._pass(mock_bt_instance)

        assert self._warnings(caplog) == 2


class TestDegradedModeGracePeriod:
    """Tests for the startup grace period that suppresses degraded-mode noise."""

    @staticmethod
    def _mock_get_with_unavailable(unavailable_id):
        def mock_get(entity_id):
            value = "unavailable" if entity_id == unavailable_id else "20.0"
            return State(entity_id, value)

        return mock_get

    @pytest.mark.asyncio
    async def test_warning_and_issue_when_grace_inactive(
        self, mock_bt_instance, caplog
    ):
        """No grace set → first degraded transition logs WARNING and raises issue."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.hass.states.get.side_effect = self._mock_get_with_unavailable(
            "binary_sensor.window"
        )
        mock_bt_instance.kernel_state = replace(
            mock_bt_instance.kernel_state,
            lifecycle=LifecycleState(phase=LifecyclePhase.STARTING, grace_until=None),
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                await check_and_update_degraded_mode(mock_bt_instance)

        assert any("Entering degraded mode" in r.message for r in caplog.records)
        assert mock_ir.async_create_issue.called
        assert mock_bt_instance._degraded_warning_emitted is True

    @pytest.mark.asyncio
    async def test_silent_during_grace_period(self, mock_bt_instance, caplog):
        """Grace active → degraded transition logs DEBUG, no issue, no WARNING."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.hass.states.get.side_effect = self._mock_get_with_unavailable(
            "binary_sensor.window"
        )
        mock_bt_instance.kernel_state = replace(
            mock_bt_instance.kernel_state,
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=mock_bt_instance.clock.now() + timedelta(minutes=5),
            ),
        )

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                await check_and_update_degraded_mode(mock_bt_instance)

        assert mock_bt_instance.kernel_state.control_mode.degraded is True
        assert not any("Entering degraded mode" in r.message for r in caplog.records)
        assert not mock_ir.async_create_issue.called
        assert mock_bt_instance._degraded_warning_emitted is False

    @pytest.mark.asyncio
    async def test_warns_after_grace_expires(self, mock_bt_instance, caplog):
        """Grace passed → still-degraded re-check logs WARNING and raises issue."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.hass.states.get.side_effect = self._mock_get_with_unavailable(
            "binary_sensor.window"
        )
        # Grace expired 1 minute ago
        mock_bt_instance.kernel_state = replace(
            mock_bt_instance.kernel_state,
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=mock_bt_instance.clock.now() - timedelta(minutes=1),
            ),
        )
        # Simulate that the silent-during-grace check already set degraded=True
        mock_bt_instance.degraded_mode = True

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                await check_and_update_degraded_mode(mock_bt_instance)

        assert any("Entering degraded mode" in r.message for r in caplog.records)
        assert mock_ir.async_create_issue.called
        assert mock_bt_instance._degraded_warning_emitted is True

    @pytest.mark.asyncio
    async def test_silent_recovery_during_grace(self, mock_bt_instance, caplog):
        """Recover during grace → no INFO log, no issue deleted (none was created)."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        # All sensors are available now
        mock_bt_instance.hass.states.get.side_effect = _answers_with("20.0")
        # Mock was previously set to degraded silently during grace
        mock_bt_instance.kernel_state = replace(
            mock_bt_instance.kernel_state,
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=mock_bt_instance.clock.now() + timedelta(minutes=5),
            ),
        )
        mock_bt_instance.degraded_mode = True
        mock_bt_instance._degraded_warning_emitted = False

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("INFO"):
                await check_and_update_degraded_mode(mock_bt_instance)

        assert mock_bt_instance.kernel_state.control_mode.degraded is False
        assert not any("Exiting degraded mode" in r.message for r in caplog.records)
        assert not mock_ir.async_delete_issue.called

    @pytest.mark.asyncio
    async def test_info_on_recovery_after_warned(self, mock_bt_instance, caplog):
        """Recover after we'd warned → INFO log + issue deleted."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("20.0")
        mock_bt_instance.degraded_mode = True
        mock_bt_instance._degraded_warning_emitted = True

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("INFO"):
                await check_and_update_degraded_mode(mock_bt_instance)

        assert mock_bt_instance.kernel_state.control_mode.degraded is False
        assert any("Exiting degraded mode" in r.message for r in caplog.records)
        assert mock_ir.async_delete_issue.called
        warned: bool = mock_bt_instance._degraded_warning_emitted
        assert warned is False

    @pytest.mark.asyncio
    async def test_no_double_warning(self, mock_bt_instance, caplog):
        """Subsequent check while already-warned → no second WARNING."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.hass.states.get.side_effect = self._mock_get_with_unavailable(
            "binary_sensor.window"
        )
        mock_bt_instance.degraded_mode = True
        mock_bt_instance._degraded_warning_emitted = True

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                await check_and_update_degraded_mode(mock_bt_instance)

        assert not any("Entering degraded mode" in r.message for r in caplog.records)
        assert not mock_ir.async_create_issue.called


class TestCoolerDegradedMode:
    """A cooler that goes unavailable is annunciated as degraded mode.

    Losing the cooler leaves the heating side running, so nothing else in
    the system reacts to the outage.
    """

    COOLER = "climate.ac"

    @staticmethod
    def _arm_grace(bt, delta):
        """Set the degraded-mode grace deadline to ``now + delta``."""
        bt.kernel_state = replace(
            bt.kernel_state,
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING, grace_until=bt.clock.now() + delta
            ),
        )

    @staticmethod
    def _only_dead(unavailable_id):
        """Build a states.get side effect where one entity is unavailable."""

        def mock_get(entity_id):
            value = "unavailable" if entity_id == unavailable_id else "20.0"
            return State(entity_id, value)

        return mock_get

    @pytest.mark.asyncio
    async def test_dead_cooler_enters_degraded_mode(self, mock_bt_instance, caplog):
        """The outage raises the same WARNING repair as an optional sensor."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance._unique_id = "entry_1"
        mock_bt_instance.cooler_entity_id = self.COOLER
        mock_bt_instance.hass.states.get.side_effect = self._only_dead(self.COOLER)
        self._arm_grace(mock_bt_instance, timedelta(minutes=-1))

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is True
        assert self.COOLER in mock_bt_instance.unavailable_sensors
        assert any("Entering degraded mode" in r.message for r in caplog.records)
        kwargs = mock_ir.async_create_issue.call_args.kwargs
        assert kwargs["issue_id"] == "entry_1_degraded_mode"
        assert kwargs["severity"] is mock_ir.IssueSeverity.WARNING

    @pytest.mark.asyncio
    async def test_dead_cooler_is_silent_during_the_grace_window(
        self, mock_bt_instance, caplog
    ):
        """The startup grace window defers the annunciation, as for the sensors."""
        from datetime import timedelta

        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance.cooler_entity_id = self.COOLER
        mock_bt_instance.hass.states.get.side_effect = self._only_dead(self.COOLER)
        self._arm_grace(mock_bt_instance, timedelta(minutes=5))

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("WARNING"):
                result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is True
        assert self.COOLER in mock_bt_instance.unavailable_sensors
        assert not any("Entering degraded mode" in r.message for r in caplog.records)
        assert not mock_ir.async_create_issue.called
        assert mock_bt_instance._degraded_warning_emitted is False

    @pytest.mark.asyncio
    async def test_recovered_cooler_clears_the_repair_issue(
        self, mock_bt_instance, caplog
    ):
        """A cooler that comes back leaves degraded mode and deletes the issue."""
        from custom_components.better_thermostat.utils.watcher import (
            check_and_update_degraded_mode,
        )

        mock_bt_instance._unique_id = "entry_1"
        mock_bt_instance.cooler_entity_id = self.COOLER
        mock_bt_instance.hass.states.get.side_effect = _answers_with("cool")
        mock_bt_instance._degraded_warning_emitted = True

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            with caplog.at_level("INFO"):
                result = await check_and_update_degraded_mode(mock_bt_instance)

        assert result is False
        assert mock_bt_instance.unavailable_sensors == []
        assert any("Exiting degraded mode" in r.message for r in caplog.records)
        assert mock_ir.async_delete_issue.call_args.args[-1] == "entry_1_degraded_mode"
        warned: bool = mock_bt_instance._degraded_warning_emitted
        assert warned is False

    @pytest.mark.asyncio
    async def test_dead_cooler_is_not_a_critical_entity(self, mock_bt_instance):
        """The cooler stays out of the repair path that reports lost control.

        ``check_critical_entities`` reads the TRVs only; a dead cooler
        raises no ``missing_entity`` repair.
        """
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
            get_critical_entities,
        )

        mock_bt_instance.cooler_entity_id = self.COOLER
        mock_bt_instance.hass.states.get.side_effect = self._only_dead(self.COOLER)

        assert self.COOLER not in get_critical_entities(mock_bt_instance)

        with patch("custom_components.better_thermostat.utils.watcher.ir") as mock_ir:
            await check_critical_entities(mock_bt_instance)

        assert mock_bt_instance.devices_errors == []
        assert not mock_ir.async_create_issue.called


class TestAwaitOptionalSensors:
    """Tests for await_optional_sensors retry logic."""

    @staticmethod
    def _run(coro):
        """Run a coroutine to completion on a fresh event loop."""
        import asyncio

        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def test_returns_empty_when_all_sensors_available_immediately(
        self, mock_bt_instance
    ):
        """All optional sensors available on first check → no sleep, empty result."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("20.0")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(
                mock_bt_instance, delays=(3, 5, 10), _sleep=fake_sleep
            )
        )

        assert result == []
        assert sleep_calls == [], "Should not sleep when all sensors are available"

    def test_returns_empty_when_no_optional_sensors_configured(self, mock_bt_instance):
        """No optional sensors configured → immediate empty result."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.outdoor_sensor_entity_id = None
        mock_bt_instance.flow_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(mock_bt_instance, delays=(3, 5), _sleep=fake_sleep)
        )

        assert result == []
        assert sleep_calls == []

    def test_waits_for_door_sensor(self, mock_bt_instance):
        """A door sensor that never comes online is reported as pending."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        # Only the door sensor is configured, and it stays unavailable.
        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.door_sensor_entity_id = "binary_sensor.door"
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.outdoor_sensor_entity_id = None
        mock_bt_instance.flow_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(mock_bt_instance, delays=(2, 4), _sleep=fake_sleep)
        )

        assert result == ["binary_sensor.door"]
        assert sleep_calls == [2, 4]

    def test_retries_until_sensor_comes_online(self, mock_bt_instance):
        """Sensor unavailable on first check, available on second → one sleep."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        # Only outdoor sensor configured
        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        call_count = 0

        def mock_get(entity_id):
            nonlocal call_count
            if entity_id == "sensor.outdoor_temp":
                call_count += 1
                # Unavailable on first call, available from second onwards
                return State(entity_id, "unavailable" if call_count <= 1 else "15.0")
            return State(entity_id, "20.0")

        mock_bt_instance.hass.states.get.side_effect = mock_get

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(
                mock_bt_instance, delays=(3, 5, 10), _sleep=fake_sleep
            )
        )

        assert result == []
        assert sleep_calls == [3], "Should sleep once (3 s) before sensor comes online"

    def test_returns_pending_after_all_retries_exhausted(self, mock_bt_instance):
        """Sensor stays unavailable through all retries → returned in pending list."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        # Only outdoor sensor configured, permanently unavailable
        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(
                mock_bt_instance, delays=(2, 4, 8), _sleep=fake_sleep
            )
        )

        assert result == ["sensor.outdoor_temp"]
        assert sleep_calls == [2, 4, 8], "Should sleep through all delays"

    def test_delays_are_increasing(self, mock_bt_instance):
        """Verify that the actual sleep durations match the configured delays."""
        from custom_components.better_thermostat.utils.watcher import (
            DEFAULT_OPTIONAL_SENSOR_DELAYS,
            await_optional_sensors,
        )

        # All sensors permanently unavailable
        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        self._run(await_optional_sensors(mock_bt_instance, _sleep=fake_sleep))

        assert sleep_calls == list(DEFAULT_OPTIONAL_SENSOR_DELAYS)
        # Verify delays are strictly increasing
        for i in range(1, len(sleep_calls)):
            assert sleep_calls[i] > sleep_calls[i - 1], (
                f"Delay {i} ({sleep_calls[i]}) should be greater than "
                f"delay {i - 1} ({sleep_calls[i - 1]})"
            )

    def test_default_delays_total_roughly_60s(self):
        """The default delays should sum to approximately 60 seconds."""
        from custom_components.better_thermostat.utils.watcher import (
            DEFAULT_OPTIONAL_SENSOR_DELAYS,
        )

        total = sum(DEFAULT_OPTIONAL_SENSOR_DELAYS)
        assert 55 <= total <= 65, f"Expected ~60 s total, got {total} s"

    def test_custom_delays_are_respected(self, mock_bt_instance):
        """Passing custom delays overrides the default schedule."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        custom = (1, 2)
        self._run(
            await_optional_sensors(mock_bt_instance, delays=custom, _sleep=fake_sleep)
        )

        assert sleep_calls == [1, 2]

    def test_partial_sensors_come_online(self, mock_bt_instance):
        """Some sensors come online while others stay unavailable."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        # Only outdoor + weather configured
        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None

        outdoor_calls = 0

        def mock_get(entity_id):
            nonlocal outdoor_calls
            if entity_id == "sensor.outdoor_temp":
                outdoor_calls += 1
                # Comes online after first sleep
                value = "unavailable" if outdoor_calls <= 1 else "12.0"
            elif entity_id == "weather.home":
                # Stays unavailable forever
                value = "unavailable"
            else:
                value = "20.0"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(
                mock_bt_instance, delays=(2, 4, 8), _sleep=fake_sleep
            )
        )

        # weather.home never comes online
        assert result == ["weather.home"]
        assert sleep_calls == [2, 4, 8]

    def test_final_check_after_last_sleep(self, mock_bt_instance):
        """Sensor comes online during the last sleep → caught by final check."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        get_count = 0

        def mock_get(entity_id):
            nonlocal get_count
            if entity_id == "sensor.outdoor_temp":
                get_count += 1
                # With delays=(2, 4):
                # loop check 1: get_count=1 → unavailable → sleep(2)
                # loop check 2: get_count=2 → unavailable → sleep(4)
                # final check:  get_count=3 → available
                value = "unavailable" if get_count <= 2 else "10.0"
            else:
                value = "20.0"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(mock_bt_instance, delays=(2, 4), _sleep=fake_sleep)
        )

        assert result == [], (
            "Sensor came online during last sleep, final check should catch it"
        )
        assert sleep_calls == [2, 4]

    def test_returns_immediately_when_already_removed(self, mock_bt_instance):
        """An entity torn down before the wait starts never checks a sensor."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        mock_bt_instance.is_removed = True

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_optional_sensors(
                mock_bt_instance, delays=(3, 5, 10), _sleep=fake_sleep
            )
        )

        assert result == []
        assert sleep_calls == []
        mock_bt_instance.hass.states.get.assert_not_called()

    def test_stops_early_when_removed_mid_wait(self, mock_bt_instance):
        """A teardown during the wait aborts the retry schedule immediately."""
        from custom_components.better_thermostat.utils.watcher import (
            await_optional_sensors,
        )

        mock_bt_instance.window_sensor_entity_id = None
        mock_bt_instance.humidity_sensor_entity_id = None
        mock_bt_instance.weather_entity_id = None

        mock_bt_instance.hass.states.get.side_effect = _answers_with(
            "unavailable"
        )  # never comes online

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)
            # Instance torn down while we were waiting.
            mock_bt_instance.is_removed = True

        result = self._run(
            await_optional_sensors(
                mock_bt_instance, delays=(3, 5, 10, 15), _sleep=fake_sleep
            )
        )

        # Only the first delay elapses; the post-sleep is_removed check returns
        # instead of running the remaining schedule.
        assert sleep_calls == [3]
        assert result == ["sensor.outdoor_temp"]


class TestAwaitCriticalEntities:
    """Tests for await_critical_entities retry logic.

    Mirrors TestAwaitOptionalSensors but for critical entities (TRVs), which
    on cloud-backed integrations (e.g. Tado) may take longer to initialise
    than Home Assistant itself.
    """

    @staticmethod
    def _run(coro):
        """Run a coroutine to completion on a fresh event loop."""
        import asyncio

        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def test_returns_empty_when_all_trvs_available_immediately(self, mock_bt_instance):
        """All TRVs available on first check → no sleep, empty result."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("heat")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_critical_entities(
                mock_bt_instance, delays=(3, 5, 10), _sleep=fake_sleep
            )
        )

        assert result == []
        assert sleep_calls == [], "Should not sleep when all TRVs are available"

    def test_returns_empty_when_no_trvs_configured(self, mock_bt_instance):
        """No critical entities configured → immediate empty result."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        mock_bt_instance.real_trvs = dict[str, Trv]()

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_critical_entities(mock_bt_instance, delays=(3, 5), _sleep=fake_sleep)
        )

        assert result == []
        assert sleep_calls == []

    def test_retries_until_trv_comes_online(self, mock_bt_instance):
        """TRV unavailable on first check, available on second → one sleep."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        # Single TRV configured
        mock_bt_instance.real_trvs = {
            "climate.trv_1": trv_record(entity_id="climate.trv_1")
        }

        call_count = 0

        def mock_get(entity_id):
            nonlocal call_count
            if entity_id == "climate.trv_1":
                call_count += 1
                # Unavailable on first call, available from second onwards
                value = "unavailable" if call_count <= 1 else "heat"
            else:
                value = "heat"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_critical_entities(
                mock_bt_instance, delays=(3, 5, 10), _sleep=fake_sleep
            )
        )

        assert result == []
        assert sleep_calls == [3], "Should sleep once (3 s) before TRV comes online"

    def test_stops_early_when_removed_mid_wait(self, mock_bt_instance):
        """A teardown during the wait aborts the retry schedule immediately."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        mock_bt_instance.real_trvs = {
            "climate.trv_1": trv_record(entity_id="climate.trv_1")
        }
        mock_bt_instance.hass.states.get.side_effect = _answers_with(
            "unavailable"
        )  # never comes online

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)
            # Instance torn down while we were waiting.
            mock_bt_instance.is_removed = True

        result = self._run(
            await_critical_entities(
                mock_bt_instance, delays=(3, 5, 10, 15), _sleep=fake_sleep
            )
        )

        # Only the first delay elapses; the post-sleep is_removed check returns
        # instead of running the remaining schedule.
        assert sleep_calls == [3]
        assert result == ["climate.trv_1"]

    def test_returns_pending_after_all_retries_exhausted(self, mock_bt_instance):
        """TRV stays unavailable through all retries → returned in pending list."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        mock_bt_instance.real_trvs = {
            "climate.trv_1": trv_record(entity_id="climate.trv_1")
        }

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_critical_entities(
                mock_bt_instance, delays=(2, 4, 8), _sleep=fake_sleep
            )
        )

        assert result == ["climate.trv_1"]
        assert sleep_calls == [2, 4, 8], "Should sleep through all delays"

    def test_default_delays_increasing_and_total_roughly_90s(self):
        """The wait is long enough for a slow integration and no longer.

        A cloud-backed valve can take most of a minute to publish after a
        restart, so the ladder has to outlast that; stretching it further
        only delays the repair issue for a device that is genuinely gone.
        The steps grow so the early passes are cheap.
        """
        from custom_components.better_thermostat.utils.watcher import (
            DEFAULT_CRITICAL_ENTITY_DELAYS,
        )

        total = sum(DEFAULT_CRITICAL_ENTITY_DELAYS)
        assert 80 <= total <= 100, f"Expected ~90 s total, got {total} s"
        for i in range(1, len(DEFAULT_CRITICAL_ENTITY_DELAYS)):
            assert (
                DEFAULT_CRITICAL_ENTITY_DELAYS[i]
                > DEFAULT_CRITICAL_ENTITY_DELAYS[i - 1]
            )

    def test_partial_trvs_come_online(self, mock_bt_instance):
        """One TRV comes online while another stays unavailable."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        mock_bt_instance.real_trvs = {
            "climate.trv_1": trv_record(entity_id="climate.trv_1"),
            "climate.trv_2": trv_record(entity_id="climate.trv_2"),
        }

        trv1_calls = 0

        def mock_get(entity_id):
            nonlocal trv1_calls
            if entity_id == "climate.trv_1":
                trv1_calls += 1
                # Comes online after first sleep
                value = "unavailable" if trv1_calls <= 1 else "heat"
            elif entity_id == "climate.trv_2":
                # Stays unavailable forever
                value = "unavailable"
            else:
                value = "heat"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_critical_entities(
                mock_bt_instance, delays=(2, 4, 8), _sleep=fake_sleep
            )
        )

        assert result == ["climate.trv_2"]
        assert sleep_calls == [2, 4, 8]

    def test_final_check_after_last_sleep(self, mock_bt_instance):
        """TRV comes online during the last sleep → caught by final check."""
        from custom_components.better_thermostat.utils.watcher import (
            await_critical_entities,
        )

        mock_bt_instance.real_trvs = {
            "climate.trv_1": trv_record(entity_id="climate.trv_1")
        }

        get_count = 0

        def mock_get(entity_id):
            nonlocal get_count
            if entity_id == "climate.trv_1":
                get_count += 1
                # With delays=(2, 4): unavailable for the two loop checks,
                # available on the final check.
                value = "unavailable" if get_count <= 2 else "heat"
            else:
                value = "heat"
            return State(entity_id, value)

        mock_bt_instance.hass.states.get.side_effect = mock_get

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        result = self._run(
            await_critical_entities(mock_bt_instance, delays=(2, 4), _sleep=fake_sleep)
        )

        assert result == [], (
            "TRV came online during last sleep, final check should catch it"
        )
        assert sleep_calls == [2, 4]


class TestBatteryStatusCalls:
    """Tests for battery status updates in entity checks."""

    @pytest.mark.asyncio
    async def test_check_critical_entities_calls_battery_status(self, mock_bt_instance):
        """check_critical_entities fetches battery for available TRVs on first pass."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("heat")
        # Battery still unpopulated -> the initial refresh must fire.
        mock_bt_instance.devices_states = {
            "climate.trv_1": {"battery_id": "sensor.b1", "battery": None},
            "climate.trv_2": {"battery_id": "sensor.b2", "battery": None},
        }

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            with patch(
                "custom_components.better_thermostat.utils.watcher.get_battery_status"
            ) as read_battery:
                await check_critical_entities(mock_bt_instance)

                # Should be called for each available TRV (2 TRVs in fixture)
                assert read_battery.call_count == 2

    @pytest.mark.asyncio
    async def test_check_critical_entities_no_battery_call_when_unavailable(
        self, mock_bt_instance
    ):
        """Test that get_battery_status is not called for unavailable TRVs."""
        from custom_components.better_thermostat.utils.watcher import (
            check_critical_entities,
        )

        mock_bt_instance.hass.states.get.side_effect = _answers_with("unavailable")

        with patch("custom_components.better_thermostat.utils.watcher.ir"):
            with patch(
                "custom_components.better_thermostat.utils.watcher.get_battery_status"
            ) as read_battery:
                await check_critical_entities(mock_bt_instance)

                # Should not be called for unavailable TRVs
                read_battery.assert_not_called()


class TestRoomSensorReading:
    """The room temperature read from the room sensor's state, in Celsius.

    A sensor that names its unit is read in that unit; one that names none
    reports in the Home Assistant system unit, like every other entity.
    """

    @pytest.mark.parametrize(
        ("system_unit", "attributes", "value", "expected"),
        [
            pytest.param("°F", {}, "68", 20.0, id="unitless-on-fahrenheit"),
            pytest.param("°C", {}, "20", 20.0, id="unitless-on-celsius"),
            pytest.param(
                "°F",
                {"unit_of_measurement": ""},
                "68",
                20.0,
                id="empty-unit-on-fahrenheit",
            ),
            pytest.param(
                "°F",
                {"unit_of_measurement": "°C"},
                "20",
                20.0,
                id="celsius-sensor-on-fahrenheit",
            ),
            pytest.param(
                "°C",
                {"unit_of_measurement": "°F"},
                "68",
                20.0,
                id="fahrenheit-sensor-on-celsius",
            ),
            pytest.param(
                "°C",
                {"unit_of_measurement": "°F", "temperature_unit": "°C"},
                "68",
                20.0,
                id="unit-of-measurement-over-other-unit-attribute",
            ),
        ],
    )
    def test_the_reading_is_in_celsius(
        self, mock_bt_instance, system_unit, attributes, value, expected
    ):
        """Each reading lands on the same Celsius value whatever unit carries it."""
        from custom_components.better_thermostat.utils.watcher import (
            room_sensor_reading,
        )

        mock_bt_instance.hass.config.units.temperature_unit = system_unit
        state = State("sensor.room_temp", value, attributes)

        assert room_sensor_reading(mock_bt_instance, state) == pytest.approx(expected)

    def test_a_unitless_fahrenheit_reading_is_not_taken_for_celsius(
        self, mock_bt_instance
    ):
        """50 °F is 10 °C, not the 50 °C the plausibility range would let pass."""
        from custom_components.better_thermostat.utils.watcher import (
            room_sensor_reading,
        )

        mock_bt_instance.hass.config.units.temperature_unit = "°F"
        state = State("sensor.room_temp", "50")

        assert room_sensor_reading(mock_bt_instance, state) == pytest.approx(10.0)
