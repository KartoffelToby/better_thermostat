"""Branch coverage for BetterThermostat temperature/feature properties.

Covers the clamping in target_temperature, the cooler-gated low/high targets,
the configured min/max bounds, the cooler-dependent supported_features, and
the outdoor-temperature read.
"""

from dataclasses import replace
import logging
from unittest.mock import MagicMock

from homeassistant.components.climate.const import ClimateEntityFeature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.decide import running_kernel_state
from tests.factories import ThermostatStandIn

_CLIMATE_LOGGER = "custom_components.better_thermostat.climate"


@pytest.fixture
def bt():
    """Minimal BetterThermostat mock for property access."""
    mock = ThermostatStandIn()
    mock.device_name = "Test BT"
    mock.heat_target_temperature = 21.0
    mock.cool_target_temperature = 25.0
    mock.bt_min_temp = 5.0
    mock.bt_max_temp = 30.0
    mock.cool_min_temperature = None
    mock.cool_max_temperature = None
    mock.cooler_entity_id = None
    mock.outdoor_sensor_entity_id = None
    mock.flow_sensor_entity_id = None
    mock.weather_entity_id = None
    return mock


def _prop(name, bt):
    return getattr(BetterThermostat, name).fget(bt)


# --- target_temperature (clamping) -----------------------------------------


def test_target_temperature_without_bounds(bt):
    """Without bounds the raw target is returned."""
    bt.bt_min_temp = None
    bt.bt_max_temp = None
    bt.heat_target_temperature = 99.0
    assert _prop("native_target_temperature", bt) == 99.0


def test_target_temperature_clamped_below_minimum(bt):
    """A target below min reads as min."""
    bt.heat_target_temperature = 2.0
    assert _prop("native_target_temperature", bt) == 5.0


def test_target_temperature_clamped_above_maximum(bt):
    """A target above max reads as max."""
    bt.heat_target_temperature = 99.0
    assert _prop("native_target_temperature", bt) == 30.0


def test_target_temperature_in_range(bt):
    """An in-range target is returned unchanged."""
    bt.heat_target_temperature = 21.0
    assert _prop("native_target_temperature", bt) == 21.0


# --- target_temperature_low / _high (cooler gated) -------------------------


def test_target_low_none_without_cooler(bt):
    """Without a cooler the low target is None."""
    bt.cooler_entity_id = None
    assert _prop("native_target_temperature_low", bt) is None


def test_target_low_is_heat_target_with_cooler(bt):
    """With a cooler the low target is the heat target."""
    bt.cooler_entity_id = "climate.cooler"
    assert _prop("native_target_temperature_low", bt) == 21.0


def test_target_high_none_without_cooler(bt):
    """Without a cooler the high target is None."""
    bt.cooler_entity_id = None
    assert _prop("native_target_temperature_high", bt) is None


def test_target_high_is_cool_target_with_cooler(bt):
    """With a cooler the high target is the cool target."""
    bt.cooler_entity_id = "climate.cooler"
    assert _prop("native_target_temperature_high", bt) == 25.0


# --- min_temp / max_temp (configured bounds) -------------------------------


def test_min_temperature_uses_configured(bt):
    """A configured min is returned directly."""
    assert _prop("min_temp", bt) == 5.0


def test_max_temperature_uses_configured(bt):
    """A configured max is returned directly."""
    assert _prop("max_temp", bt) == 30.0


def test_a_cooler_widens_the_published_range_to_its_own(bt):
    """The published range spans the heating and the cooling channel.

    Home Assistant checks both targets against the one range the entity
    publishes, so a cooling target only the cooler can hold has to fit in it.
    """
    bt.cooler_entity_id = "climate.cooler"
    bt.cool_min_temperature = 16.0
    bt.cool_max_temperature = 35.0
    assert (_prop("min_temp", bt), _prop("max_temp", bt)) == (5.0, 35.0)


def test_a_narrower_cooler_leaves_the_heater_range_published(bt):
    """A cooler inside the heater's range leaves the heating range reachable."""
    bt.cooler_entity_id = "climate.cooler"
    bt.cool_min_temperature = 16.0
    bt.cool_max_temperature = 28.0
    assert (_prop("min_temp", bt), _prop("max_temp", bt)) == (5.0, 30.0)


# --- supported_features (cooler dependent) ---------------------------------


