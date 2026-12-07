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

from .utils.const import DOMAIN, EVENT_TARGET_CHANGED

_ENTITY_KEY = f"component.{DOMAIN}.entity.sensor"

# The phrase when only the cooling target moved; any other change names
# the heating target. Home Assistant translates entity states without
# placeholders, so the values follow the phrase in a form every language
# reads the same way.
_HEATING_MESSAGE = "changed the target temperature"
_COOLING_MESSAGE = "changed the cooling target"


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
    cause = str(data.get("cause"))
    actor = str(data.get("actor"))
    before = _temperature(data.get(f"{channel}_target_before"), unit)
    after = _temperature(data.get(f"{channel}_target_after"), unit)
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
