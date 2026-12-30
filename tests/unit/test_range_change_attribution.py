"""A move the range causes is the thermostat's, whatever report narrowed the range."""

from homeassistant.components.climate import HVACMode
from homeassistant.core import Context

from custom_components.better_thermostat.utils.preset_manager import PresetManager
from custom_components.better_thermostat.utils.target_changes import (
    ChangeActor,
    ChangeCause,
    attribute_changes,
    change_cause,
)
from tests.factories import ThermostatStandIn


def _tracking_thermostat(heat: float) -> ThermostatStandIn:
    bt = ThermostatStandIn(
        heat_target_temperature=heat,
        cool_target_temperature=None,
        hvac_mode=HVACMode.HEAT,
        preset_mgr=PresetManager(),
    )
    bt.target_changes.start_tracking()
    attribute_changes(bt)
    return bt


def test_a_range_a_report_narrowed_names_the_report_and_stays_the_thermostats():
    """The report gives the device and the context, not the actor."""
    bt = _tracking_thermostat(heat=24.0)
    report = Context(user_id="a-user")

    with change_cause(bt, ChangeCause.RANGE, origin=report, entity_id="climate.trv"):
        bt.heat_target_temperature = 22.0

    change = bt.target_changes.latest
    assert change is not None
    assert change.cause is ChangeCause.RANGE
    assert change.actor is ChangeActor.BETTER_THERMOSTAT
    assert change.entity_id == "climate.trv"
    assert change.context_id == report.id
    assert change.user_id is None
