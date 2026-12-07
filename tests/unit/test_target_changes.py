"""What moved the room's target, and who stood behind it."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from homeassistant.const import UnitOfTemperature
from homeassistant.core import Context
import pytest

from custom_components.better_thermostat.core.target_change import (
    TargetChange,
    TargetChangeActor,
    TargetChangeCause,
    actor_of,
)
from custom_components.better_thermostat.sensor import (
    BetterThermostatTargetChangeSensor,
)
from custom_components.better_thermostat.utils.target_changes import (
    TARGET_CHANGE_HISTORY,
    attribute_target_change,
    target_change_attributes,
    target_change_cause,
)
from tests.factories import ThermostatStandIn


def _tracking_thermostat(heat: float = 20.0, cool: float | None = None):
    bt = ThermostatStandIn(heat_target_temperature=heat, cool_target_temperature=cool)
    bt.target_changes.start_tracking()
    attribute_target_change(bt)
    return bt


class TestActor:
    @pytest.mark.parametrize("device_report", [True, False])
    def test_a_user_is_named_first(self, device_report):
        assert (
            actor_of(user_id="u", parent_id="p", device_report=device_report)
            is TargetChangeActor.USER
        )

    @pytest.mark.parametrize("device_report", [True, False])
    def test_a_parent_names_an_automation(self, device_report):
        assert (
            actor_of(user_id=None, parent_id="p", device_report=device_report)
            is TargetChangeActor.AUTOMATION
        )

    def test_a_bare_report_is_the_devices(self):
        assert (
            actor_of(user_id=None, parent_id=None, device_report=True)
            is TargetChangeActor.DEVICE
        )

    def test_a_bare_call_is_a_service_call(self):
        assert (
            actor_of(user_id=None, parent_id=None, device_report=False)
            is TargetChangeActor.SERVICE
        )


class TestTheLog:
    def test_nothing_is_recorded_before_tracking_starts(self):
        bt = ThermostatStandIn()
        bt.heat_target_temperature = 25.0
        assert attribute_target_change(bt) is None
        assert bt.target_changes.latest is None

    def test_the_first_targets_seen_are_the_reference(self):
        bt = _tracking_thermostat(heat=20.0)
        assert bt.target_changes.latest is None
        assert attribute_target_change(bt) is None

    def test_a_move_without_a_declared_cause_is_the_thermostats(self):
        bt = _tracking_thermostat(heat=20.0)
        bt.heat_target_temperature = 18.5

        change = attribute_target_change(bt)

        assert change is not None
        assert change.cause is TargetChangeCause.OTHER
        assert change.actor is TargetChangeActor.BETTER_THERMOSTAT
        assert (change.heat_before, change.heat_after) == (20.0, 18.5)
        assert bt.target_changes.latest is change

    def test_a_declared_cause_names_its_call(self):
        bt = _tracking_thermostat(heat=20.0, cool=25.0)
        call = Context(user_id="a-user")

        with target_change_cause(bt, TargetChangeCause.SET_TEMPERATURE, origin=call):
            bt.heat_target_temperature = 21.0
            bt.cool_target_temperature = 26.0

        change = bt.target_changes.latest
        assert change is not None
        assert change.cause is TargetChangeCause.SET_TEMPERATURE
        assert change.actor is TargetChangeActor.USER
        assert change.user_id == "a-user"
        assert change.context_id == call.id
        assert (change.cool_before, change.cool_after) == (25.0, 26.0)

    def test_a_cause_without_a_call_is_the_thermostats(self):
        bt = _tracking_thermostat(heat=20.0)

        with target_change_cause(bt, TargetChangeCause.RANGE):
            bt.heat_target_temperature = 19.0

        change = bt.target_changes.latest
        assert change is not None
        assert change.cause is TargetChangeCause.RANGE
        assert change.actor is TargetChangeActor.BETTER_THERMOSTAT

    def test_a_device_report_names_the_device(self):
        bt = _tracking_thermostat(heat=20.0)

        with target_change_cause(
            bt,
            TargetChangeCause.TRV,
            origin=Context(),
            device_report=True,
            entity_id="climate.trv",
        ):
            bt.heat_target_temperature = 22.0

        change = bt.target_changes.latest
        assert change is not None
        assert change.actor is TargetChangeActor.DEVICE
        assert change.entity_id == "climate.trv"

    def test_a_move_before_the_block_is_not_the_blocks(self):
        bt = _tracking_thermostat(heat=20.0)
        bt.heat_target_temperature = 19.0

        with target_change_cause(bt, TargetChangeCause.PRESET, origin=Context()):
            first = bt.target_changes.latest
            bt.heat_target_temperature = 17.0

        assert first is not None
        assert first.cause is TargetChangeCause.OTHER
        assert bt.target_changes.latest.cause is TargetChangeCause.PRESET
        assert bt.target_changes.latest.heat_before == 19.0

    def test_the_outer_cause_holds_inside_a_nested_one(self):
        bt = _tracking_thermostat(heat=20.0)

        with (
            target_change_cause(
                bt, TargetChangeCause.PRESET_TEMPERATURE, origin=Context()
            ),
            target_change_cause(
                bt, TargetChangeCause.SET_TEMPERATURE, origin=Context()
            ),
        ):
            bt.heat_target_temperature = 18.0

        assert bt.target_changes.latest.cause is TargetChangeCause.PRESET_TEMPERATURE
        assert bt.target_changes.declared is None

    def test_the_cause_ends_with_its_block_when_it_raises(self):
        bt = _tracking_thermostat(heat=20.0)

        with (
            pytest.raises(RuntimeError),
            target_change_cause(bt, TargetChangeCause.PRESET, origin=Context()),
        ):
            bt.heat_target_temperature = 18.0
            raise RuntimeError

        assert bt.target_changes.latest.cause is TargetChangeCause.PRESET
        assert bt.target_changes.declared is None

    def test_the_log_keeps_the_latest_changes_oldest_first(self):
        bt = _tracking_thermostat(heat=20.0)
        for step in range(TARGET_CHANGE_HISTORY + 1):
            bt.heat_target_temperature = 21.0 + step
            attribute_target_change(bt)

        history = bt.target_changes.history
        assert len(history) == TARGET_CHANGE_HISTORY
        assert history[0].heat_after == 22.0
        assert history[-1] is bt.target_changes.latest

    def test_a_block_that_moves_nothing_records_nothing(self):
        bt = _tracking_thermostat(heat=20.0)

        with target_change_cause(bt, TargetChangeCause.PRESET, origin=Context()):
            pass

        assert bt.target_changes.latest is None


def _hass(unit: UnitOfTemperature) -> MagicMock:
    hass = MagicMock()
    hass.config.units.temperature_unit = unit
    return hass


_CHANGE = TargetChange(
    cause=TargetChangeCause.TRV,
    actor=TargetChangeActor.DEVICE,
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
        assert sensor.options == [cause.value for cause in TargetChangeCause]