def test_features_target_temperature_without_cooler(bt):
    """Without a cooler the single-setpoint feature is advertised."""
    bt.cooler_entity_id = None
    feats = _prop("supported_features", bt)
    assert feats & ClimateEntityFeature.TARGET_TEMPERATURE
    assert not (feats & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE)


def test_features_target_range_with_cooler(bt):
    """With a cooler the range feature is advertised instead."""
    bt.cooler_entity_id = "climate.cooler"
    feats = _prop("supported_features", bt)
    assert feats & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    assert not (feats & ClimateEntityFeature.TARGET_TEMPERATURE)


# --- contact_open (combined window/door gate) -------------------------------


@pytest.mark.parametrize(
    ("window_open", "door_open", "expected"),
    [
        (False, False, False),
        (True, False, True),
        (False, True, True),
        (True, True, True),
    ],
)
def test_contact_sensed_open_combines_window_and_door(
    bt, window_open, door_open, expected
):
    bt.window_open = window_open
    bt.door_open = door_open
    assert _prop("contact_sensed_open", bt) is expected


@pytest.mark.parametrize(
    ("window_detection", "sensed_open", "expected"),
    [
        (True, False, False),
        (True, True, True),
        (False, False, False),
        (False, True, False),
    ],
)
def test_contact_open_suppresses_heating_only_with_window_detection_on(
    bt, window_detection, sensed_open, expected
):
    """An open contact gates the shell's control paths only while detection is on."""
    bt.kernel_state = replace(running_kernel_state(), window_detection=window_detection)
    bt.contact_sensed_open = sensed_open
    assert _prop("contact_open", bt) is expected


@pytest.mark.parametrize(
    ("window_sensor", "door_sensor", "expected"),
    [
        (None, None, False),
        ("binary_sensor.window", None, True),
        (None, "binary_sensor.door", True),
    ],
)
def test_has_contact_sensor_names_either_kind(bt, window_sensor, door_sensor, expected):
    bt.window_sensor_entity_id = window_sensor
    bt.door_sensor_entity_id = door_sensor
    assert _prop("has_contact_sensor", bt) is expected


# --- _get_outdoor_temperature ------------------------------------------------------


def test_outdoor_temperature_none_without_sensor_or_weather(bt):
    """Without an outdoor sensor or a weather entity there is nothing to read."""
    assert BetterThermostat._get_outdoor_temperature(bt) is None


def test_outdoor_temperature_read_from_weather_without_sensor(bt):
    """Without an outdoor sensor the weather entity's temperature is used."""
    bt.weather_entity_id = "weather.home"
    bt.hass = MagicMock()
    bt.hass.states.get.return_value = State(
        "weather.home",
        "sunny",
        attributes={"temperature": 3.0, "temperature_unit": "°C"},
    )
    assert BetterThermostat._get_outdoor_temperature(bt) == 3.0


def test_outdoor_temperature_read_from_sensor_state(bt):
    """A numeric sensor state is returned in Celsius."""
    bt.outdoor_sensor_entity_id = "sensor.outdoor"
    bt.flow_sensor_entity_id = None
    bt.hass = MagicMock()
    bt.hass.states.get.return_value = State(
        "sensor.outdoor", "7.5", attributes={"unit_of_measurement": "°C"}
    )
    assert BetterThermostat._get_outdoor_temperature(bt) == 7.5


def test_outdoor_temperature_missing_attribute_is_logged(bt, caplog):
    """An outdoor read that hits a missing attribute yields None and a trace."""
    bt.outdoor_sensor_entity_id = "sensor.outdoor"
    bt.flow_sensor_entity_id = None
    bt.hass = None
    with caplog.at_level(logging.DEBUG, logger=_CLIMATE_LOGGER):
        assert BetterThermostat._get_outdoor_temperature(bt) is None
    assert "outdoor temperature could not be read" in caplog.text
    assert "sensor.outdoor" in caplog.text


def test_outdoor_temperature_other_failure_propagates(bt):
    """A failure that is not a missing attribute reaches the caller."""
    bt.outdoor_sensor_entity_id = "sensor.outdoor"
    bt.flow_sensor_entity_id = None
    bt.hass = MagicMock()
    bt.hass.states.get.side_effect = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        BetterThermostat._get_outdoor_temperature(bt)
