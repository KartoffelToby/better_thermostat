"""The better_thermostat component."""

from __future__ import annotations

from asyncio import Lock, gather
import copy
from dataclasses import dataclass, field
import logging
import re
from typing import TYPE_CHECKING, Final, Literal

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    Platform,
    UnitOfTemperature,
    __version__ as running_home_assistant_version,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er, issue_registry as ir, service
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.typing import ConfigType, VolDictType, VolSchemaType
from homeassistant.util.unit_conversion import TemperatureConverter
import probatio as vol

from .tracked_entities import TrackedEntities
from .utils.const import (
    BETTERTHERMOSTAT_RESET_PID_SCHEMA,
    CONF_AIRING_TEMPERATURE_DROP,
    CONF_BOOST_DURATION_MINUTES,
    CONF_CALIBRATION_MODE,
    CONF_NO_OFF_SYSTEM_MODE,
    CONF_OFF_TEMPERATURE,
    CONF_OUTDOOR_SENSOR,
    CONF_PERSONS,
    CONF_SLEEP_VALVE_TOLERANCE,
    CONF_THERMOSTAT,
    CONF_TOLERANCE,
    CONF_WEATHER,
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
    DOMAIN,
    GENERIC_MODEL,
    MIN_HOME_ASSISTANT_VERSION,
    NORMALIZED_ID_NAMES,
    SERVICE_RESET_HEATING_POWER,
    SERVICE_RESET_PID_LEARNINGS,
    SERVICE_RESET_SLEEP_LEARNINGS,
    SERVICE_RUN_VALVE_MAINTENANCE,
    CalibrationMode,
)
from .utils.entry_schema import BtSettings, InvalidSettingsError, parse_settings
from .utils.helpers import (
    entry_issue_id,
    entry_name,
    entry_settings,
    get_device_model,
    setting_str,
    stored_trv_configs,
)
from .utils.renamed_entities import (
    apply_recorded_moves,
    forget_entry,
    has_recorded_moves,
    move_trv_unique_ids,
    record_thermostat_move,
    settings_with_entity_renamed,
    stored_state_lock,
)
from .utils.stored_values import stored_float

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from .climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SWITCH,
]
CONFIG_SCHEMA = vol.Schema({DOMAIN: vol.Schema({})}, extra=vol.ALLOW_EXTRA)

RELOAD_LOCKS = f"{DOMAIN}_reload_locks"

# The settings a running thermostat takes without a reload.
type LiveSetting = Literal[
    "off_temperature",
    "tolerance",
    "airing_temperature_drop",
    "boost_duration_minutes",
    "sleep_valve_tolerance",
]
LIVE_SETTINGS: Final[frozenset[LiveSetting]] = frozenset(
    {
        CONF_OFF_TEMPERATURE,
        CONF_TOLERANCE,
        CONF_AIRING_TEMPERATURE_DROP,
        CONF_BOOST_DURATION_MINUTES,
        CONF_SLEEP_VALVE_TOLERANCE,
    }
)


@dataclass
class BetterThermostatData:
    """What a loaded entry holds at runtime.

    The climate entity is set by the climate platform; the platforms set up
    after it find it here. ``settings`` holds the entry's settings as setup
    parsed them; it is ``None`` only for a container built without them.
    ``tracked_entities`` records the entities the sensor, number and switch
    platforms created, for removing the ones the configuration dropped.
    """

    climate: BetterThermostat | None = None
    settings: BtSettings | None = None
    tracked_entities: TrackedEntities = field(default_factory=TrackedEntities)


type BetterThermostatConfigEntry = ConfigEntry[BetterThermostatData]


