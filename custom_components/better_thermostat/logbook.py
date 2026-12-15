"""Describe Better Thermostat's events in the logbook."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from homeassistant.components.logbook.const import (
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.translation import async_get_cached_translations

from .utils.const import DOMAIN, EVENT_MODE_CHANGED, EVENT_TARGET_CHANGED

_ENTITY_KEY = f"component.{DOMAIN}.entity.sensor"
# Home Assistant's own names for the HVAC modes and presets of a climate.
_CLIMATE_KEY = "component.climate.entity_component._"

# The phrase when only the cooling target moved; any other change names
# the heating target. Home Assistant translates entity states without
# placeholders, so the values follow the phrase in a form every language
# reads the same way.
_HEATING_MESSAGE = "changed the target temperature"
_COOLING_MESSAGE = "changed the cooling target"
# The phrase when the HVAC mode moved; one where only the preset moved
# names the preset.
_MODE_MESSAGE = "switched the mode"
_PRESET_MESSAGE = "changed the preset"


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, str]]], None],
) -> None:
    """Describe the events Better Thermostat fires."""

    @callback
    def describe_target_change(event: Event) -> dict[str, str]:
        """Name the thermostat and say what moved its target, and why."""
        data = event.data
        entity_id = str(data.get("entity_id") or "")
        state = hass.states.get(entity_id)
        name = state.name if state is not None else entity_id
        translations = async_get_cached_translations(
            hass, hass.config.language, "entity", DOMAIN
        )
        return {
            LOGBOOK_ENTRY_NAME: name,
            LOGBOOK_ENTRY_MESSAGE: target_change_message(
                data,
                translations,
                str(data.get("temperature_unit") or hass.config.units.temperature_unit),
            ),
            LOGBOOK_ENTRY_ENTITY_ID: entity_id,
        }

    async_describe_event(DOMAIN, EVENT_TARGET_CHANGED, describe_target_change)

    @callback
    def describe_mode_change(event: Event) -> dict[str, str]:
        """Name the thermostat and say what switched its mode or preset."""
        data = event.data
        entity_id = str(data.get("entity_id") or "")
        state = hass.states.get(entity_id)
        translations = {
            **async_get_cached_translations(
                hass, hass.config.language, "entity_component", "climate"
            ),
            **async_get_cached_translations(
                hass, hass.config.language, "entity", DOMAIN
            ),
        }
        return {
            LOGBOOK_ENTRY_NAME: state.name if state is not None else entity_id,
            LOGBOOK_ENTRY_MESSAGE: mode_change_message(data, translations),
            LOGBOOK_ENTRY_ENTITY_ID: entity_id,
        }

    async_describe_event(DOMAIN, EVENT_MODE_CHANGED, describe_mode_change)


def target_change_message(
    data: Mapping[str, object], translations: Mapping[str, str], unit: str
) -> str:
    """Return the logbook sentence for one target change.

    Parameters
    ----------
    data : Mapping[str, object]
        The data of the event.
    translations : Mapping[str, str]
        The integration's entity translations in the user's language, as
        Home Assistant caches them; a missing one falls back to English.
    unit : str
        The temperature unit the targets in the event are in: the one the
        event names, else the system unit.

    Returns
    -------
    str
        The sentence that follows the thermostat's name.
    """
    heat_moved = data.get("heat_target_before") != data.get("heat_target_after")
    channel = "heat" if heat_moved or data.get("cool_target_after") is None else "cool"
    key, fallback = (
        ("target_changed", _HEATING_MESSAGE)
        if channel == "heat"
        else ("cooling_target_changed", _COOLING_MESSAGE)
    )
    phrase = translations.get(f"{_ENTITY_KEY}.logbook.state.{key}", fallback)
    return _sentence(
        phrase,
        _temperature(data.get(f"{channel}_target_before"), unit),
        _temperature(data.get(f"{channel}_target_after"), unit),
        data,
        translations,
    )


def mode_change_message(
    data: Mapping[str, object], translations: Mapping[str, str]
) -> str:
    """Return the logbook sentence for one change of the mode or the preset.

    Parameters
    ----------
    data : Mapping[str, object]
        The data of the event.
    translations : Mapping[str, str]
        The integration's entity translations and Home Assistant's climate
        translations in the user's language, as Home Assistant caches them;
        a missing one falls back to English, a missing mode or preset name
        to its raw value.

    Returns
    -------
    str
        The sentence that follows the thermostat's name.
    """
    mode_moved = data.get("hvac_mode_before") != data.get("hvac_mode_after")
    setting, key, fallback = (
        ("hvac_mode", "mode_changed", _MODE_MESSAGE)
        if mode_moved
        else ("preset", "preset_changed", _PRESET_MESSAGE)
    )
    phrase = translations.get(f"{_ENTITY_KEY}.logbook.state.{key}", fallback)
    value_key = (
        f"{_CLIMATE_KEY}.state"
        if setting == "hvac_mode"
        else f"{_CLIMATE_KEY}.state_attributes.preset_mode.state"
    )

    def shown(value: object) -> str:
        if not value:
            return "-"
        return translations.get(f"{value_key}.{value}", str(value))

    return _sentence(
        phrase,
        shown(data.get(f"{setting}_before")),
        shown(data.get(f"{setting}_after")),
        data,
        translations,
    )


def _sentence(
    phrase: str,
    before: str,
    after: str,
    data: Mapping[str, object],
    translations: Mapping[str, str],
) -> str:
    """Return the phrase, both values and the cause and actor of a change.

    The cause and the actor are named in the user's language.
    """
    cause = str(data.get("cause"))
    actor = str(data.get("actor"))
    cause_name = translations.get(f"{_ENTITY_KEY}.target_change.state.{cause}", cause)
    actor_name = translations.get(
        f"{_ENTITY_KEY}.target_change.state_attributes.actor.state.{actor}", actor
    )
    return f"{phrase}: {before} → {after} ({cause_name}, {actor_name})"


def _temperature(value: object, unit: str) -> str:
    """Return a target as the logbook shows it, with its unit."""
    if isinstance(value, int | float):
        return f"{value:g} {unit}"
    return "-"
