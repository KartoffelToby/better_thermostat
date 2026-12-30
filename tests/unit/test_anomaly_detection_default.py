"""A thermostat watches its room unless the user switched the watching off.

The anomaly detection switch keeps what the user set. A thermostat without
a saved switch, a new one or one upgraded from a version without the
switch, starts with anomaly detection on.
"""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat import switch as switch_module

BT_ID = "bt_default"


def _at_startup(hass, saved: str | None) -> bool:
    """Return the startup setting of a thermostat whose switch saved ``saved``."""
    entity = er.async_get(hass).async_get_or_create(
        "switch", "better_thermostat", f"{BT_ID}_anomaly_detection"
    )
    stored = (
        SimpleNamespace(state=State(entity.entity_id, saved), extra_data=None)
        if saved is not None
        else None
    )
    cache = SimpleNamespace(async_get_stored_state=Mock(return_value=stored))
    with patch.object(switch_module.restore_state, "async_get", return_value=cache):
        return switch_module.anomaly_detection_at_startup(hass, BT_ID)


def test_a_new_thermostat_starts_with_anomaly_detection_on(hass):
    """Without a switch in the registry nothing was ever switched off."""
    assert switch_module.anomaly_detection_at_startup(hass, BT_ID) is True


@pytest.mark.parametrize("saved", [None, STATE_UNKNOWN, STATE_UNAVAILABLE])
def test_a_switch_without_a_saved_setting_starts_on(hass, saved):
    """A switch that saved no setting leaves the default."""
    assert _at_startup(hass, saved) is True


def test_a_switch_the_user_turned_off_stays_off(hass):
    """An upgrade does not switch back on what the user switched off."""
    assert _at_startup(hass, STATE_OFF) is False


def test_a_switch_the_user_left_on_stays_on(hass):
    """The saved setting is the one the thermostat starts with."""
    assert _at_startup(hass, STATE_ON) is True