# Service name to the climate entity method it runs, with the schema of the
# fields it takes.
_ENTITY_SERVICES: tuple[tuple[str, str, VolDictType | VolSchemaType], ...] = (
    (SERVICE_RESET_HEATING_POWER, "reset_heating_power", {}),
    (SERVICE_RUN_VALVE_MAINTENANCE, "run_valve_maintenance_service", {}),
    (
        SERVICE_RESET_PID_LEARNINGS,
        "reset_pid_learnings_service",
        BETTERTHERMOSTAT_RESET_PID_SCHEMA,
    ),
    (SERVICE_RESET_SLEEP_LEARNINGS, "reset_sleep_learnings_service", {}),
)


UNSUPPORTED_HOME_ASSISTANT_ISSUE: Final = "unsupported_home_assistant"


def _release(version: str) -> tuple[int, ...]:
    """Return year, month and patch of a Home Assistant version.

    A beta or a development build of a release counts as that release, so
    ``2026.11.0b0`` meets a floor of ``2026.11.0``.
    """
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def _runs_on_a_supported_home_assistant(hass: HomeAssistant) -> bool:
    """Return whether Home Assistant is at least the release the code needs.

    ``hacs.json`` keeps HACS from offering the integration to an older core,
    but Home Assistant itself does not check it. On an older core the
    climate platform fails while the switches and numbers still load, so the
    thermostats disappear without a word. Below the floor nothing is set up,
    and a repair issue names the release to update to.
    """
    if _release(running_home_assistant_version) >= _release(MIN_HOME_ASSISTANT_VERSION):
        return True
    _LOGGER.error(
        "better_thermostat: requires Home Assistant %s or newer, this is %s; "
        "update Home Assistant",
        MIN_HOME_ASSISTANT_VERSION,
        running_home_assistant_version,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        UNSUPPORTED_HOME_ASSISTANT_ISSUE,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="unsupported_home_assistant",
        learn_more_url="https://better-thermostat.org/setup/getting-started",
        translation_placeholders={
            "required": MIN_HOME_ASSISTANT_VERSION,
            "running": running_home_assistant_version,
        },
    )
    return False


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up this integration using YAML and register its services.

    The services are registered here rather than with each entry, so they
    exist, and validate, while no thermostat is set up. On a Home Assistant
    older than the integration needs, nothing is set up.
    """
    if not _runs_on_a_supported_home_assistant(hass):
        return False
    for name, method, schema in _ENTITY_SERVICES:
        service.async_register_platform_entity_service(
            hass, DOMAIN, name, entity_domain=CLIMATE_DOMAIN, func=method, schema=schema
        )
    _follow_entity_renames(hass)
    return True


SHARED_TRV_ISSUE_PREFIX = "shared_trv_"


def trv_entity_ids(entry: BetterThermostatConfigEntry) -> list[str]:
    """Return the entity ids of the thermostats ``entry`` controls.

    Every entry is read this way, loaded or not, so the settings are read
    without parsing them: a bare entity id counts as one thermostat, and a
    value or element without a non-empty entity id counts as none.
    """
    settings = entry_settings(entry)
    heaters = settings.get(CONF_THERMOSTAT)
    if isinstance(heaters, str):
        return [heaters]
    return [
        trv_entity_id
        for trv in stored_trv_configs(settings)
        if (trv_entity_id := setting_str(trv, "trv"))
    ]


def other_entries_controlling(
    hass: HomeAssistant, trv_entity_id: str, entry_id: str | None
) -> list[BetterThermostatConfigEntry]:
    """Return every entry other than ``entry_id`` that controls ``trv_entity_id``."""
    return [
        other
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry_id and trv_entity_id in trv_entity_ids(other)
    ]


def _raise_shared_trv_issue(
    hass: HomeAssistant, trv_entity_id: str, names: list[str]
) -> None:
    """Create or update the repair issue naming the entries sharing a thermostat."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{SHARED_TRV_ISSUE_PREFIX}{trv_entity_id}",
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="shared_trv",
        learn_more_url="https://better-thermostat.org/faq/shared-trv",
        translation_placeholders={"trv": trv_entity_id, "entries": ", ".join(names)},
    )


