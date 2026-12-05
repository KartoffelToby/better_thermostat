"""Tests for config_flow._normalize_user_submission.

Focus on the optional entity selectors, which must be removable: when the
user clears an optional entity in the options flow, the HA frontend omits
the key from the submitted ``user_input``. The normalized result must then
drop the previously stored value instead of silently keeping it.
"""

from homeassistant.const import CONF_NAME, UnitOfTemperature

from custom_components.better_thermostat.config_flow import (
    _build_user_fields,
    _normalize_user_submission,
)
from custom_components.better_thermostat.utils.const import (
    CONF_COOLER,
    CONF_DOOR_OFF_DELAY,
    CONF_DOOR_OFF_DELAY_AFTER,
    CONF_DOOR_SENSORS,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
)


def _base_with_cooler():
    return {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_COOLER: "climate.ac",
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
    }


def test_cooler_removed_when_key_absent_from_input():
    """Clearing the cooler omits the key; the stored value must be dropped."""
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
    }

    normalized = _normalize_user_submission(
        user_input,
        mode="update",
        base=_base_with_cooler(),
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert normalized[CONF_COOLER] is None


def test_cooler_removed_when_input_empty():
    """An explicit empty/None cooler value also clears the stored value."""
    for empty in ("", None):
        user_input = {
            CONF_NAME: "Living Room",
            CONF_THERMOSTAT: ["climate.trv"],
            CONF_COOLER: empty,
            CONF_TEMPERATURE_SENSOR: "sensor.temp",
        }

        normalized = _normalize_user_submission(
            user_input,
            mode="update",
            base=_base_with_cooler(),
            system_unit=UnitOfTemperature.CELSIUS,
        )

        assert normalized[CONF_COOLER] is None


def test_cooler_retained_when_present_in_input():
    """A submitted cooler entity is kept."""
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_COOLER: "climate.ac",
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
    }

    normalized = _normalize_user_submission(
        user_input,
        mode="update",
        base={CONF_COOLER: "climate.old_ac"},
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert normalized[CONF_COOLER] == "climate.ac"


def test_cooler_updated_to_different_entity():
    """A changed cooler entity replaces the stored one."""
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_COOLER: "climate.new_ac",
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
    }

    normalized = _normalize_user_submission(
        user_input,
        mode="update",
        base=_base_with_cooler(),
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert normalized[CONF_COOLER] == "climate.new_ac"


def test_door_sensor_removed_when_key_absent_from_input():
    """Clearing the door sensor omits the key; the stored value must be dropped."""
    base = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
        CONF_DOOR_SENSORS: "binary_sensor.door",
    }
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
    }
    normalized = _normalize_user_submission(
        user_input, mode="update", base=base, system_unit=UnitOfTemperature.CELSIUS
    )
    assert normalized[CONF_DOOR_SENSORS] is None


def test_door_timeouts_normalized_from_duration_dicts():
    """Door delays submitted as duration dicts are stored as seconds."""
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
        CONF_DOOR_OFF_DELAY: {"hours": 0, "minutes": 5, "seconds": 0},
        CONF_DOOR_OFF_DELAY_AFTER: {"hours": 0, "minutes": 0, "seconds": 30},
    }
    normalized = _normalize_user_submission(
        user_input, mode="create", system_unit=UnitOfTemperature.CELSIUS
    )
    assert normalized[CONF_DOOR_OFF_DELAY] == 300
    assert normalized[CONF_DOOR_OFF_DELAY_AFTER] == 30


def test_door_timeouts_default_to_zero_on_create():
    """Omitted door delays default to no delay for new entries."""
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
    }
    normalized = _normalize_user_submission(
        user_input, mode="create", system_unit=UnitOfTemperature.CELSIUS
    )
    assert normalized[CONF_DOOR_OFF_DELAY] == 0
    assert normalized[CONF_DOOR_OFF_DELAY_AFTER] == 0


def test_heaters_are_preserved_when_the_form_is_redisplayed():
    """A form rebuilt after a validation error keeps the thermostats picked.

    A stored entry holds a bundle per thermostat, but a redisplayed form is
    built from what the user submitted: plain entity ids. Reading only bundles
    empties the selector, and the user loses the selection along with the
    error message they were supposed to correct.
    """
    fields = _build_user_fields(
        mode="create",
        current={CONF_THERMOSTAT: ["climate.trv", "climate.trv_2"]},
        system_unit=UnitOfTemperature.CELSIUS,
    )

    heater_marker = next(marker for marker in fields if marker == CONF_THERMOSTAT)

    assert heater_marker.description is not None
    assert heater_marker.description["suggested_value"] == [
        "climate.trv",
        "climate.trv_2",
    ]


def test_open_temperatures_are_independent_and_clearable():
    """Window and door temperatures are set separately; clearing one drops it."""
    base = _base_with_cooler() | {
        "window_open_temperature": 12.0,
        "door_open_temperature": 15.0,
    }
    user_input = {
        CONF_NAME: "Living Room",
        CONF_THERMOSTAT: ["climate.trv"],
        CONF_TEMPERATURE_SENSOR: "sensor.temp",
        "window_open_temperature": 10,
    }

    normalized = _normalize_user_submission(
        user_input, mode="update", base=base, system_unit=UnitOfTemperature.CELSIUS
    )

    assert normalized["window_open_temperature"] == 10.0
    assert normalized["door_open_temperature"] is None


def test_a_non_finite_open_temperature_counts_as_none():
    """A submitted nan or inf must not be stored as a hold temperature."""
    for value in ("nan", "inf", float("nan")):
        normalized = _normalize_user_submission(
            {
                CONF_NAME: "Living Room",
                CONF_THERMOSTAT: ["climate.trv"],
                CONF_TEMPERATURE_SENSOR: "sensor.temp",
                "window_open_temperature": value,
            },
            mode="update",
            base=_base_with_cooler(),
            system_unit=UnitOfTemperature.CELSIUS,
        )
        assert normalized["window_open_temperature"] is None


def _open_temperature_marker(user_input):
    fields = _build_user_fields(
        mode="update",
        current={CONF_THERMOSTAT: ["climate.trv"], "door_open_temperature": 15.0},
        user_input=user_input,
        system_unit=UnitOfTemperature.CELSIUS,
    )
    return next(marker for marker in fields if marker == "door_open_temperature")


def test_a_cleared_open_temperature_stays_empty_when_the_form_is_redisplayed():
    """The stored value is suggested on first open, not after a cleared submit."""
    first_open = _open_temperature_marker({})
    redisplay = _open_temperature_marker({CONF_NAME: "Living Room"})

    assert (first_open.description or {})["suggested_value"] == 15.0
    assert not (redisplay.description or {})
