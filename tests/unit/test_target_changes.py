"""What moved the room's target, and who stood behind it."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from homeassistant.components.climate import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import Context
import pytest

from custom_components.better_thermostat.core.target_change import (
    ChangeActor,
    ChangeCause,
    TargetChange,
    actor_of,
)
from custom_components.better_thermostat.sensor import (
    BetterThermostatTargetChangeSensor,
)
from custom_components.better_thermostat.utils.preset_manager import PresetManager
from custom_components.better_thermostat.utils.target_changes import (
    TARGET_CHANGE_HISTORY,
    attribute_changes,
    change_cause,
    target_change_attributes,
)
from tests.factories import ThermostatStandIn


def _tracking_thermostat(heat: float = 20.0, cool: float | None = None):
    bt = ThermostatStandIn(
        heat_target_temperature=heat,
        cool_target_temperature=cool,
        hvac_mode=HVACMode.HEAT,
        preset_mgr=PresetManager(),
    )
    bt.target_changes.start_tracking()
    attribute_changes(bt)
    return bt


class TestActor:
    @pytest.mark.parametrize("device_report", [True, False])
    def test_a_user_is_named_first(self, device_report):
        assert (
            actor_of(user_id="u", parent_id="p", device_report=device_report)
            is ChangeActor.USER
        )

    @pytest.mark.parametrize("device_report", [True, False])
    def test_a_parent_names_an_automation(self, device_report):
        assert (
            actor_of(user_id=None, parent_id="p", device_report=device_report)
            is ChangeActor.AUTOMATION
        )

    def test_a_bare_report_is_the_devices(self):
        assert (
            actor_of(user_id=None, parent_id=None, device_report=True)
            is ChangeActor.DEVICE
        )

    def test_a_bare_call_is_a_service_call(self):
        assert (
            actor_of(user_id=None, parent_id=None, device_report=False)
            is ChangeActor.SERVICE
        )


class TestTheLog:
    def test_nothing_is_recorded_before_tracking_starts(self):
        bt = ThermostatStandIn()
        bt.heat_target_temperature = 25.0
        assert attribute_changes(bt) is None
        assert bt.target_changes.latest is None

    def test_the_first_targets_seen_are_the_reference(self):
        bt = _tracking_thermostat(heat=20.0)
        assert bt.target_changes.latest is None
        assert attribute_changes(bt) is None

    def test_a_move_without_a_declared_cause_is_the_thermostats(self):
        bt = _tracking_thermostat(heat=20.0)
        bt.heat_target_temperature = 18.5

        change = attribute_changes(bt)

        assert change is not None
        assert change.cause is ChangeCause.OTHER
        assert change.actor is ChangeActor.BETTER_THERMOSTAT
        assert (change.heat_before, change.heat_after) == (20.0, 18.5)
        assert bt.target_changes.latest is change

    def test_a_declared_cause_names_its_call(self):
        bt = _tracking_thermostat(heat=20.0, cool=25.0)
        call = Context(user_id="a-user")

        with change_cause(bt, ChangeCause.SET_TEMPERATURE, origin=call):
            bt.heat_target_temperature = 21.0
            bt.cool_target_temperature = 26.0

        change = bt.target_changes.latest
        assert change is not None
        assert change.cause is ChangeCause.SET_TEMPERATURE
        assert change.actor is ChangeActor.USER
        assert change.user_id == "a-user"
        assert change.context_id == call.id
        assert (change.cool_before, change.cool_after) == (25.0, 26.0)

    def test_a_cause_without_a_call_is_the_thermostats(self):
        bt = _tracking_thermostat(heat=20.0)

        with change_cause(bt, ChangeCause.RANGE):
            bt.heat_target_temperature = 19.0

        change = bt.target_changes.latest
        assert change is not None
        assert change.cause is ChangeCause.RANGE
        assert change.actor is ChangeActor.BETTER_THERMOSTAT

    def test_a_device_report_names_the_device(self):
        bt = _tracking_thermostat(heat=20.0)

        with change_cause(
            bt,
            ChangeCause.TRV,
            origin=Context(),
            device_report=True,
            entity_id="climate.trv",
        ):
            bt.heat_target_temperature = 22.0

        change = bt.target_changes.latest
        assert change is not None
        assert change.actor is ChangeActor.DEVICE
        assert change.entity_id == "climate.trv"

    def test_a_move_before_the_block_is_not_the_blocks(self):
        bt = _tracking_thermostat(heat=20.0)
        bt.heat_target_temperature = 19.0

        with change_cause(bt, ChangeCause.PRESET, origin=Context()):
            first = bt.target_changes.latest
            bt.heat_target_temperature = 17.0

        assert first is not None
        assert first.cause is ChangeCause.OTHER
        assert bt.target_changes.latest.cause is ChangeCause.PRESET
        assert bt.target_changes.latest.heat_before == 19.0

    def test_the_outer_cause_holds_inside_a_nested_one(self):
        bt = _tracking_thermostat(heat=20.0)

        with (
            change_cause(bt, ChangeCause.PRESET_TEMPERATURE, origin=Context()),
            change_cause(bt, ChangeCause.SET_TEMPERATURE, origin=Context()),
        ):
            bt.heat_target_temperature = 18.0

        assert bt.target_changes.latest.cause is ChangeCause.PRESET_TEMPERATURE
        assert bt.target_changes.declared is None

    def test_the_cause_ends_with_its_block_when_it_raises(self):
        bt = _tracking_thermostat(heat=20.0)

        with (
            pytest.raises(RuntimeError),
            change_cause(bt, ChangeCause.PRESET, origin=Context()),
        ):
            bt.heat_target_temperature = 18.0
            raise RuntimeError

        assert bt.target_changes.latest.cause is ChangeCause.PRESET
        assert bt.target_changes.declared is None

    def test_the_log_keeps_the_latest_changes_oldest_first(self):
        bt = _tracking_thermostat(heat=20.0)
        for step in range(TARGET_CHANGE_HISTORY + 1):
            bt.heat_target_temperature = 21.0 + step
            attribute_changes(bt)

        history = bt.target_changes.history
        assert len(history) == TARGET_CHANGE_HISTORY
        assert history[0].heat_after == 22.0
        assert history[-1] is bt.target_changes.latest

    def test_a_mode_and_a_preset_are_recorded_under_the_same_cause(self):
        bt = _tracking_thermostat(heat=20.0)
        call = Context(user_id="a-user")

        with change_cause(bt, ChangeCause.PRESET, origin=call):
            bt.preset_mgr.mode = "away"
            bt.hvac_mode = HVACMode.OFF
            bt.heat_target_temperature = 16.0

        mode = bt.target_changes.latest_mode
        assert mode is not None
        assert mode.cause is ChangeCause.PRESET
        assert mode.actor is ChangeActor.USER
        assert (mode.hvac_mode_before, mode.hvac_mode_after) == ("heat", "off")
        assert (mode.preset_before, mode.preset_after) == ("none", "away")
        assert bt.target_changes.latest.cause is ChangeCause.PRESET
        assert list(bt.target_changes.mode_history) == [mode]

    def test_a_move_inside_a_range_names_no_user(self):
        bt = _tracking_thermostat(heat=20.0)
        report = Context(user_id="a-user")

        with change_cause(bt, ChangeCause.RANGE, origin=report):
            bt.hvac_mode = HVACMode.OFF
            bt.heat_target_temperature = 19.0

        mode = bt.target_changes.latest_mode
        target = bt.target_changes.latest
        assert mode is not None
        assert target is not None
        assert mode.actor is ChangeActor.BETTER_THERMOSTAT
        assert (mode.user_id, target.user_id) == (None, None)
        assert (mode.context_id, target.context_id) == (report.id, report.id)

    def test_a_move_of_the_target_alone_records_no_mode_change(self):
        bt = _tracking_thermostat(heat=20.0)
        bt.heat_target_temperature = 21.0
        attribute_changes(bt)
        assert bt.target_changes.latest_mode is None

    def test_a_block_that_moves_nothing_records_nothing(self):
        bt = _tracking_thermostat(heat=20.0)

        with change_cause(bt, ChangeCause.PRESET, origin=Context()):
            pass

        assert bt.target_changes.latest is None


def _hass(unit: UnitOfTemperature) -> MagicMock:
    hass = MagicMock()
    hass.config.units.temperature_unit = unit
    return hass


_CHANGE = TargetChange(
    cause=ChangeCause.TRV,
    actor=ChangeActor.DEVICE,
    changed_at=datetime(2026, 12, 7, 12, 0, tzinfo=UTC),
    heat_before=20.0,
    heat_after=22.0,
    cool_before=None,
    cool_after=None,
    entity_id="climate.trv",
    user_id=None,
    context_id="ctx",
)


class TestTheSensor:
    def _sensor(self, latest: TargetChange | None):
        bt = ThermostatStandIn(unique_id="bt", device_info=None)
        bt.target_changes.latest = latest
        sensor = BetterThermostatTargetChangeSensor(bt)
        sensor.hass = _hass(UnitOfTemperature.CELSIUS)
        return sensor, bt

    def test_the_attributes_name_every_part_of_the_change(self):
        assert target_change_attributes(_CHANGE, _hass(UnitOfTemperature.CELSIUS)) == {
            "actor": "device",
            "changed_at": "2026-12-07T12:00:00+00:00",
            "heat_target_before": 20.0,
            "heat_target_after": 22.0,
            "cool_target_before": None,
            "cool_target_after": None,
            "source_entity_id": "climate.trv",
            "user_id": None,
            "context_id": "ctx",
            "temperature_unit": "°C",
        }

    def test_the_sensor_publishes_the_latest_change(self):
        sensor, _ = self._sensor(_CHANGE)
        sensor._update_state()
        assert sensor.native_value == "trv"
        assert sensor.extra_state_attributes == target_change_attributes(
            _CHANGE, sensor.hass
        )

    def test_the_targets_are_published_in_the_system_unit(self):
        attributes = target_change_attributes(
            _CHANGE, _hass(UnitOfTemperature.FAHRENHEIT)
        )
        assert attributes["heat_target_before"] == 68.0
        assert attributes["heat_target_after"] == 71.6
        assert attributes["cool_target_after"] is None

    def test_without_a_change_the_sensor_keeps_what_it_shows(self):
        sensor, _ = self._sensor(None)
        sensor._attr_native_value = "preset"
        sensor._update_state()
        assert sensor.native_value == "preset"

    def test_the_options_are_the_causes(self):
        sensor, _ = self._sensor(None)
        assert sensor.options == [cause.value for cause in ChangeCause]