def _sync_shared_trv_issues(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> None:
    """Name every thermostat that more than one entry controls, and only those.

    A thermostat belongs to one entry. Entries that already share one keep
    running, so setup warns once for each thermostat this entry shares and
    keeps one repair issue per shared thermostat. An issue whose overlap is
    gone, because an entry dropped the thermostat, is deleted here as well.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry : BetterThermostatConfigEntry
        The config entry being set up.
    """
    for trv_entity_id in trv_entity_ids(entry):
        others = other_entries_controlling(hass, trv_entity_id, entry.entry_id)
        if others:
            _LOGGER.warning(
                "better_thermostat %s: the thermostat %s is also controlled by %s; "
                "a thermostat should belong to one Better Thermostat only",
                entry_name(entry),
                trv_entity_id,
                ", ".join(entry_name(other) for other in others),
            )

    owners: dict[str, list[str]] = {}
    for any_entry in hass.config_entries.async_entries(DOMAIN):
        for trv_entity_id in trv_entity_ids(any_entry):
            owners.setdefault(trv_entity_id, []).append(entry_name(any_entry))
    shared = {
        trv_entity_id: names
        for trv_entity_id, names in owners.items()
        if len(names) > 1
    }
    # The refresh deletes the issues of this kind that are not raised again.
    with ir.async_refresh_issues(
        hass, DOMAIN, issue_id_pattern=SHARED_TRV_ISSUE_PREFIX
    ):
        for trv_entity_id, names in shared.items():
            _raise_shared_trv_issue(hass, trv_entity_id, names)


def _warn_about_an_off_temperature_below_freezing(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> None:
    """Warn when a Fahrenheit entry stores an outdoor threshold below 0 °C.

    The threshold is stored in the system unit. A number meant as Celsius,
    such as 20, reads as 20 °F (-6.7 °C) on a Fahrenheit system and stops the
    heating whenever it is warmer than that outside. The stored value stays
    as it is; the warning names it so the user can change it.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry : BetterThermostatConfigEntry
        The config entry being set up.
    """
    if hass.config.units.temperature_unit != UnitOfTemperature.FAHRENHEIT:
        return
    settings = entry_settings(entry)
    if not (settings.get(CONF_OUTDOOR_SENSOR) or settings.get(CONF_WEATHER)):
        return
    try:
        stored = stored_float(settings[CONF_OFF_TEMPERATURE])
    except KeyError, TypeError, ValueError:
        return
    celsius = TemperatureConverter.convert(
        stored, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
    )
    if celsius < 0.0:
        _LOGGER.warning(
            "better_thermostat %s: the outdoor threshold off_temperature is "
            "%s °F (%.1f °C), so heating stops whenever it is warmer than that "
            "outside; change it in the thermostat's settings if it was meant "
            "in °C",
            entry_name(entry),
            settings[CONF_OFF_TEMPERATURE],
            celsius,
        )


def _keep_settings_in_options(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> None:
    """Move settings found in the entry's data into its options.

    The migration to minor version 2 moves them once. 1.9.3 loads an entry of
    that version too and, when its settings are saved there, writes them to
    the data and empties the options without changing the version, so the
    move is repeated whenever the data holds anything.
    """
    if entry.data:
        hass.config_entries.async_update_entry(
            entry, data={}, options=entry_settings(entry)
        )


def _delete_leftover_night_setback_issue(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the ``night_setback_detected`` issue an earlier version raised.

    Home Assistant keeps an issue in its registry across restarts, an
    ignored one included, and nothing raises or withdraws this one any more.
    """
    ir.async_delete_issue(
        hass, DOMAIN, entry_issue_id(entry_id, "night_setback_detected")
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> bool:
    """Set up entry.

    Raises
    ------
    ConfigEntryError
        When the stored settings do not have the shape the integration reads.
        The entry stays as stored, and the options flow, which reads the
        stored settings, still opens for it.
    """
    _keep_settings_in_options(hass, entry)
    _delete_leftover_night_setback_issue(hass, entry.entry_id)
    try:
        settings = parse_settings(entry_settings(entry))
    except InvalidSettingsError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_settings",
            translation_placeholders={"reason": str(err)},
        ) from err
    _warn_about_an_off_temperature_below_freezing(hass, entry)
    _sync_shared_trv_issues(hass, entry)
    entry.runtime_data = BetterThermostatData(settings=settings)
    try:
        # Setup climate platform first to ensure entity is available for other platforms
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.CLIMATE])
        # Setup other platforms that depend on climate entity
        await hass.config_entries.async_forward_entry_setups(
            entry,
            [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SWITCH],
        )
    except Exception:
        _LOGGER.exception(
            "better_thermostat: error loading platforms for entry %s", entry.entry_id
        )
        await _unload_forwarded_platforms(hass, entry)
        return False
    entry.async_on_unload(entry.add_update_listener(config_entry_update_listener))
    return True


async def _unload_forwarded_platforms(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> None:
    """Unload the platforms a failed setup had already set the entry up on.

    Home Assistant does not unload an entry whose setup failed. A climate
    platform set up before a later platform failed would keep its entity
    running and writing to the TRVs, and every retry of the setup would fail
    on the platform it finds already set up.
    """
    forwarded = [
        platform.domain
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.config_entry is not None
        and platform.config_entry.entry_id == entry.entry_id
    ]
    if forwarded:
        await hass.config_entries.async_unload_platforms(entry, forwarded)


def _reload_lock(hass: HomeAssistant, entry: BetterThermostatConfigEntry) -> Lock:
    """Return the lock one entry serializes its own reloads on.

    The lock lives on the Home Assistant instance and is keyed by entry, so
    two thermostats reload independently and a lock never outlives the
    instance it was created for. It has to survive the reload it guards,
    which is why it does not live in the entry's runtime data, which Home
    Assistant drops on unload.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry : BetterThermostatConfigEntry
        The config entry about to reload.

    Returns
    -------
    Lock
        The lock for this entry, created on first use.
    """
    return hass.data.setdefault(RELOAD_LOCKS, {}).setdefault(entry.entry_id, Lock())


def _without_live_settings(settings: BtSettings) -> dict[str, object]:
    """Return ``settings`` without the ones a running thermostat takes live."""
    return {key: value for key, value in settings.items() if key not in LIVE_SETTINGS}


def _apply_live_settings(entry: BetterThermostatConfigEntry) -> bool:
    """Hand a change of the live settings alone to the running thermostat.

    The entry's stored settings are the one source of the live settings.
    When they differ from the settings the thermostat was set up with in
    nothing but those, the thermostat takes them as they are and keeps
    running.

    Parameters
    ----------
    entry : BetterThermostatConfigEntry
        The config entry whose settings were written.

    Returns
    -------
    bool
        Whether the running thermostat took the settings; ``False`` means
        the entry has to be reloaded for them to apply.
    """
    if entry.state is not ConfigEntryState.LOADED:
        return False
    climate = _climate_of(entry)
    running = entry.runtime_data.settings
    if climate is None or running is None:
        return False
    try:
        settings = parse_settings(entry_settings(entry))
    except InvalidSettingsError:
        return False
    if _without_live_settings(settings) != _without_live_settings(running):
        return False
    entry.runtime_data.settings = settings
    climate.apply_live_settings(settings)
    return True


def store_live_setting(
    hass: HomeAssistant,
    entry: BetterThermostatConfigEntry,
    key: LiveSetting,
    value: float,
) -> None:
    """Write one live setting to ``entry`` and apply it to the thermostat.

    The value is stored in the entry's options, where the options flow reads
    and writes it, in the system unit. The running thermostat takes it at
    once, so the update listener that follows finds nothing left to apply
    and does not reload the entry.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry : BetterThermostatConfigEntry
        The loaded config entry of the thermostat.
    key : LiveSetting
        The setting to write.
    value : float
        The new value, in the system unit.
    """
    options = {**entry_settings(entry), key: value}
    hass.config_entries.async_update_entry(entry, data={}, options=options)
    _apply_live_settings(entry)


async def config_entry_update_listener(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> None:
    """Apply written settings: live where they allow it, otherwise by a reload."""
    async with _reload_lock(hass, entry):
        if _apply_live_settings(entry):
            return
        await hass.config_entries.async_reload(entry.entry_id)


@callback
def _follow_entity_renames(hass: HomeAssistant) -> None:
    """Carry every entry over to an entity that is given a new entity id.

    The listener lives as long as the integration, not as long as an entry,
    so an entry that is not loaded when its entity is renamed follows the
    rename too. Every entry is rewritten before any stored state is moved,
    so a second rename always reads settings the first one has rewritten.
    """

    async def _follow(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        data = event.data
        if data["action"] != "update" or "old_entity_id" not in data:
            return
        stored_moves = [
            stored_move
            for entry in hass.config_entries.async_entries(DOMAIN)
            if (
                stored_move := _follow_entity_rename(
                    hass, entry, data["old_entity_id"], data["entity_id"]
                )
            )
            is not None
        ]
        await gather(*stored_moves)

    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _follow)


def _climate_of(entry: BetterThermostatConfigEntry) -> BetterThermostat | None:
    """Return ``entry``'s thermostat entity, also while it is being removed."""
    runtime_data = getattr(entry, "runtime_data", None)
    return None if runtime_data is None else runtime_data.climate


async def _move_stored_state(
    hass: HomeAssistant,
    entry: BetterThermostatConfigEntry,
    climate: BetterThermostat | None,
) -> None:
    """Apply the moves recorded for ``entry`` to its stored state.

    A removed thermostat's final save is waited for first, so it cannot
    write the old keys over the moved ones. A thermostat set up meanwhile
    loads under the same lock and applies the recorded moves itself; then
    nothing is left to do here.
    """
    # Runtime import, for the reason async_remove_entry gives.
    from .utils.state_manager import StateManager  # noqa: PLC0415

    if climate is not None:
        await climate.wait_for_final_save()
    async with stored_state_lock(hass, entry.entry_id):
        if not has_recorded_moves(hass, entry.entry_id):
            return
        state_mgr = StateManager(hass, entry.entry_id)
        await state_mgr.load()
        apply_recorded_moves(hass, entry.entry_id, state_mgr)
        await state_mgr.save_if_dirty()
        state_mgr.close()


def _names_a_person(entry: BetterThermostatConfigEntry, entity_id: str) -> bool:
    """Return whether ``entity_id`` is one of the persons of the room.

    Their names are private and appear in no log line above debug.
    """
    persons = entry_settings(entry).get(CONF_PERSONS)
    return isinstance(persons, list) and entity_id in persons


def _follow_entity_rename(
    hass: HomeAssistant,
    entry: BetterThermostatConfigEntry,
    old_entity_id: str,
    new_entity_id: str,
) -> Coroutine[None, None, None] | None:
    """Rewrite ``entry`` to name ``new_entity_id`` wherever it named the old id.

    A renamed thermostat keeps its advanced options, its own entities with
    their values and history, and what was learned for it. A running
    thermostat holds that state in memory and saves it when it is unloaded,
    so the state moves there, before the rewritten settings are saved and
    reload the entry under the new id. Otherwise the move is recorded, and
    the returned coroutine applies it to the stored state unless a
    thermostat being set up loads the state and applies it first. Nothing
    here yields to the event loop, so renames that follow each other
    quickly are applied in order.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry : BetterThermostatConfigEntry
        A Better Thermostat config entry, which may or may not name the entity.
    old_entity_id : str
        The entity id the entity had.
    new_entity_id : str
        The entity id the entity has now.

    Returns
    -------
    Coroutine[None, None, None] | None
        The move of the stored state, for the caller to await, or ``None``
        when nothing is stored for the entity or the running thermostat
        holds it.
    """
    renamed = settings_with_entity_renamed(
        entry_settings(entry), old_entity_id, new_entity_id
    )
    if renamed is None:
        return None
    trvs = trv_entity_ids(entry)
    is_trv = old_entity_id in trvs
    climate = _climate_of(entry)
    state_mgr = None if climate is None else climate.state_in_memory
    if is_trv:
        move_trv_unique_ids(
            er.async_get(hass), entry.entry_id, trvs, old_entity_id, new_entity_id
        )
        if climate is not None and state_mgr is not None:
            state_mgr.move_thermostat(old_entity_id, new_entity_id)
            climate.write_logs.move(old_entity_id, new_entity_id)
        else:
            record_thermostat_move(hass, entry.entry_id, old_entity_id, new_entity_id)
    _LOGGER.log(
        logging.DEBUG if _names_a_person(entry, old_entity_id) else logging.INFO,
        "better_thermostat %s: %s is now %s; the settings follow the new entity id",
        entry_name(entry),
        old_entity_id,
        new_entity_id,
    )
    hass.config_entries.async_update_entry(entry, data={}, options=renamed)
    if is_trv and state_mgr is None:
        return _move_stored_state(hass, entry, climate)
    return None


def _delete_entry_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Delete every repair issue of one entry, whether linked to it or not.

    The issue registry is stored across restarts, and an issue stored by
    Better Thermostat 2.0 carries no link. Home Assistant deletes only linked
    issues with their entry, so all are found by the entry id their own id
    starts with, see ``entry_issue_id``.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry_id : str
        The config entry whose issues are deleted.
    """
    # Nothing is raised during the refresh, so finishing it deletes the whole set.
    ir.async_refresh_issues(
        hass, DOMAIN, issue_id_pattern=f"{re.escape(entry_id)}_"
    ).async_finish()


async def async_unload_entry(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> bool:
    """Unload a config entry and delete the repair issues it raised.

    A reload after an options change unloads the entry too. An issue whose
    entity was taken out of the entry goes with the unload, and one that
    still applies is raised again by the reloaded thermostat.
    """
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        _delete_entry_issues(hass, entry.entry_id)
    return unloaded


async def async_remove_entry(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry
) -> None:
    """Clean up everything this Better Thermostat instance left behind.

    The repair issues of the entry go with it, also when the entry is
    removed without having been loaded. A shared thermostat's issue belongs
    to several entries, so it is linked to none and updated here. The unified
    state store is a per-entry file that would otherwise be orphaned. The
    reload lock and the recorded entity-id names outlive the entry's unload
    by design, so removal is where they are dropped.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry : BetterThermostatConfigEntry
        The config entry being removed.
    """
    # Runtime import: config_flow and the three device-automation modules
    # execute this package for DOMAIN alone, on installs that may have no
    # entry set up. A module-level import would put the state store, and
    # the control kernel, calibration models and numpy behind it, on those
    # paths.
    from .utils.state_manager import StateManager  # noqa: PLC0415
    from .utils.write_log import RoomWriteLogs  # noqa: PLC0415

    hass.data.get(RELOAD_LOCKS, {}).pop(entry.entry_id, None)
    hass.data.get(NORMALIZED_ID_NAMES, {}).pop(entry.entry_id, None)

    # A stored move under way finishes first, and none is left to write the
    # removed store back.
    async with stored_state_lock(hass, entry.entry_id):
        forget_entry(hass, entry.entry_id)
        try:
            await StateManager.async_remove_store(hass, entry.entry_id)
        except Exception:
            _LOGGER.exception(
                "better_thermostat: failed to remove state store for entry %s",
                entry.entry_id,
            )
        try:
            await RoomWriteLogs.async_remove_store(hass, entry.entry_id)
        except Exception:
            _LOGGER.exception(
                "better_thermostat: failed to remove write log for entry %s",
                entry.entry_id,
            )

    _delete_entry_issues(hass, entry.entry_id)

    for trv_entity_id in trv_entity_ids(entry):
        remaining = other_entries_controlling(hass, trv_entity_id, entry.entry_id)
        if len(remaining) > 1:
            _raise_shared_trv_issue(
                hass, trv_entity_id, [entry_name(other) for other in remaining]
            )
        else:
            ir.async_delete_issue(
                hass, DOMAIN, f"{SHARED_TRV_ISSUE_PREFIX}{trv_entity_id}"
            )


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: BetterThermostatConfigEntry
) -> bool:
    """Migrate old entry."""
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    if isinstance(config_entry.data.get(CONF_THERMOSTAT), str):
        _LOGGER.error(
            "better_thermostat %s: this entry was created before version "
            "1.0.0-Beta36 of the Better Thermostat integration; remove the BT "
            "devices (integration) and add it again.",
            config_entry.title,
        )
        return False

    new = copy.deepcopy(dict(config_entry.data))
    version = config_entry.version

    # Each step lifts the entry by one version, so an old entry passes every
    # step written after the one it was stored at.
    if version <= 1:
        for trv in new[CONF_THERMOSTAT]:
            trv["advanced"].update({CalibrationMode.AGGRESSIVE_CALIBRATION: False})

    if version <= 2:
        new[CONF_WINDOW_OFF_DELAY] = 0

    if version <= 3:
        for trv in new[CONF_THERMOSTAT]:
            if (
                CalibrationMode.AGGRESSIVE_CALIBRATION in trv["advanced"]
                and trv["advanced"][CalibrationMode.AGGRESSIVE_CALIBRATION]
            ):
                trv["advanced"].update(
                    {CONF_CALIBRATION_MODE: CalibrationMode.AGGRESSIVE_CALIBRATION}
                )
            else:
                trv["advanced"].update(
                    {CONF_CALIBRATION_MODE: CalibrationMode.MPC_CALIBRATION}
                )

    if version <= 4:
        for trv in new[CONF_THERMOSTAT]:
            trv["advanced"].update({CONF_NO_OFF_SYSTEM_MODE: False})

    if version <= 5:
        new[CONF_WINDOW_OFF_DELAY_AFTER] = new[CONF_WINDOW_OFF_DELAY]

    if config_entry.version < 18:
        # Make sure all TRVs fetch the get_device_model method to update their model info, which is used for device-specific quirks again.
        migration_context = type(
            "MigrationContext", (), {"hass": hass, "device_name": config_entry.title}
        )()
        heaters = new.get(CONF_THERMOSTAT, [])
        for trv in heaters:
            entity_id = trv.get("trv")
            if entity_id:
                detected_model = await get_device_model(migration_context, entity_id)
                # The lookup answers GENERIC_MODEL for a device the registry
                # cannot identify, and a migration runs once, so that answer
                # must not replace a model the entry already carries. An entry
                # without one takes it: the quirks loader drives a generic
                # model with the same default module as a missing one.
                if (
                    isinstance(detected_model, str)
                    and detected_model
                    and detected_model != GENERIC_MODEL
                ) or not trv.get("model"):
                    trv["model"] = detected_model
                _LOGGER.debug(
                    "Migration to version 1.8: TRV %s carries model %s",
                    entity_id,
                    trv["model"],
                )
        new[CONF_THERMOSTAT] = heaters

        _LOGGER.debug(
            "Migration to version 1.8: Updated TRV model information for all TRVs in config entry %s",
            config_entry.entry_id,
        )
        # update the new config entry with the updated TRV model information

    # Minor version 2 keeps the settings in the options and the data empty.
    hass.config_entries.async_update_entry(
        config_entry,
        data={},
        options={**new, **config_entry.options},
        version=18,
        minor_version=2,
    )

    _LOGGER.info("Migration to version %s successful", config_entry.version)

    return True
