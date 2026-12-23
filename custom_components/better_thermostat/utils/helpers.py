"""Helper functions for the Better Thermostat component."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence, Set
import logging
import math
import re
from typing import (
    TYPE_CHECKING,
    Final,
    NamedTuple,
    Protocol,
    TypedDict,
    TypeGuard,
    overload,
)

from homeassistant.components.climate.const import (
    ATTR_TARGET_TEMP_STEP,
    DEFAULT_MAX_TEMP as CLIMATE_DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP as CLIMATE_DEFAULT_MIN_TEMP,
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_NAME,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    translation,
)
from homeassistant.helpers.entity_registry import async_entries_for_config_entry
from homeassistant.util import slugify
from homeassistant.util.unit_conversion import TemperatureConverter

from custom_components.better_thermostat.utils.advanced_flags import advanced_flag
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION,
    CONF_CALIBRATION_MODE,
    CONF_HEAT_AUTO_SWAPPED,
    CONF_KEEP_SENSOR_SELECTION,
    CONF_NO_OFF_SYSTEM_MODE,
    CONF_THERMOSTAT,
    DEFAULT_CALIBRATION_MODE,
    DOMAIN,
    GENERIC_MODEL,
    MAX_HEATING_POWER,
    MAX_REASONABLE_TEMPERATURE,
    MIN_HEATING_POWER,
    MIN_REASONABLE_TEMPERATURE,
    NORMALIZED_ID_NAMES,
    VALVE_MIN_BASE,
    VALVE_MIN_OPENING_LARGE_DIFF,
    VALVE_MIN_PROPORTIONAL_SLOPE,
    VALVE_MIN_SMALL_DIFF_THRESHOLD,
    VALVE_MIN_THRESHOLD_TEMP_DIFF,
    CalibrationMode,
    CalibrationOutput,
)

if TYPE_CHECKING:
    from homeassistant.core import Event, EventStateChangedData

    from custom_components.better_thermostat import BetterThermostatConfigEntry
    from custom_components.better_thermostat.adapters.types import (
        AdapterHost,
        AdapterProbeHost,
    )
    from custom_components.better_thermostat.climate import BetterThermostat
    from custom_components.better_thermostat.trv import Trv

_LOGGER = logging.getLogger(__name__)


class _RegulationTargetHost(Protocol):
    """The heating target read by regulation and device quirks."""

    @property
    def heat_target_temperature(self) -> float:
        """Return the unshifted heating target."""
        ...


def target_offset_of(host: object) -> float:
    """Return the host's target offset in kelvin, or 0 when it is not finite."""
    target_offset = getattr(host, "target_offset", 0.0)
    if not isinstance(target_offset, (int, float)) or not math.isfinite(target_offset):
        return 0.0
    return target_offset


def cooling_target_cap(host: object) -> float | None:
    """Return the highest regulation target one step below cooling, if a cooler sets one."""
    cool_target_temperature = getattr(host, "cool_target_temperature", None)
    if getattr(host, "cooler_entity_id", None) is None or not (
        isinstance(cool_target_temperature, (int, float))
        and math.isfinite(cool_target_temperature)
    ):
        return None
    step = normalize_step(getattr(host, "bt_target_temperature_step", None))
    return cool_target_temperature - step


def regulation_target(self: _RegulationTargetHost) -> float:
    """Return an offset heating target clamped to Better Thermostat's range.

    The shifted target stops one step below the cooling target, so the offset
    never has to move the cooling target to keep the two apart.
    """
    base_target = self.heat_target_temperature
    target_offset = target_offset_of(self)
    if target_offset == 0.0:
        return base_target
    target = base_target + target_offset
    if not math.isfinite(target):
        return target
    cap = cooling_target_cap(self)
    if cap is not None:
        target = min(target, max(base_target, cap))
    lower = getattr(self, "bt_min_temp", None)
    upper = getattr(self, "bt_max_temp", None)
    if not isinstance(lower, (int, float)) or not math.isfinite(lower):
        lower = CLIMATE_DEFAULT_MIN_TEMP
    if not isinstance(upper, (int, float)) or not math.isfinite(upper):
        upper = CLIMATE_DEFAULT_MAX_TEMP
    return min(max(target, lower), upper)


class _CalibrationConfiguredTrv(Protocol):
    """The per-TRV record a calibration-mode question reads."""

    @property
    def advanced(self) -> Mapping[str, object]:
        """Per-TRV advanced options, keyed by option name."""
        ...


class _CalibrationModeHost(Protocol):
    """The instance surface a calibration-mode question reads."""

    @property
    def real_trvs(self) -> Mapping[str, _CalibrationConfiguredTrv]:
        """The controlled TRVs, keyed by entity id."""
        ...


class _RegistryHost(Protocol):
    """The instance surface an entity-registry lookup reads."""

    @property
    def hass(self) -> HomeAssistant:
        """The Home Assistant core the lookup runs against."""
        ...


class _DeviceModelHost(_RegistryHost, Protocol):
    """The instance surface model detection reads."""

    @property
    def device_name(self) -> str:
        """The Better Thermostat instance name, for logging context."""
        ...


class ReleaseHost(Protocol):
    """The instance surface a release question reads."""

    @property
    def devices_released(self) -> bool:
        """Whether the user has released every device of the room."""
        ...

    @property
    def released_trvs(self) -> Set[str]:
        """The TRVs the user has released one by one, by entity id."""
        ...


def room_option_source(real_trvs: Mapping[str, object]) -> str:
    """Return the TRV a room with several TRVs reads its shared options from.

    The TRVs of such a room plan on one shared controller, which has to read
    options such as the MPC v2 room size from one TRV, the same on every
    cycle: the one whose entity ID sorts first.
    """
    return min(real_trvs)


def device_released(host: ReleaseHost, entity_id: str | None) -> bool:
    """Return whether Better Thermostat leaves the device ``entity_id`` alone.

    A device is the user's while the whole room is released, or while it is
    a TRV released on its own. A cooler that is also one of the room's TRVs
    is released with that TRV, since both roles write to the same device.
    """
    return host.devices_released or (
        entity_id is not None and entity_id in host.released_trvs
    )


def every_trv_released(host: ReleaseHost, trv_ids: Iterable[str]) -> bool:
    """Return whether no TRV among ``trv_ids`` is left for Better Thermostat.

    True while the whole room is released, or while each of the TRVs is
    released on its own. A room without TRVs has none released.
    """
    if host.devices_released:
        return True
    trv_ids = list(trv_ids)
    return bool(trv_ids) and all(
        entity_id in host.released_trvs for entity_id in trv_ids
    )


def keeps_sensor_selection(host: _CalibrationModeHost, entity_id: str) -> bool:
    """Return whether the user keeps the sensor selector of ``entity_id``.

    A TRV that regulates either on its own sensor or on an external input
    has a selector for that choice. Better Thermostat moves it to the input
    it writes unless the TRV's ``keep_sensor_selection`` option is on; then
    the option the user picked stays, whichever it is.
    """
    trv = host.real_trvs.get(entity_id)
    return trv is not None and advanced_flag(trv.advanced, CONF_KEEP_SENSOR_SELECTION)


def entry_settings(entry: BetterThermostatConfigEntry) -> dict[str, object]:
    """Return the configuration of ``entry``, wherever it is stored.

    Better Thermostat 2.0 keeps the settings in the entry's options and leaves
    its data empty; 1.9 keeps them in the data. Reading both, the options over
    the data, lets an entry last saved by either version run here.

    The values are as stored and unchecked. A reader narrows each one it
    uses, for example with ``setting_str``; a loaded entry also holds them
    parsed on its runtime data.
    """
    return {**entry.data, **entry.options}


def setting_str(settings: Mapping[str, object], key: str) -> str | None:
    """Return the string stored under ``key``, or ``None`` without one.

    A missing key and a value of any other type both read as ``None``, so
    the reader works on an entry whose settings never parsed.
    """
    value = settings.get(key)
    return value if isinstance(value, str) else None


def entry_name(entry: BetterThermostatConfigEntry) -> str:
    """Return the name of ``entry``: the stored name, else the entry's title.

    The name is read without parsing the settings, so it also works for an
    entry that is not loaded, failed setup or stores no name.
    """
    name = setting_str(entry_settings(entry), CONF_NAME)
    return entry.title if name is None else name


def entry_issue_id(
    entry_id: str, translation_key: str, entity_id: str | None = None
) -> str:
    """Return the id of the repair issue ``translation_key`` of one entry.

    The id starts with the config entry id, so a thermostat keeps its issues
    when it is renamed, two thermostats of the same name keep theirs apart,
    and unloading or removing the entry finds every issue of it. An issue
    about one entity of the entry carries that entity id as well.

    Parameters
    ----------
    entry_id : str
        The config entry the issue belongs to.
    translation_key : str
        The issue's translation key under ``issues`` in ``strings.json``.
    entity_id : str | None
        The entity the issue is about, if it is about one.

    Returns
    -------
    str
        The issue id.
    """
    if entity_id is None:
        return f"{entry_id}_{translation_key}"
    return f"{entry_id}_{translation_key}_{entity_id}"


STANDING_ISSUE_KEYS: Final[frozenset[str]] = frozenset({"night_setback_detected"})


def async_delete_entry_issues_on_unload(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the repair issues of ``entry_id`` an unload ends.

    A standing issue stays: Home Assistant keeps the user's choice to ignore
    an issue on the issue itself, so deleting it would raise it afresh after
    a reload. It goes when the entry is removed.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance.
    entry_id : str
        The config entry being unloaded.
    """
    standing = {entry_issue_id(entry_id, key) for key in STANDING_ISSUE_KEYS}
    prefix = f"{entry_id}_"
    for domain, issue_id in list(ir.async_get(hass).issues):
        if (
            domain == DOMAIN
            and issue_id.startswith(prefix)
            and issue_id not in standing
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


def stored_trv_configs(settings: Mapping[str, object]) -> list[dict[str, object]]:
    """Return the per-thermostat mappings stored in ``settings``.

    Anything other than a list under the thermostat key reads as no
    thermostats, and an element that is not a mapping is skipped, so the
    reader works on an entry whose settings never parsed.
    """
    heaters = settings.get(CONF_THERMOSTAT)
    if not isinstance(heaters, list):
        return []
    return [trv for trv in heaters if isinstance(trv, dict)]


def _shares_device(entry: er.RegistryEntry, device_id: str | None) -> bool:
    """Whether ``entry`` belongs to the device ``device_id``.

    ``None`` is no device: an entity that belongs to none shares a device
    with nothing, although every other device-less entry carries the same
    ``None``.
    """
    return device_id is not None and entry.device_id == device_id


def is_sibling_entry(entry: er.RegistryEntry, device_id: str | None) -> bool:
    """Whether ``entry`` is an entity Home Assistant runs on ``device_id``.

    A disabled entry is not loaded: it has no state, and a service call
    aimed at it is dropped, so it is no usable sibling.
    """
    return _shares_device(entry, device_id) and entry.disabled_by is None


# Discovery runs when a Better Thermostat entry is set up, so an entity
# enabled later is only picked up by the next setup.
_ENABLE_AND_RELOAD: Final = (
    "Better Thermostat picks it up once it is enabled and this Better "
    "Thermostat entry is reloaded"
)


def _report_disabled_sibling(
    self: AdapterProbeHost,
    trv: Trv | None,
    trv_entity_id: str,
    sibling_entity_id: str,
    role: str,
    outcome: str,
) -> None:
    """Warn that the ``role`` entity of a TRV is disabled in Home Assistant.

    The TRV record remembers the warning, so it is logged once per entity
    while the entity stays disabled. Without a record, as in the config
    flow, the warning is logged on every call.
    """
    if trv is not None:
        if sibling_entity_id in trv.disabled_siblings_logged:
            return
        trv.disabled_siblings_logged.add(sibling_entity_id)
    _LOGGER.warning(
        "better_thermostat %s: %s, the %s entity of %s, is disabled in Home "
        "Assistant; %s",
        self.device_name,
        sibling_entity_id,
        role,
        trv_entity_id,
        outcome,
    )


def sibling_disabled_at_write(
    self: AdapterHost, trv_entity_id: str, sibling_entity_id: str, role: str
) -> bool:
    """Whether a helper entity adopted for a TRV is disabled right now.

    An entity disabled after discovery is still the TRV's adopted helper,
    but Home Assistant drops a service call aimed at it. The caller does
    not write, and the first such skip is logged as a warning. Once the
    entity is enabled again its warning is re-armed.
    """
    entry = er.async_get(self.hass).async_get(sibling_entity_id)
    if entry is None or entry.disabled_by is None:
        trv = self.real_trvs.get(trv_entity_id)
        if trv is not None:
            trv.disabled_siblings_logged.discard(sibling_entity_id)
        return False
    _report_disabled_sibling(
        self,
        self.real_trvs.get(trv_entity_id),
        trv_entity_id,
        sibling_entity_id,
        role,
        "nothing is written to it until it is enabled again",
    )
    return True


def find_device_entity(
    entity_registry: er.EntityRegistry,
    device_id: str,
    domains: Iterable[str],
    keywords: Iterable[str],
    excluded: Iterable[str] = (),
    owner: er.RegistryEntry | None = None,
) -> str | None:
    """Return the entity_id of the first matching entity on a device.

    A match is any enabled entity belonging to ``device_id`` whose domain is
    in ``domains`` and whose name, unique_id or object-id contains any of
    ``keywords`` and none of ``excluded`` (case-insensitive). With an
    ``owner``, an entity on another Matter endpoint than the owner's is no
    match. Returns ``None`` if nothing matches.
    """
    domains = tuple(domains)
    keywords = tuple(k.lower() for k in keywords)
    excluded = tuple(k.lower() for k in excluded)
    for ent in entity_registry.entities.values():
        if not is_sibling_entry(ent, device_id) or ent.domain not in domains:
            continue
        if on_other_matter_endpoint(owner, ent):
            continue
        name = (ent.original_name or "").lower()
        uid = (ent.unique_id or "").lower()
        # Match keywords against the object-id only; the "<domain>." prefix
        # would otherwise let a keyword such as "lock" match every lock-domain
        # entity, not just the intended child-lock one.
        object_id = (ent.entity_id or "").lower().split(".", 1)[-1]

        if any(k in text for k in excluded for text in (name, uid, object_id)):
            continue
        if (
            any(k in name for k in keywords)
            or any(k in uid for k in keywords)
            or any(k in object_id for k in keywords)
        ):
            return ent.entity_id
    return None


def find_keyed_device_entity(
    entity_registry: er.EntityRegistry,
    device_id: str | None,
    domain: str,
    translation_keys: frozenset[str],
    id_fragment: str,
) -> str | None:
    """Return a sibling entity of ``device_id`` in ``domain``, or ``None``.

    The translation key is the stable, language-independent handle and is
    tried first; the id fragment is the fallback for a registry entry that
    carries none.

    Parameters
    ----------
    entity_registry : er.EntityRegistry
        The registry to search.
    device_id : str | None
        The device the sibling has to belong to. ``None`` is no device and
        matches nothing: every entity that belongs to no device would
        otherwise be a candidate. A disabled entry is no sibling either.
    domain : str
        The entity domain to search.
    translation_keys : frozenset[str]
        The translation keys that name the wanted entity.
    id_fragment : str
        Matched against the entity id, unique id and original name of a
        registry entry that carries no translation key.

    Returns
    -------
    str | None
        The entity id of the sibling whose translation key names it, the
        first id fragment match when no sibling carries one of the keys, or
        ``None`` when the device has no such entity.
    """
    siblings = [
        ent
        for ent in entity_registry.entities.values()
        if is_sibling_entry(ent, device_id) and ent.domain == domain
    ]
    for ent in siblings:
        if ent.translation_key in translation_keys:
            return ent.entity_id
    # The registry hands its entities out in insertion order, so a fragment
    # match tried per entry beats the canonical key of an entry behind it.
    # The fallback therefore runs as a second pass, and only over the entries
    # that name themselves nothing.
    for ent in siblings:
        if ent.translation_key is not None:
            continue
        haystacks = (
            (ent.entity_id or "").lower(),
            (ent.unique_id or "").lower(),
            (ent.original_name or "").lower().replace(" ", "_"),
        )
        if any(id_fragment in haystack for haystack in haystacks):
            return ent.entity_id
    return None


# Translation key of the diagnostic binary sensor Home Assistant's Matter
# integration creates from a thermostat's RemoteSensing attribute. It is on
# while the thermostat takes its LocalTemperature from a remote sensor, such
# as a room sensor bound to it over Matter Binding, instead of its own.
REMOTE_SENSING_LOCAL_TEMPERATURE_KEY: Final = (
    "thermostat_remote_sensing_local_temperature"
)


def _matter_endpoint(unique_id: str | None) -> str | None:
    """Return the endpoint a Matter entity's unique id names, if it names one.

    Home Assistant's Matter integration builds the id as ``<fabric>-<node>-
    <device postfix>-<endpoint>-<key>-<cluster>-<attribute>``; the three
    parts of the device id hold no dash, so the endpoint is the fourth part.
    """
    parts = (unique_id or "").split("-")
    return parts[3] if len(parts) >= 7 else None


def on_other_matter_endpoint(
    entry: er.RegistryEntry | None, other: er.RegistryEntry | None
) -> bool:
    """Whether two Matter entities name different endpoints of their device.

    False whenever either entity is missing, is no Matter entity, or its
    unique id names no endpoint, so only entities that are known to belong
    apart are told apart.
    """
    if (
        entry is None
        or other is None
        or entry.platform != "matter"
        or other.platform != "matter"
    ):
        return False
    endpoint = _matter_endpoint(entry.unique_id)
    other_endpoint = _matter_endpoint(other.unique_id)
    return bool(endpoint and other_endpoint and endpoint != other_endpoint)


def is_switchbot_matter_trv(hass: HomeAssistant, trv_entity_id: str) -> bool:
    """Whether a TRV is a SwitchBot device paired over Matter.

    A SwitchBot radiator thermostat reaches Matter through a SwitchBot hub.
    Home Assistant registers a bridged Matter device without a model id, so
    no quirk module can be named after its product id, and the device is known
    by its manufacturer.

    Parameters
    ----------
    hass : HomeAssistant
        The Home Assistant instance whose registries are searched.
    trv_entity_id : str
        The climate entity of the TRV.

    Returns
    -------
    bool
        True when the entity belongs to the Matter integration and its device
        names SwitchBot as the manufacturer.
    """
    entry = er.async_get(hass).async_get(trv_entity_id)
    if entry is None or entry.platform != "matter" or entry.device_id is None:
        return False
    device = dr.async_get(hass).async_get(entry.device_id)
    return (
        isinstance(device, dr.DeviceEntry)
        and (device.manufacturer or "").strip().casefold() == "switchbot"
    )


def remote_sensing_entity(hass: HomeAssistant, trv_entity_id: str) -> str | None:
    """Return the remote-sensing binary sensor of a TRV's device, if it has one.

    A Matter device without a bridge carries all its endpoints on one device,
    so a sensor whose unique id names another endpoint than the TRV's belongs
    to another thermostat of that device and is skipped.

    Parameters
    ----------
    hass : HomeAssistant
        The Home Assistant instance whose entity registry is searched.
    trv_entity_id : str
        The climate entity of the TRV.

    Returns
    -------
    str | None
        The entity id of the enabled Matter binary sensor on the TRV's device
        that tells whether the TRV's LocalTemperature is remotely sensed, or
        ``None`` when the device has none.
    """
    registry = er.async_get(hass)
    climate_entry = registry.async_get(trv_entity_id)
    if climate_entry is None or climate_entry.device_id is None:
        return None
    for sibling in er.async_entries_for_device(registry, climate_entry.device_id):
        if (
            sibling.domain == Platform.BINARY_SENSOR
            and sibling.platform == "matter"
            and sibling.translation_key == REMOTE_SENSING_LOCAL_TEMPERATURE_KEY
            and not on_other_matter_endpoint(climate_entry, sibling)
        ):
            return sibling.entity_id
    return None


def regulates_on_bound_sensor(hass: HomeAssistant, trv_entity_id: str) -> bool | None:
    """Whether a TRV regulates on a remote room sensor instead of its own.

    A Matter thermostat bound to a room temperature sensor takes its
    LocalTemperature from that sensor and controls the room on it. Its
    local temperature calibration belongs to the user and is never written:
    it applies to the thermostat's own sensor, which the thermostat falls
    back to when the bound sensor stops reporting.

    Parameters
    ----------
    hass : HomeAssistant
        The Home Assistant instance.
    trv_entity_id : str
        The climate entity of the TRV.

    Returns
    -------
    bool | None
        True while the TRV's remote-sensing binary sensor is on. False when
        it is off or the TRV's device has no such sensor. None while the
        sensor exists but reports no state, so nothing tells whether the
        TRV regulates on a remote sensor.
    """
    entity_id = remote_sensing_entity(hass, trv_entity_id)
    if entity_id is None:
        return False
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    return state.state == STATE_ON


def defers_to_bound_sensor(hass: HomeAssistant, trv_entity_id: str) -> bool:
    """Whether Better Thermostat leaves a TRV to regulate on a bound sensor.

    Such a TRV gets the target temperature unchanged and its local
    temperature calibration is left as the user set it. That holds while
    the TRV regulates on a remote sensor, and while its remote-sensing
    sensor reports no state and so cannot rule that out.

    Parameters
    ----------
    hass : HomeAssistant
        The Home Assistant instance.
    trv_entity_id : str
        The climate entity of the TRV.

    Returns
    -------
    bool
        True unless the TRV is known not to regulate on a remote sensor.
    """
    return regulates_on_bound_sensor(hass, trv_entity_id) is not False


def _temperature_input_unit(state: State | None) -> str:
    """Return the temperature unit an input publishes, Celsius without one."""
    declared = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None
    if isinstance(declared, str) and declared in TemperatureConverter.VALID_UNITS:
        return declared
    return UnitOfTemperature.CELSIUS


def external_temperature_input_celsius(state: State | None, value: float) -> float:
    """Return the degrees Celsius a value of the external input stands for.

    The inverse of the conversion :func:`external_temperature_input_value`
    applies, to a hundredth of a degree.
    """
    return round(
        TemperatureConverter.convert(
            value, _temperature_input_unit(state), UnitOfTemperature.CELSIUS
        ),
        2,
    )


def external_temperature_input_value(
    state: State | None, celsius: float, fallback_min_c: float, fallback_max_c: float
) -> float:
    """Return the value the external temperature input takes for ``celsius``.

    Zigbee2MQTT publishes the input as a ``temperature`` number in Celsius,
    which Home Assistant converts into the system unit, and checks a written
    value against the ``min`` and ``max`` it publishes in that unit. The
    reading is rounded once to the device's tenth of a degree Celsius, then
    converted into the unit the input publishes and held inside its bounds.

    Parameters
    ----------
    state : State or None
        State of the external temperature input, or None when it has none.
    celsius : float
        The room temperature in degrees Celsius.
    fallback_min_c, fallback_max_c : float
        The device's range in degrees Celsius, for an input that publishes
        no ``min`` or ``max`` of its own.

    Returns
    -------
    float
        The value to write, in the input's published unit.
    """
    attributes: Mapping[str, object] = state.attributes if state is not None else {}
    unit = _temperature_input_unit(state)

    def published(degrees: float) -> float:
        return TemperatureConverter.convert(degrees, UnitOfTemperature.CELSIUS, unit)

    def bound(name: str, fallback_celsius: float) -> float:
        try:
            return float(str(attributes[name]))
        except KeyError, TypeError, ValueError:
            return published(fallback_celsius)

    low = bound("min", fallback_min_c)
    high = bound("max", fallback_max_c)
    return max(low, min(high, published(round(celsius, 1))))


_CHILD_LOCK_DOMAINS = ("switch", "lock")
# Locks a TRV exposes beside its child lock; the bare "lock" fallback must
# never take one of these for the child lock.
_OTHER_LOCK_KINDS = ("window", "valve", "door")


def find_child_lock_entity(
    entity_registry: er.EntityRegistry, device_id: str
) -> str | None:
    """Return the entity_id of the device's child lock, if it exposes one.

    Zigbee2MQTT offers the child lock as a switch, other integrations as a
    lock. An entity named for the child lock wins over any other entity
    whose name merely contains "lock", wherever the registry lists it, so a
    device that also exposes a window or valve lock keeps that one
    untouched. A bare "lock" match is taken only when nothing is named for
    the child lock.
    """
    return find_device_entity(
        entity_registry, device_id, _CHILD_LOCK_DOMAINS, ["child_lock", "child lock"]
    ) or find_device_entity(
        entity_registry,
        device_id,
        _CHILD_LOCK_DOMAINS,
        ["lock"],
        excluded=_OTHER_LOCK_KINDS,
    )


# Sentinel for "this platform has not been set up in this process yet".
# ``None`` is a name an entry can genuinely carry, so it cannot say this.
_NO_RECORDED_NAME: Final = object()


@callback
def async_normalize_bt_entity_ids(
    hass: HomeAssistant, entry: BetterThermostatConfigEntry, domain: str
) -> None:
    """Rename BT registry entries to follow a change of the thermostat name.

    HA's entity registry reuses the existing entry on reload (unique id ==
    config entry id), so the entity_id is frozen at first creation while only
    the friendly name follows the device. Blueprints/automations that reference
    ``<domain>.bt_<room>`` then miss. Rename each existing entry to the id HA
    would generate from the current name, before the platform re-adds the
    entities (which reuse the now-correct id).

    A rename reaches this function as an in-process reload and nothing else
    does, which is what separates it from a restart. The name the ids were
    last built from is held per entry and platform for as long as the Home
    Assistant instance lives, so a setup that finds no such name is a restart.
    The ids in the registry are then whoever's they are, the user's included,
    and an entity_id its owner chose is theirs to keep. Only a name that
    differs from the recorded one is a rename, and only that renames anything.

    For the climate entity the device does not exist yet at this point in
    setup, so the desired id is derived directly from the configured name.
    For the auxiliary platforms the device already exists (climate set it up
    first), so HA's own ``async_regenerate_entity_id`` is used.

    Parameters
    ----------
    hass : HomeAssistant
        The running Home Assistant instance, supplying the entity registry
        and the runtime data the recorded names live in.
    entry : BetterThermostatConfigEntry
        The config entry whose entities are named after it.
    domain : str
        The entity platform being set up; only its registry entries are
        considered, and each platform carries its own recorded name.
    """
    name = setting_str(entry_settings(entry), CONF_NAME)
    normalized = hass.data.setdefault(NORMALIZED_ID_NAMES, {}).setdefault(
        entry.entry_id, {}
    )
    # Recorded per platform: the four calls run in one setup pass, so a single
    # record per entry would let the first of them mark the name as handled
    # and leave the other three looking at a rename that already happened.
    previous = normalized.get(domain, _NO_RECORDED_NAME)
    normalized[domain] = name
    if previous is _NO_RECORDED_NAME or previous == name:
        return

    registry = er.async_get(hass)
    for reg_entry in registry.entities.get_entries_for_config_entry_id(entry.entry_id):
        if reg_entry.platform != DOMAIN or reg_entry.domain != domain:
            continue
        if domain == Platform.CLIMATE:
            object_id = slugify(name or "better_thermostat")
            desired = registry.async_get_available_entity_id(
                domain, object_id, current_entity_id=reg_entry.entity_id
            )
        else:
            desired = registry.async_regenerate_entity_id(reg_entry)
        if desired == reg_entry.entity_id:
            continue
        try:
            registry.async_update_entity(reg_entry.entity_id, new_entity_id=desired)
        except ValueError as err:
            _LOGGER.warning(
                "better_thermostat %s: could not rename %s to %s: %s",
                name,
                reg_entry.entity_id,
                desired,
                err,
            )


def normalize_calibration_mode(
    mode: CalibrationMode | str | float | None,
) -> CalibrationMode | None:
    """Normalize a calibration_mode field from TRV advanced data.

    A mode name is matched regardless of case and surrounding whitespace.
    A name this version does not know, and any other value, is no mode.
    """

    # Backwards compatibility: older configs stored numeric calibration modes
    # (e.g. 0 for DEFAULT). Only map known values.
    if isinstance(mode, (int, float)):
        try:
            numeric = int(mode)
        except TypeError, ValueError:
            numeric = None
        if numeric == 0:
            return CalibrationMode.DEFAULT
        return None

    if isinstance(mode, CalibrationMode):
        return mode
    if isinstance(mode, str):
        try:
            return CalibrationMode(mode.strip().lower())
        except ValueError:
            return None
    return None


def configured_calibration_mode(
    advanced: Mapping[str, object],
) -> CalibrationMode | None:
    """Return the calibration mode a TRV's advanced settings select.

    A known mode name is matched regardless of case and surrounding
    whitespace, and the legacy numeric ``0`` reads as ``DEFAULT``. A setting
    that names nothing (missing, ``None``, another number or a non-string)
    selects ``DEFAULT_CALIBRATION_MODE``, the mode the config flow
    preselects and fills in for a submission without one. A string that
    names no mode this version knows returns ``None``: the calibration then
    runs the passive cascade, and no mode-specific entity or controller is
    set up.
    """
    mode = advanced.get(CONF_CALIBRATION_MODE)
    if isinstance(mode, str):
        return normalize_calibration_mode(mode)
    normalized = (
        normalize_calibration_mode(mode) if isinstance(mode, (int, float)) else None
    )
    if normalized is None:
        return DEFAULT_CALIBRATION_MODE
    return normalized


def configured_calibration_output(
    advanced: Mapping[str, object],
) -> CalibrationOutput | None:
    """Return the calibration type a TRV's advanced settings select.

    Only an exact type name selects a type. A missing, ``None`` or unknown
    setting returns ``None``: Better Thermostat then sends the room target
    to the TRV unchanged and looks for no offset or valve channel.
    """
    output = advanced.get(CONF_CALIBRATION)
    if not isinstance(output, str):
        return None
    try:
        return CalibrationOutput(output)
    except ValueError:
        return None


def entity_uses_calibration_mode(
    bt: _CalibrationModeHost, entity_id: str, expected: CalibrationMode
) -> bool:
    """Check if the given TRV has ``expected`` calibration mode configured."""

    try:
        _trv = bt.real_trvs.get(entity_id)
        advanced: Mapping[str, object] = _trv.advanced if _trv is not None else {}
    except AttributeError:
        return False
    return configured_calibration_mode(advanced) == expected


def entity_uses_mpc_calibration(bt: _CalibrationModeHost, entity_id: str) -> bool:
    """Check if entity uses MPC calibration mode."""
    return entity_uses_calibration_mode(bt, entity_id, CalibrationMode.MPC_CALIBRATION)


def get_hvac_bt_mode(self: BetterThermostat, mode: HVACMode) -> HVACMode:
    """Return the mode Better Thermostat publishes for a room mode.

    Either spelling of "on" is published in the spelling the instance's own
    mode list carries, HEAT_COOL for a room with a cooler and HEAT otherwise.
    """
    if mode in (HVACMode.HEAT, HVACMode.HEAT_COOL):
        return self.map_on_hvac_mode
    return mode


def room_mode_intent(mode: HVACMode) -> HVACMode:
    """Return the mode a room holds for a mode it is switched into.

    A room with a cooler publishes "on" as HEAT_COOL and a room without one
    as HEAT, and a device may call its heating mode either. The room itself
    holds one intent for both, HEAT; the published state and each device's
    command are derived from it at their own edge.

    Parameters
    ----------
    mode : HVACMode
        the mode the room is switched into, in any of its spellings

    Returns
    -------
    HVACMode
        HEAT for either spelling of "on", the mode unchanged otherwise
    """
    if mode == HVACMode.HEAT_COOL:
        return HVACMode.HEAT
    return mode


def normalize_hvac_mode(value: HVACMode | str) -> HVACMode | str:
    """Normalize a hvac_mode value to a proper HVACMode enum when possible.

    Accepts
    -------
    value : HVACMode | str
        - HVACMode enum: returned as-is
        - Strings like 'heat', 'off', 'heat_cool', 'auto', 'dry', 'fan_only'
        - Strings like 'HVACMode.HEAT' (will be converted to HVACMode.HEAT)

    Returns
    -------
    HVACMode | str
        HVACMode if recognized, otherwise the lowercased string without prefix.
    """
    if isinstance(value, HVACMode):
        return value
    if isinstance(value, str):
        raw = value.strip()
        # Strip enum-like prefix if present
        if raw.lower().startswith("hvacmode."):
            raw = raw.split(".", 1)[1]
        key = raw.lower()
        mapping = {
            "off": HVACMode.OFF,
            "heat": HVACMode.HEAT,
            "cool": HVACMode.COOL,
            "heat_cool": HVACMode.HEAT_COOL,
            "auto": HVACMode.AUTO,
            "dry": HVACMode.DRY,
            "fan_only": HVACMode.FAN_ONLY,
        }
        return mapping.get(key, key)
    return value


def device_offers_mode(trv_modes: Iterable[HVACMode | str], hvac_mode: str) -> bool:
    """Whether the device's reported mode list contains this mode.

    Parameters
    ----------
    trv_modes : Iterable[HVACMode | str]
            The device's reported ``hvac_modes`` list.
    hvac_mode : str
            The mode to look for.

    Returns
    -------
    bool
            ``True`` when the list carries the mode. Both sides are
            normalized, so mode lists holding ``HVACMode`` members, plain
            strings or ``"HVACMode.HEAT"`` spellings compare alike.
    """
    target = normalize_hvac_mode(hvac_mode)
    return any(normalize_hvac_mode(mode) == target for mode in trv_modes)


def offered_mode_signature(
    trv_modes: Iterable[HVACMode | str] | None,
) -> frozenset[str]:
    """Reduce a reported mode list to the set of modes it offers.

    Parameters
    ----------
    trv_modes : Iterable[HVACMode | str] | None
            HVAC modes a device reports, in any spelling.

    Returns
    -------
    frozenset[str]
            Normalized mode names, so two lists that differ only in order,
            in capitalization or in ``HVACMode`` versus ``"HVACMode.HEAT"``
            spelling reduce to the same value.
    """
    if not trv_modes:
        return frozenset()
    return frozenset(str(normalize_hvac_mode(mode)) for mode in trv_modes)


def adopt_reported_hvac_modes(trv: Trv, reported_modes: object) -> None:
    """Cache the HVAC modes a device reports on its state.

    Parameters
    ----------
    trv : Trv
            Per-TRV state holding the cached mode list.
    reported_modes : object
            Value of the device's ``hvac_modes`` attribute. An absent or
            empty list keeps the cached one: it means the device published
            no capabilities in this event, not that it lost them. The modes
            already annunciated as not offered are forgotten only when the
            offered set really changes, so a republication in a different
            order or a different spelling does not repeat the annunciation.
    """
    if not isinstance(reported_modes, list) or not reported_modes:
        return
    if offered_mode_signature(reported_modes) != offered_mode_signature(trv.hvac_modes):
        trv.unsupported_modes_logged.clear()
    trv.hvac_modes = reported_modes


def _unsupported_mode_hint(trv: Trv) -> str:
    """Name the remedy for a device that does not offer the mode BT wants.

    Parameters
    ----------
    trv : Trv
            The TRV whose advanced configuration decides.

    Returns
    -------
    str
            A sentence naming the setting that resolves the situation. The
            heat auto swapped option decides whether BT writes ``heat`` or
            ``auto``, so which way to turn it depends on its current
            setting: a device without ``auto`` is only asked for ``auto``
            because the option is already on.
    """
    if advanced_flag(trv.advanced, CONF_HEAT_AUTO_SWAPPED):
        return (
            "Disable the heat auto swapped option unless 'auto' really is this "
            "device's heating mode."
        )
    return (
        "Switch the device to its heating mode, or enable the heat auto swapped "
        "option if 'auto' means 'heat' on this device."
    )


def _clamp_to_offered_mode(
    self: BetterThermostat,
    trv: Trv,
    entity_id: str,
    hvac_mode: str,
    inbound: bool,
    fallbacks: Sequence[str] = (),
) -> str | None:
    """Drop an outbound mode the device does not offer.

    Parameters
    ----------
    self : BetterThermostat
            The thermostat instance, used for the log message.
    trv : Trv
            The TRV whose mode list decides, and which tracks the modes
            already annunciated.
    entity_id : str
            Entity id of that TRV.
    hvac_mode : str
            The mode about to be written.
    inbound : bool
            True if the mode is coming from the device, False if it is
            coming from HA.
    fallbacks : Sequence[str]
            The modes a quirk translation started from, most preferred
            first. When the translated mode is unwritable but one of them is
            offered, writing that one still puts the device into the state
            BT asked for.

    Returns
    -------
    str | None
            The mode itself when it may be written, the first offered
            fallback when only such a one is offered, ``None`` when the
            device offers none of them and its mode is to be left untouched.
    """
    trv_modes = trv.hvac_modes
    if inbound or not trv_modes:
        return hvac_mode
    if normalize_hvac_mode(hvac_mode) == HVACMode.OFF or device_offers_mode(
        trv_modes, hvac_mode
    ):
        return hvac_mode

    key = str(normalize_hvac_mode(hvac_mode))
    fallback = next(
        (mode for mode in fallbacks if device_offers_mode(trv_modes, mode)), None
    )

    if fallback is not None:
        fallback_key = f"{key}->{normalize_hvac_mode(fallback)}"
        if fallback_key not in trv.unsupported_modes_logged:
            trv.unsupported_modes_logged.add(fallback_key)
            _LOGGER.warning(
                "better_thermostat %s: %s does not offer HVAC mode %s, it offers %s. "
                "Writing %s instead. %s",
                self.device_name,
                entity_id,
                hvac_mode,
                trv_modes,
                fallback,
                _unsupported_mode_hint(trv),
            )
        return fallback

    if key not in trv.unsupported_modes_logged:
        trv.unsupported_modes_logged.add(key)
        _LOGGER.error(
            "better_thermostat %s: %s does not offer HVAC mode %s, it offers %s. "
            "The device mode is left untouched and only the setpoint is written. %s",
            self.device_name,
            entity_id,
            hvac_mode,
            trv_modes,
            _unsupported_mode_hint(trv),
        )
    return None


def mode_remap(
    self: BetterThermostat, entity_id: str, hvac_mode: str, inbound: bool = False
) -> str | None:
    """Remap HVAC mode to correct mode if nessesary.

    Parameters
    ----------
    self : BetterThermostat
            The thermostat instance holding the per-TRV configuration.
    entity_id : str
            entity id of the TRV whose mode is being remapped
    hvac_mode : str
            HVAC mode to be remapped

    inbound : bool
            True if the mode is coming from the device, False if it is coming from the HA.

    Returns
    -------
    str | None
            remapped mode according to device's quirks, or ``None`` for an
            outbound mode the device does not offer, meaning the device's
            mode is left untouched, and for a reported AUTO on a device
            without the heat auto swapped option, meaning the report is
            ignored.
    """
    trv = self.real_trvs.get(entity_id)
    if trv is None:
        return hvac_mode

    _heat_auto_swapped = advanced_flag(trv.advanced, CONF_HEAT_AUTO_SWAPPED)

    if _heat_auto_swapped:
        # HEAT and HEAT_COOL are the same demand seen from two instances: a
        # room with a cooler carries its heat demand as HEAT_COOL, because
        # that is the mode such an instance offers instead of HEAT. Both name
        # the device's heating mode, which is what the swap calls AUTO, and
        # both fall back the same way, so which of the two arrives makes no
        # difference to what the device receives. HEAT is preferred over
        # HEAT_COOL as a fallback for the same reason the unswapped path
        # prefers it: HEAT_COOL is the heating mode only of a device that
        # offers nothing narrower.
        if not inbound and hvac_mode in (HVACMode.HEAT, HVACMode.HEAT_COOL):
            return _clamp_to_offered_mode(
                self,
                trv,
                entity_id,
                HVACMode.AUTO,
                inbound,
                fallbacks=(HVACMode.HEAT, HVACMode.HEAT_COOL),
            )
        # HEAT is the instance-level spelling of that demand in both cases:
        # get_hvac_bt_mode() re-expresses it as HEAT_COOL for a room with a
        # cooler, so the reported mode reaches the entity as HEAT_COOL there
        # and as HEAT everywhere else.
        if hvac_mode == HVACMode.AUTO and inbound:
            return HVACMode.HEAT
        # A device without AUTO receives HEAT or HEAT_COOL as its heating
        # mode, so a reported HEAT_COOL is it heating, as on an unswapped
        # device. Where AUTO is offered, AUTO is the heating mode and a
        # reported HEAT_COOL is some other mode of the device.
        if (
            inbound
            and hvac_mode == HVACMode.HEAT_COOL
            and not device_offers_mode(trv.hvac_modes or (), HVACMode.AUTO)
        ):
            return HVACMode.HEAT
        return _clamp_to_offered_mode(self, trv, entity_id, hvac_mode, inbound)

    # A reported HEAT_COOL is the device heating, whichever other modes it
    # offers: HEAT is the instance-level spelling of that demand, and a device
    # offering both spellings may still report the wider one.
    if inbound and hvac_mode == HVACMode.HEAT_COOL:
        return HVACMode.HEAT
    trv_modes = trv.hvac_modes
    if not trv_modes:
        return hvac_mode
    # The cache holds the device's own spelling, so the two translations are
    # decided on the normalized list like the clamp below is.
    offers_heat = device_offers_mode(trv_modes, HVACMode.HEAT)
    offers_heat_cool = device_offers_mode(trv_modes, HVACMode.HEAT_COOL)
    if not offers_heat and offers_heat_cool:
        # entity only supports HEAT_COOL, but not HEAT - need to translate
        if not inbound and hvac_mode == HVACMode.HEAT:
            return HVACMode.HEAT_COOL
    if not offers_heat_cool and offers_heat:
        # entity only supports HEAT, but not HEAT_COOL - need to translate.
        # Only the outbound direction needs it: HEAT is already the
        # instance-level spelling of the heating demand, which is what
        # get_hvac_bt_mode() re-expresses as HEAT_COOL for a room with a
        # cooler.
        if not inbound and hvac_mode == HVACMode.HEAT_COOL:
            return HVACMode.HEAT

    if hvac_mode == HVACMode.AUTO:
        # The mode is annunciated once per offered set, like the clamp does it,
        # so an unswapped instance asked for AUTO every cycle says so once.
        auto_key = str(normalize_hvac_mode(hvac_mode))
        if auto_key not in trv.unsupported_modes_logged:
            trv.unsupported_modes_logged.add(auto_key)
            _LOGGER.error(
                "better_thermostat %s: %s HVAC mode %s is not supported by this "
                "device, is it possible that you forgot to set the heat auto "
                "swapped option?",
                self.device_name,
                entity_id,
                hvac_mode,
            )
        # A reported AUTO is ambiguous without the swap option, so it is not
        # decoded at all: the instance keeps its mode and the next control
        # cycle writes that mode back to the device.
        if inbound:
            return None
        return HVACMode.OFF

    return _clamp_to_offered_mode(self, trv, entity_id, hvac_mode, inbound)


def member_counts_as_off(self: BetterThermostat, entity_id: str, state: State) -> bool:
    """Whether one group member is effectively off.

    This is the single reading of "off" behind the room-level rule that both
    the startup path and the runtime event path apply: a room is off only when
    every one of its heads is off, and it heats as soon as one head heats.

    A member counts as off when its reported HVAC state is ``off`` or, for a
    ``no_off_system_mode`` device (which never reports ``off``), when its
    current setpoint has dropped to that device's minimum temperature. The
    setpoint is read via :func:`attr_to_celsius` so it is compared in Celsius,
    like ``min_temp``. ``target_temp_low`` carries the setpoint whenever
    ``temperature`` yields nothing: a device that supports both a single target
    and a target range publishes ``temperature`` as ``None`` while it runs on
    the range.

    ``min_temp`` comes from the cached :class:`Trv` and falls back to the
    reported state, because ``Trv.min_temp`` is filled by ``_initialize_trvs``
    — which runs after the startup mode is decided, so a caller in the startup
    path finds the cache still empty.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass`` and ``real_trvs``
    entity_id : str
            entity id of the group member to judge
    state : State
            the member's reported state

    Returns
    -------
    bool
            True when the member is off, False when it heats

    See Also
    --------
    group_all_members_off : applies this reading to the whole room
    """
    if state.state == HVACMode.OFF:
        return True

    member = self.real_trvs.get(entity_id)
    if member is None or not advanced_flag(member.advanced, CONF_NO_OFF_SYSTEM_MODE):
        return False

    setpoint = attr_to_celsius(
        self, state, "temperature", None, "member_counts_as_off()"
    )
    if setpoint is None:
        setpoint = attr_to_celsius(
            self, state, "target_temp_low", None, "member_counts_as_off()"
        )
    min_temp = member.min_temp
    if min_temp is None:
        min_temp = attr_to_celsius(
            self, state, "min_temp", None, "member_counts_as_off()"
        )
    return setpoint_at_minimum(
        setpoint,
        min_temp,
        step=member.target_temp_step,
        whole_degrees=published_in_whole_fahrenheit(
            state, self.hass.config.units.temperature_unit
        ),
    )


def group_all_members_off(self: BetterThermostat) -> bool:
    """Whether every available group member is effectively off.

    Gates group-wide "switch off" adoptions so a single valve entering frost
    protection (reported as ``off`` in HA) or a single ``no_off_system_mode``
    valve dropping to its minimum temperature cannot turn the whole room off.
    With at most one TRV under control there is no group to disagree, so the
    gate is open.

    A device carrying both roles that Better Thermostat switched off in a room
    that is on says nothing about the room: the heating channel rests it while
    the room needs no heat. It keeps the gate closed rather than leaving the
    vote, because the member that reports ``off`` would otherwise be the only
    one asked in a room with one radiator.

    What makes one member count as off is :func:`member_counts_as_off`, which
    the startup path reads too so the two cannot drift apart.
    """
    # A released TRV is the user's, and what it reports decides nothing
    # about the room, like a member that is not there.
    trv_ids = [
        entity_id
        for entity_id in self.real_trvs
        if not device_released(self, entity_id)
    ]
    if len(trv_ids) <= 1:
        return True

    saw_member = False
    for entity_id in trv_ids:
        state = self.hass.states.get(entity_id)
        if not state_is_live(state):
            continue
        saw_member = True
        if _rested_by_better_thermostat(self, entity_id):
            return False
        if not member_counts_as_off(self, entity_id, state):
            return False
    return saw_member


def _rested_by_better_thermostat(self: BetterThermostat, entity_id: str) -> bool:
    """Whether Better Thermostat wants a dual-role device off in a room that is on.

    A device switched off at its own controls while the room wants it to heat
    or cool is not at rest, also when the write that would switch it on again
    was refused. It counts as off like any other member.
    """
    return (
        entity_id == dual_role_entity_id(self)
        and self.bt_hvac_mode != HVACMode.OFF
        and self.real_trvs[entity_id].rested
    )


def heating_power_valve_position(
    self: BetterThermostat, entity_id: str, room_temperature: float | None
) -> float | None:
    """Compute an expected valve position from the heating power.

    Given the global `heating_power` estimate, the heating target and the
    room temperature the control law runs on, a heuristic mapping to a
    valve opening fraction is returned (between 0.0 and 1.0). The caller
    passes that room temperature, so a substitute reading (for example the
    TRV mean under SENSOR_FALLBACK) sizes the valve the same way as the
    room sensor does.

    Returns ``None`` when the room temperature or the heating target is
    missing: without both there is no demand to size the valve from.

    Examples (resulting valve_fraction for a given delta_kelvin and heating_power):

    | delta_kelvin | hp=0.02 | hp=0.01 | hp=0.005 |
    |-----------|---------|---------|----------|
    | 0.1       | 0.0871  | 0.1678  | 0.3232   |
    | 0.2       | 0.1678  | 0.3232  | 0.6227   |
    | 0.3       | 0.2462  | 0.4744  | 0.9139   |
    | 0.4       | 0.3232  | 0.6227  | 1.0000   |
    | 0.5       | 0.3992  | 0.7691  | 1.0000   |
    """
    target_temperature = (
        regulation_target(self) if self.heat_target_temperature is not None else None
    )
    if room_temperature is None or target_temperature is None:
        _LOGGER.debug(
            "better_thermostat %s: %s / heating_power_valve_position - no room "
            "temperature (%s) or heating target (%s) to size the valve from",
            self.device_name,
            entity_id,
            room_temperature,
            target_temperature,
        )
        return None
    _delta_kelvin = float(target_temperature) - float(room_temperature)

    # A room at or above its target needs no valve opening.
    if _delta_kelvin <= 0:
        _LOGGER.debug(
            f"better_thermostat {self.device_name}: {entity_id} "
            f"room temperature >= target ({room_temperature} >= {target_temperature}), "
            f"setting valve to 0%"
        )
        return 0.0

    # Ensure heating_power is bounded to realistic values
    # This protects against incorrectly learned high values
    heating_power = max(
        MIN_HEATING_POWER, min(MAX_HEATING_POWER, float(self.heating_power))
    )

    # Original formula with improved robustness
    a = 0.019
    b = 0.946
    valve_fraction = a * (_delta_kelvin / heating_power) ** b

    # Apply minimum valve position when heating is actively needed
    # If delta_kelvin > threshold, ensure minimum valve opening
    # This prevents the system from getting stuck with too-low valve positions
    if _delta_kelvin > VALVE_MIN_THRESHOLD_TEMP_DIFF:
        valve_fraction = max(VALVE_MIN_OPENING_LARGE_DIFF, valve_fraction)
    elif _delta_kelvin >= VALVE_MIN_SMALL_DIFF_THRESHOLD:
        # For smaller differences, use a proportional minimum
        min_valve = (
            VALVE_MIN_BASE
            + (_delta_kelvin - VALVE_MIN_SMALL_DIFF_THRESHOLD)
            * VALVE_MIN_PROPORTIONAL_SLOPE
        )
        valve_fraction = max(min_valve, valve_fraction)

    # Bound to valid range
    valve_fraction = max(0.0, min(1.0, valve_fraction))

    _LOGGER.debug(
        "better_thermostat %s: %s / heating_power_valve_position - temp diff: %s - heating power: %s (bounded) - expected valve position: %s%%",
        self.device_name,
        entity_id,
        round(_delta_kelvin, 1),
        round(heating_power, 4),
        round(valve_fraction * 100),
    )
    return valve_fraction


def clamp_valve_percent(value: float) -> int:
    """Normalize a valve intent to an integer percentage in 0..100.

    Intents stay in device percent; the user's valve_max_opening cap is
    enforced by the safety hull at the command boundary.

    Parameters
    ----------
    value : float
            The valve intent to normalize.

    Returns
    -------
    int
            The clamped percentage in ``0..100``.

    Raises
    ------
    ValueError
            If ``value`` is not finite. A non-finite input would otherwise
            map to a full-open command, so callers must supply their own
            fallback instead.
    """
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError("valve percent must be finite")
    return round(max(0.0, min(100.0, numeric)))


def is_reasonable_temperature(value: float | None) -> bool:
    """Return ``True`` iff ``value`` is a plausible indoor temperature in °C.

    Rejects ``None`` and any value outside ``MIN_REASONABLE_TEMPERATURE`` ..
    ``MAX_REASONABLE_TEMPERATURE``. Out-of-range values are typically
    marker / garbage readings produced by upstream integrations (for
    example, AVM Fritz!DECT exposes 126.5 / 127 °C when the thermostat is
    in OFF / ON mode).
    """
    if value is None:
        return False
    return MIN_REASONABLE_TEMPERATURE <= value <= MAX_REASONABLE_TEMPERATURE


def convert_to_float(
    value: str | int | float | None, instance_name: str, context: str
) -> float | None:
    """Convert value to float or print error message.

    Non-finite readings yield None rather than propagating: a NaN never
    compares equal to anything downstream and an infinity saturates every
    comparison. A magnitude so large that dividing it by the step overflows
    to infinity fails the conversion as well.

    Parameters
    ----------
    value : str | int | float | None
            the value to convert to float
    instance_name : str
            the name of the instance thermostat
    context : str
            the name of the function which is using this, for printing an error message

    Returns
    -------
    float | None
            the converted value, or None if the value cannot be parsed
            or is not finite (NaN/inf)
    """
    if value is None or value == "None":
        return None
    try:
        numeric = float(value)
        if not math.isfinite(numeric):
            _LOGGER.debug(
                "better thermostat %s: Rejected non-finite value '%s' in %s",
                instance_name,
                value,
                context,
            )
            return None
        # Use 0.01 step (2 decimal places) to preserve sensor precision.
        # Rounding to 0.1 can turn 19.97 into 20.0, leading to incorrect
        # HVAC action decisions.
        return round_by_step(numeric, 0.01)
    except ValueError, TypeError, AttributeError, KeyError, OverflowError:
        _LOGGER.debug(
            "better thermostat %s: Could not convert '%s' to float in %s",
            instance_name,
            value,
            context,
        )
        return None


def convert_to_float_celsius(
    value: str | int | float | None,
    instance_name: str,
    context: str,
    unit_of_measurement: str | None = None,
) -> float | None:
    """Convert value to float and ensure it is in Celsius.

    If *unit_of_measurement* names Fahrenheit or Kelvin the value is converted
    to Celsius after the initial float conversion.

    Parameters
    ----------
    value : str | int | float | None
            the value to convert
    instance_name : str
            thermostat instance name (for logging)
    context : str
            calling function context (for logging)
    unit_of_measurement : str | None
            the unit of the incoming value (e.g. ``UnitOfTemperature.FAHRENHEIT``)

    Returns
    -------
    float | None
            the value in Celsius, or None if conversion failed
    """
    result = convert_to_float(value, instance_name, context)
    if result is not None and unit_of_measurement in (
        UnitOfTemperature.FAHRENHEIT,
        UnitOfTemperature.KELVIN,
    ):
        result = TemperatureConverter.convert(
            result, unit_of_measurement, UnitOfTemperature.CELSIUS
        )
        result = round(result, 2)
    return result


def state_temperature_unit(
    attributes: Mapping[str, object] | None, system_unit: str
) -> str:
    """Resolve the temperature unit of a state's attributes.

    ``climate`` entities report their temperatures in the Home Assistant system
    unit and do not expose a ``temperature_unit`` / ``unit_of_measurement``
    attribute. ``system_unit`` (``hass.config.units.temperature_unit``) is used
    as the fallback so the values are interpreted in the right unit. Sensors
    that carry an explicit ``unit_of_measurement`` keep it.

    Parameters
    ----------
    attributes : Mapping[str, object] | None
            the state attributes to inspect, or None when the state is missing
    system_unit : str
            the configured system temperature unit, used as fallback

    Returns
    -------
    str
            the resolved temperature unit, or ``system_unit`` when no explicit
            unit attribute is present
    """
    if not attributes:
        return system_unit
    for attr in ("temperature_unit", "unit_of_measurement"):
        unit = attributes.get(attr)
        if isinstance(unit, str):
            return unit
    return system_unit


def celsius_to_system_temperature(hass: HomeAssistant, temperature: float) -> float:
    """Convert a Celsius temperature to the Home Assistant system unit.

    The outbound counterpart to :func:`attr_to_celsius`: Better Thermostat
    works in Celsius internally, while ``climate`` service payloads must
    carry the system unit. On Fahrenheit installs the value is converted
    and rounded to one decimal; otherwise it is returned unchanged.

    Temperatures are held at full precision inside and rounded once, at the
    edge, onto the grid of whoever receives them: here the tenth of a degree
    Fahrenheit a setpoint is written in, as the entity publishes its own
    temperatures in tenths too.

    Parameters
    ----------
    hass : HomeAssistant
            the Home Assistant instance supplying the configured system unit
    temperature : float
            the temperature in Celsius

    Returns
    -------
    float
            the temperature expressed in the system unit
    """
    if hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT:
        return round(
            TemperatureConverter.convert(
                temperature, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT
            ),
            1,
        )
    return temperature


def supports_temperature_range(state: State | None) -> bool:
    """Check whether a climate state advertises TARGET_TEMPERATURE_RANGE.

    Centralizes the supported_features bitmask check so write paths
    (model quirks) and read/confirmation paths stay in sync if the
    detection logic ever needs to change.

    Parameters
    ----------
    state : State | None
            the climate entity state to inspect

    Returns
    -------
    bool
            True if the range feature bit is set, False otherwise
            (including when state is None)
    """
    if state is None:
        return False
    supported_features = state.attributes.get("supported_features", 0)
    return bool(supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE)


def supports_single_target_temperature(state: State | None) -> bool:
    """Check whether a climate state advertises TARGET_TEMPERATURE.

    The counterpart to :func:`supports_temperature_range`. Home Assistant
    rejects a ``set_temperature`` call carrying ``temperature`` when the entity
    does not advertise this feature, so write paths need both bits to pick the
    payload a device accepts.

    Parameters
    ----------
    state : State | None
            the climate entity state to inspect

    Returns
    -------
    bool
            True if the single-setpoint feature bit is set, False otherwise
            (including when state is None)
    """
    if state is None:
        return False
    supported_features = state.attributes.get("supported_features", 0)
    return bool(supported_features & ClimateEntityFeature.TARGET_TEMPERATURE)


# The attribute a device publishes its setpoint under depends on the role it
# plays: BT drives a TRV towards the lower bound of a range and a cooler
# towards the upper one. The single-setpoint key comes first in both cases,
# because a device that offers it is driven through it.
TRV_SETPOINT_KEYS = ("temperature", "target_temp_low")
COOLER_SETPOINT_KEYS = ("temperature", "target_temp_high")


class InboundSetpoint(NamedTuple):
    """A setpoint reported by a controlled device, prepared for adoption.

    Attributes
    ----------
    raw : float
            the reported value in °C, before range clamping
    value : float
            the reported value in °C after clamping into BT's range
    clamped : bool
            whether clamping changed the value
    is_echo : bool
            whether the report is BT's own write coming back
    """

    raw: float
    value: float
    clamped: bool
    is_echo: bool


def read_setpoint_celsius(
    self: BetterThermostat, state: State | None, keys: tuple[str, ...], log_source: str
) -> float | None:
    """Read the first usable setpoint attribute from a state and return it in °C.

    A climate entity that supports both a single target and a target range
    publishes the key it does not currently drive as None, so a
    present-but-empty attribute must not stop the next key from being read.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass`` and ``device_name``
    state : State | None
            the climate entity state to inspect, or None when unavailable
    keys : tuple[str, ...]
            the attribute names to try, in order of precedence
    log_source : str
            caller name, forwarded to attr_to_celsius for logging context

    Returns
    -------
    float | None
            the setpoint in Celsius, or None when no key holds a usable value
    """
    if state is None:
        return None
    for key in keys:
        if state.attributes.get(key) is None:
            continue
        setpoint = attr_to_celsius(self, state, key, None, log_source)
        if setpoint is not None:
            return setpoint
    return None


def normalize_step(value: float | int | str | None, fallback: float = 0.5) -> float:
    """Coerce a reported temperature step to a usable positive float.

    NaN and infinity survive ``float()`` and pass a ``<= 0`` test, so they are
    rejected explicitly: a NaN step makes every echo comparison false, an
    infinite one makes them all true.
    """
    if value is None:
        return fallback
    try:
        step = float(value)
    except TypeError, ValueError:
        return fallback
    if not math.isfinite(step) or step <= 0:
        return fallback
    return step


def reported_setpoint_step_celsius(
    state: State | None, device_name: str, system_unit: str, log_source: str
) -> float | None:
    """Return the setpoint step a state publishes, as a Celsius delta.

    This is the unit rule and nothing else. A device publishes its step in its
    own unit, so a Fahrenheit step is scaled as a temperature difference (5/9)
    rather than run through the absolute Fahrenheit-to-Celsius conversion. The
    unit is resolved from the same attributes mapping the step was read from,
    because that is the device the step belongs to.

    ``None`` means the state publishes no convertible step. A missing attribute
    and an attribute holding ``None`` are the same case and are not logged; a
    value that fails conversion is logged by ``convert_to_float``. Sign and
    magnitude are not judged and no fallback is applied, so a caller that needs
    a usable positive step supplies its own.

    Parameters
    ----------
    state : State | None
            the device state carrying the reported ``target_temp_step``, or
            None when the state is missing
    device_name : str
            the Better Thermostat instance name, for logging context
    system_unit : str
            the configured system temperature unit, used when the attributes
            name no unit of their own
    log_source : str
            caller name, forwarded to convert_to_float for logging context

    Returns
    -------
    float | None
            the reported step as a Celsius delta, or None when the state
            publishes no convertible step
    """
    attributes: Mapping[str, object] = state.attributes if state is not None else {}
    raw_step = attributes.get(ATTR_TARGET_TEMP_STEP)
    if raw_step is None:
        return None
    # The raw value is stringified before conversion, which is what makes a
    # boolean fail: ``float(True)`` is 1.0, while ``float("True")`` raises.
    step = convert_to_float(str(raw_step), device_name, log_source)
    if step is None:
        return None
    if state_temperature_unit(attributes, system_unit) == UnitOfTemperature.FAHRENHEIT:
        return round(step * 5.0 / 9.0, 4)
    return step


def device_setpoint_step(
    self: BetterThermostat, state: State, log_source: str
) -> float:
    """Return a controlled device's setpoint step as a °C delta.

    The step belongs to the device that reports it and carries that device's
    unit, so a Fahrenheit reading is converted to a Celsius delta before it can
    be compared with a Celsius setpoint. A device that publishes no usable step
    falls back to Better Thermostat's own step.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass``, ``device_name``
            and the configured step
    state : State
            the device state carrying the reported ``target_temp_step``
    log_source : str
            caller name, forwarded for logging context

    Returns
    -------
    float
            the device's setpoint step as a positive Celsius delta
    """
    step = reported_setpoint_step_celsius(
        state, self.device_name, self.hass.config.units.temperature_unit, log_source
    )
    if step is None or step <= 0:
        return normalize_step(self.bt_target_temperature_step)
    return step


@overload
def on_cooler_grid(
    self: BetterThermostat, cooler_state: State, value: float
) -> float: ...


@overload
def on_cooler_grid(
    self: BetterThermostat, cooler_state: State, value: float | None
) -> float | None: ...


def on_cooler_grid(
    self: BetterThermostat, cooler_state: State, value: float | None
) -> float | None:
    """Return a cooler setpoint in °C as it lies on the cooler's own grid.

    The cooler publishes its step in the system unit, so a Fahrenheit value is
    rounded in Fahrenheit and brought back; the payload's conversion then
    lands on that grid point again. A cooler that publishes no usable step
    holds whole degrees on a Fahrenheit system, Home Assistant's precision
    for that unit, and on a Celsius system is rounded onto the step its
    reports are compared with. A cooler published in whole degrees
    Fahrenheit reports a finer step back rounded, so it is written on whole
    degrees whatever its step. A value that is None, such as a cooling
    target not set yet, stays None.
    """
    if value is None:
        return None
    fahrenheit = self.hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT
    step = convert_to_float(
        str(cooler_state.attributes.get("target_temp_step")),
        self.device_name,
        "control_cooler()",
    )
    if step is None or step <= 0:
        if not fahrenheit:
            return round_by_step(
                value, device_setpoint_step(self, cooler_state, "control_cooler()")
            )
        step = 1.0
    if fahrenheit:
        if published_in_whole_fahrenheit(cooler_state, UnitOfTemperature.FAHRENHEIT):
            step = max(step, 1.0)
        on_grid = round_by_step(
            TemperatureConverter.convert(
                value, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT
            ),
            step,
        )
        return TemperatureConverter.convert(
            on_grid, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
        )
    return round_by_step(value, step)


def setpoint_echo_window(step: float) -> float:
    """Return the distance below which a setpoint difference is grid noise.

    A reported value carries the rounding of ``convert_to_float``'s 0.01 grid
    while the device's step and the values BT wrote sit on the device's own
    grid, so one full step of movement can land a hair below ``step``. The
    window shrinks by that noise and stays positive for a tiny step.

    Parameters
    ----------
    step : float
            the device's setpoint step in °C

    Returns
    -------
    float
            the largest difference that still counts as the same setpoint
    """
    return max(step - SETPOINT_MATCH_TOLERANCE, SETPOINT_MATCH_TOLERANCE)


def get_cool_temperature_bounds(
    self: BetterThermostat,
) -> tuple[float | None, float | None]:
    """Return the cooling channel's bounds, None where none is known.

    The counterpart of ``bt_min_temp`` / ``bt_max_temp`` for the cooling
    channel: a bound the cooler has not resolved falls back to the heating
    one, which is the only range of a thermostat without a cooler, and stays
    None while that is unknown as well.

    Parameters
    ----------
    self :
            the Better Thermostat instance carrying both ranges

    Returns
    -------
    tuple[float | None, float | None]
            the lower and upper bound, in °C
    """
    lower = (
        self.cool_min_temperature
        if self.cool_min_temperature is not None
        else self.bt_min_temp
    )
    upper = (
        self.cool_max_temperature
        if self.cool_max_temperature is not None
        else self.bt_max_temp
    )
    return lower, upper


def get_heat_temperature_range(self: BetterThermostat) -> tuple[float, float]:
    """Return the range the heating target is held to.

    Unlike ``bt_min_temp`` / ``bt_max_temp`` it is never open: a bound no
    device has reported yet falls back to Home Assistant's default for a
    climate entity, which is what the entity publishes in that case.

    Parameters
    ----------
    self :
            the Better Thermostat instance carrying the heating range

    Returns
    -------
    tuple[float, float]
            the lower and upper bound, in °C
    """
    lower = self.bt_min_temp
    upper = self.bt_max_temp
    return (
        CLIMATE_DEFAULT_MIN_TEMP if lower is None else lower,
        CLIMATE_DEFAULT_MAX_TEMP if upper is None else upper,
    )


def get_cool_temperature_range(self: BetterThermostat) -> tuple[float, float]:
    """Return the range the cooling target is held to.

    The closed counterpart of :func:`get_cool_temperature_bounds`: a bound
    that is unknown there falls back to :func:`get_heat_temperature_range`.

    Parameters
    ----------
    self :
            the Better Thermostat instance carrying both ranges

    Returns
    -------
    tuple[float, float]
            the lower and upper bound, in °C
    """
    heat_lower, heat_upper = get_heat_temperature_range(self)
    lower, upper = get_cool_temperature_bounds(self)
    return (
        heat_lower if lower is None else lower,
        heat_upper if upper is None else upper,
    )


def resolve_inbound_setpoint(
    self: BetterThermostat,
    state: State | None,
    *,
    keys: tuple[str, ...],
    known_values: tuple[float | None, ...],
    step: float,
    log_source: str,
    cooling: bool = False,
    echo_offset: float = 0.0,
) -> InboundSetpoint | None:
    """Prepare a setpoint reported by a controlled device for adoption.

    The shared adoption gate for setpoints BT does not own: it resolves the
    value to °C via :func:`read_setpoint_celsius`, clamps it into BT's range,
    and decides whether it is BT's own write coming back. A device settles a
    written value on its own grid and republishes it, sometimes from a later
    poll whose context is not BT's, so anything within one device step of a
    value BT wrote is an echo. User input moves a setpoint by at least one
    step. Answering rather than logging keeps the caller free to decide
    whether a clamp is worth reporting.

    A write of BT's own comes back in one of two shapes, and both are the same
    question. The device republishes the written value verbatim, which the
    reported value answers; or the write was itself the product of a clamp, and
    the device's out-of-range report maps back onto that written value, which
    the clamped value answers. Either match means the device is carrying BT's
    own write, so a report is an echo when either comparison lands inside the
    window.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass``, ``device_name``
            and the configured range
    state : State | None
            the device state carrying the reported setpoint
    keys : tuple[str, ...]
            the attribute names to try, in order of precedence
    known_values : tuple[float | None, ...]
            the values BT itself wrote, in °C; non-numeric entries are ignored
    step : float
            the device's setpoint step as a Celsius delta; a step read from a
            device attribute carries that device's unit and has to be converted
            before it is passed
    log_source : str
            caller name, forwarded for logging context
    cooling : bool
            whether the setpoint is adopted into the cooling channel, which
            bounds it by the cooling range instead of the heating one
    echo_offset : float
            Offset between the reported setpoint and the displayed heating
            target, used to compare bounded reports with device writes.

    Returns
    -------
    InboundSetpoint | None
            the resolved setpoint, or None when the state holds no usable value
    """
    raw = read_setpoint_celsius(self, state, keys, log_source)
    if raw is None:
        return None

    # A bound stays None until a child entity reports one, so each side is
    # enforced only once it is known. Non-overlapping device ranges leave the
    # lower bound above the upper one, so the two bounds are applied in
    # sequence rather than exclusively and the upper one decides.
    lower, upper = (
        get_cool_temperature_bounds(self)
        if cooling
        else (self.bt_min_temp, self.bt_max_temp)
    )
    value = raw
    clamped = False
    if lower is not None and value < lower:
        value = lower
        clamped = True
    if upper is not None and upper < value:
        value = upper
        clamped = True

    echo_window = setpoint_echo_window(step)
    echo_value = raw - echo_offset
    if lower is not None and echo_value < lower:
        echo_value = lower
    if upper is not None and upper < echo_value:
        echo_value = upper
    echo_value += echo_offset
    is_echo = any(
        isinstance(known, (int, float))
        and (
            abs(raw - known) < echo_window
            or (clamped and abs(echo_value - known) < echo_window)
        )
        for known in known_values
    )
    return InboundSetpoint(raw=raw, value=value, clamped=clamped, is_echo=is_echo)


# A cooler may snap a received setpoint onto its own step grid (e.g. 0.5 °C,
# or a whole-°F grid). A post-send reading within this distance of the sent
# value counts as that device-side quantization, not as an unapplied command.
COOLER_QUANTIZATION_TOLERANCE_K = 0.5

# The command one cooler channel attempted, as the failure backoff compares
# it: the wanted mode on the mode channel, and the (high, low) bound pair on
# the setpoint channel, where the lower bound is absent for a single-setpoint
# write.
CoolerCommand = HVACMode | tuple[float, float | None] | None


class CoolerFailureRun(NamedTuple):
    """A channel's run of consecutive send failures of one command.

    Attributes
    ----------
    count : int
        Failures in the run, at least one
    failed_at : float
        Monotonic time of the latest failure
    command : CoolerCommand
        The command every failure of the run attempted
    """

    count: int
    failed_at: float
    command: CoolerCommand


class SentCommand[T](NamedTuple):
    """The last command a cooler channel sent successfully.

    Attributes
    ----------
    value : T
        The value written
    sent_at : float | None
        Monotonic time of the write, or None once the resend throttle no
        longer paces the value
    """

    value: T
    sent_at: float | None


# The cooler send cache :func:`cooler_send_cache` returns. Spelled
# functionally because the keys are lookup strings, not attribute names.
CoolerSendCache = TypedDict(  # noqa: UP013
    "CoolerSendCache",
    {
        "temperature": SentCommand[float],
        "temperature_settled": float,
        "temperature_failed": CoolerFailureRun,
        "target_temp_low": SentCommand[float],
        "target_temp_low_settled": float,
        "hvac_mode": SentCommand[HVACMode],
        "hvac_mode_decided": HVACMode,
        "hvac_mode_failed": CoolerFailureRun,
        "hvac_mode_reported": float,
        "hvac_mode_resent_early": bool,
    },
    total=False,
)


def cooler_send_cache(self: BetterThermostat) -> CoolerSendCache:
    """Return the cooler send-cache.

    Holds the last successfully sent command per channel as a
    :class:`SentCommand` for the resend throttle, with no send time once the
    throttle no longer paces that value, the settled reading of each written
    channel, the mode the last cycle decided on for the hysteresis band, each
    channel's :class:`CoolerFailureRun`, the monotonic time the cooler last
    reported a mode change of its own, and whether the last mode command went
    out ahead of the resend throttle.

    Parameters
    ----------
    self :
            self instance of better_thermostat, carrying the cache

    Returns
    -------
    CoolerSendCache
            the cache, which the caller mutates in place
    """
    return self._cooler_last_sent


def last_sent_cooler_temperature(self: BetterThermostat) -> float | None:
    """Return the cooling setpoint BT last wrote to the cooler, in °C.

    Parameters
    ----------
    self :
            self instance of better_thermostat, supplying the send cache

    Returns
    -------
    float | None
            the setpoint of the last successful write, or None when no write
            has succeeded yet
    """
    sent = cooler_send_cache(self).get("temperature")
    return sent.value if sent is not None else None


def settle_cooler_reading(self: BetterThermostat, reading: float) -> float | None:
    """Return the cooler's answer to BT's last setpoint write, latching it.

    A cooler may hold a written setpoint on a coarser grid than the one it
    publishes, or than the one BT falls back to when it publishes none: a
    whole-degree unit sent 22.5 °C holds 22 °C. The first reading within
    ``COOLER_QUANTIZATION_TOLERANCE_K`` of the last write is taken as that
    answer and kept as the settled reading until the next write replaces it.
    The control cycle counts the write as applied while the device stays on
    that reading, and the inbound handler reads a report on it as the write
    coming back rather than as a press on the device.

    Parameters
    ----------
    self :
            self instance of better_thermostat, carrying the send cache
    reading : float
            the cooling setpoint the cooler reports, in °C

    Returns
    -------
    float | None
            the settled reading, or None while the cooler has not answered the
            last write, or no write has succeeded yet
    """
    last_sent = cooler_send_cache(self)
    settled = last_sent.get("temperature_settled")
    if settled is not None:
        return settled
    sent = last_sent_cooler_temperature(self)
    if sent is None or abs(reading - sent) > COOLER_QUANTIZATION_TOLERANCE_K:
        return None
    last_sent["temperature_settled"] = reading
    return reading


def dual_role_entity_id(self: BetterThermostat) -> str | None:
    """Return the entity that carries both the heating and the cooling role.

    A configuration may name the same climate entity as a controlled
    thermostat and as the cooler, which is what a reversible air conditioner
    is. Such a device holds one HVAC mode and one setpoint for both channels,
    so a cycle that drives it from both leaves the last write standing and the
    other channel's intent lost, and a report of either channel's write reads
    as user input to the other. Recognising the overlap is what lets exactly
    one channel own the device at a time.

    Parameters
    ----------
    self :
            self instance of better_thermostat, supplying ``cooler_entity_id``
            and ``real_trvs``

    Returns
    -------
    str | None
            the shared entity id, or None when the cooler is a device of its
            own and when no cooler is configured
    """
    cooler = self.cooler_entity_id
    if cooler is not None and cooler in self.real_trvs:
        return cooler
    return None


def cooling_owns_dual_role_device(self: BetterThermostat, entity_id: str) -> bool:
    """Answer whether the cooling channel drives a shared device right now.

    The ownership question the control cycle asks before it dispatches the
    heating channel. It reads the decision :func:`control_cooler` latched for
    this cycle and falls back to the device's own reported mode while no
    decision has been taken yet — the state a restart leaves behind, and the
    same seed the cooling hysteresis uses for its hold edge.

    Parameters
    ----------
    self :
            self instance of better_thermostat, supplying the cooling decision
            latch and ``hass``
    entity_id : str
            entity id the question is asked about

    Returns
    -------
    bool
            True while the cooling channel owns the device; False for every
            entity that does not carry both roles
    """
    if entity_id != dual_role_entity_id(self):
        return False
    decided = cooler_send_cache(self).get("hvac_mode_decided")
    if decided is not None:
        return decided == HVACMode.COOL
    state = self.hass.states.get(entity_id)
    return state is not None and state.state == HVACMode.COOL


def cooling_owns_dual_role_report(
    self: BetterThermostat, entity_id: str, reported_mode: HVACMode | str | None
) -> bool:
    """Answer whether a report from a shared device names the cooling channel.

    A shared device publishes one setpoint for two targets, so the mode it
    reports is the statement about which target a press on its own controls
    meant. The latched decision covers the window in which the cooling channel
    has written its setpoint but not yet its mode.

    Parameters
    ----------
    self :
            self instance of better_thermostat, supplying the cooling decision
            latch
    entity_id : str
            entity id the report came from
    reported_mode :
            HVAC mode that entity reports right now

    Returns
    -------
    bool
            True when the report belongs to the cooling channel; False for
            every entity that does not carry both roles
    """
    if entity_id != dual_role_entity_id(self):
        return False
    if reported_mode == HVACMode.COOL:
        return True
    return cooler_send_cache(self).get("hvac_mode_decided") == HVACMode.COOL


def cooler_mode_diverges(self: BetterThermostat, state: State | None) -> bool:
    """Answer whether a cooler reports a mode other than the one BT decided.

    The cooling decision :func:`control_cooler` latched is the mode the cooler
    should hold. A cooler that holds another one, because it came back from
    an outage in the mode it had before, or because something other than
    Better Thermostat switched it, needs a control cycle to be put back.

    Parameters
    ----------
    self :
            self instance of better_thermostat, supplying the cooling decision
            latch
    state :
            the cooler's reported state

    Returns
    -------
    bool
            True when the cooler reports a mode and it differs from the
            latched decision; False while no decision has been taken yet, for
            a state that says nothing about the device, and for a cooler that
            carries the heating role as well, whose mode the heating channel
            reconciles
    """
    if self.cooler_entity_id is None or dual_role_entity_id(self) is not None:
        return False
    decided = cooler_send_cache(self).get("hvac_mode_decided")
    if decided is None or state is None or state_says_nothing(state):
        return False
    return state.state != decided


def state_says_nothing(state: State | None) -> bool:
    """Answer whether a state carries no statement about its own device.

    A missing state, ``unavailable`` and ``unknown`` all leave the device
    unaccounted for, while attributes can still be present on every one of
    them: a climate entity publishes its full attribute set while it reports
    ``unknown``, and one that writes the state machine directly keeps the
    attributes it last set. A reading taken from such a state is retained
    rather than reported, so a caller that would act on it as a live value has
    to decline it.

    Parameters
    ----------
    state : State | None
            the device state to inspect

    Returns
    -------
    bool
            True when the state is missing, ``unavailable`` or ``unknown``
    """
    return not state_is_live(state)


def state_is_live(state: State | None) -> TypeGuard[State]:
    """Answer whether a state reports its device as it is now.

    The exact negation of :func:`state_says_nothing`: a present state that is
    neither ``unavailable`` nor ``unknown``. A True answer narrows *state* to
    ``State``. A False answer leaves it ``State | None``, because an
    ``unavailable`` or ``unknown`` state is still a ``State`` and its retained
    attributes stay readable.

    Parameters
    ----------
    state : State | None
            the device state to inspect

    Returns
    -------
    TypeGuard[State]
            True when the state is present and neither ``unavailable`` nor
            ``unknown``
    """
    return state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)


def state_is_assumed(state: State | None) -> bool:
    """Answer whether a state shows the last command rather than the device.

    An entity that cannot read its device back, such as an optimistic MQTT
    entity, flags its state with ``assumed_state``. Such a state repeats
    whatever was last sent to it, so it confirms nothing about the device.

    Parameters
    ----------
    state : State | None
            the entity state to inspect

    Returns
    -------
    bool
            True when the state is present and flagged ``assumed_state``
    """
    return state is not None and state.attributes.get(ATTR_ASSUMED_STATE) is True


def is_own_context(self: BetterThermostat, context: object) -> bool:
    """Return whether a state change carries the context of one of BT's writes.

    BT writes each control cycle under a context of its own, and a device
    reports under the context of a write for a few seconds after it.
    """
    return context == self.context or context in self.command_contexts


def resolve_state_change_event(
    self: BetterThermostat,
    event: Event[EventStateChangedData],
    device_label: str,
    *,
    skip_own_context: bool = True,
) -> tuple[State, State, str] | None:
    """Return the states of a device event worth acting on, or None.

    Shared prologue of the device event handlers: an event is actionable when
    it carries both states, both are States with attributes, it names an
    entity, and, unless ``skip_own_context`` is False, it does not carry the
    context of one of BT's own writes.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``context`` and ``device_name``
    event :
            the state change event to inspect
    device_label : str
            role of the device in log messages, e.g. ``"TRV"`` or ``"Cooler"``
    skip_own_context : bool
            whether an event under BT's own context is skipped; a caller that
            tells BT's writes apart from a press by their values passes False

    Returns
    -------
    tuple[State, State, str] | None
            (old_state, new_state, entity_id) when actionable, with the entity
            id guaranteed to be a string, else None
    """
    old_state = event.data.get("old_state")
    new_state = event.data.get("new_state")
    entity_id = event.data.get("entity_id")

    if new_state is None or old_state is None:
        _LOGGER.debug(
            "better_thermostat %s: %s %s update contained not all necessary data "
            "for processing, skipping",
            self.device_name,
            device_label,
            entity_id,
        )
        return None

    if not isinstance(new_state, State) or not isinstance(old_state, State):
        _LOGGER.debug(
            "better_thermostat %s: %s %s update contained not a State, skipping",
            self.device_name,
            device_label,
            entity_id,
        )
        return None

    if new_state.attributes is None:
        _LOGGER.debug(
            "better_thermostat %s: %s %s update had no attributes, skipping",
            self.device_name,
            device_label,
            entity_id,
        )
        return None

    if not isinstance(entity_id, str):
        _LOGGER.debug(
            "better_thermostat %s: %s update without an entity id, skipping",
            self.device_name,
            device_label,
        )
        return None

    if skip_own_context and is_own_context(self, event.context):
        return None

    return old_state, new_state, entity_id


def attr_to_celsius(
    self: BetterThermostat,
    state: State | None,
    key: str,
    default: str | int | float | None = None,
    context: str = "",
) -> float | None:
    """Read a temperature attribute from a foreign state and return it in °C.

    The single inbound boundary for foreign temperatures: it resolves the source
    unit via :func:`state_temperature_unit` (system-unit fallback, since
    ``climate`` entities expose no unit attribute) and converts to the Celsius
    Better Thermostat works in internally.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass`` and ``device_name``
    state : State | None
            the source state to read from, or None when it is unavailable
    key : str
            the attribute name holding the temperature (e.g. ``"temperature"``)
    default : str | int | float | None
            value used when the attribute is missing
    context : str
            calling context, forwarded for logging

    Returns
    -------
    float | None
            the temperature in Celsius, or None if conversion failed

    See Also
    --------
    convert_to_float_celsius : performs the unit conversion
    state_temperature_unit : resolves the source unit
    """
    attributes = state.attributes if state is not None else {}
    return convert_to_float_celsius(
        str(attributes.get(key, default)),
        self.device_name,
        context,
        unit_of_measurement=state_temperature_unit(
            attributes, self.hass.config.units.temperature_unit
        ),
    )


# The grids Home Assistant publishes a climate entity's temperatures on,
# coarsest first: whole degrees, halves and tenths.
_PUBLISHED_GRIDS = (1.0, 0.5, 0.1)

# A published value this close to a point of a grid is on it: it only carries
# the float noise of convert_to_float's 0.01 grid.
_ON_GRID_TOLERANCE = 1e-6


def _published_grid(value: float) -> float | None:
    """Return the coarsest published grid ``value`` lies on, or None."""
    for grid in _PUBLISHED_GRIDS:
        if abs(value / grid - round(value / grid)) < _ON_GRID_TOLERANCE:
            return grid
    return None


def read_bound_celsius(
    self: BetterThermostat,
    state: State | None,
    key: str,
    *,
    lower: bool,
    context: str = "",
) -> float | None:
    """Read a setpoint bound from a foreign state and return it in °C.

    The bound becomes the limit every setpoint is clamped to, and Home
    Assistant checks a setpoint against the device's own, unrounded bound, so
    a bound read outward of it lets a refused setpoint through.

    A bound in Celsius is read as published. On a Fahrenheit system Home
    Assistant converts a device's bound and rounds it to the entity's
    precision (whole degrees unless the integration states halves or tenths),
    so the published value may lie up to half a published step outside the
    device's bound. The bound is read half of the coarsest step its value
    fits inward, which puts it inside the device's range whatever precision
    the integration stated, and then inward onto the tenth of a degree the
    thermostat publishes its own range in and writes setpoints in: a bound
    between two tenths would be rounded outward again at that edge.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass`` and ``device_name``
    state : State | None
            the source state to read from, or None when it is unavailable
    key : str
            the attribute holding the bound (``"min_temp"`` or ``"max_temp"``)
    lower : bool
            True for a lower bound, which moves up; False for an upper one
    context : str
            calling context, forwarded for logging

    Returns
    -------
    float | None
            the bound in Celsius, or None when the state publishes none
    """
    attributes = state.attributes if state is not None else {}
    unit = state_temperature_unit(attributes, self.hass.config.units.temperature_unit)
    return bound_to_celsius(
        str(attributes.get(key)),
        unit,
        lower=lower,
        instance_name=self.device_name,
        context=context,
    )


def bound_to_celsius(
    value: str | int | float | None,
    unit: str,
    *,
    lower: bool,
    instance_name: str,
    context: str = "",
) -> float | None:
    """Convert a published setpoint bound to Celsius; see :func:`read_bound_celsius`."""
    bound = convert_to_float(value, instance_name, context)
    if bound is None or unit != UnitOfTemperature.FAHRENHEIT:
        return bound
    grid = _published_grid(bound)
    if grid is not None:
        bound += grid / 2 if lower else -grid / 2
    # Rounded first, so float noise cannot tip a tenth over the edge.
    tenths = round(bound * 10, 6)
    bound = (math.ceil(tenths) if lower else math.floor(tenths)) / 10
    return TemperatureConverter.convert(
        bound, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
    )


def get_current_set_temperatures(
    self: BetterThermostat, state: State | None, log_source: str
) -> set[float]:
    """Read the single-setpoint and range-low temperatures from a climate state.

    Centralizes the "read temperature and target_temp_low, then build a
    non-None set" logic shared by control_trv()'s write-skip check and
    check_target_temperature()'s confirmation polling. A device's
    supported_features range bit doesn't guarantee its setpoint is
    actually driven via target_temp_low -- only a model-specific quirk
    makes that true, and an un-quirked range-capable device may still
    only ever be written via plain "temperature" through the generic
    adapter. Returning both non-None values as a set lets callers accept
    a match on either, correct regardless of which path performed the
    write.

    Parameters
    ----------
    self :
            the Better Thermostat instance, supplying ``hass`` and ``device_name``
    state : State | None
            the climate entity state to inspect, or None when unavailable
    log_source : str
            caller name, forwarded to attr_to_celsius for logging context

    Returns
    -------
    set[float]
            the set of non-None current setpoints (temperature and,
            when range mode is supported, target_temp_low)
    """
    single = attr_to_celsius(self, state, "temperature", None, log_source)
    range_low = (
        attr_to_celsius(self, state, "target_temp_low", None, log_source)
        if supports_temperature_range(state)
        else None
    )
    return {v for v in (single, range_low) if v is not None}


# Written setpoints are rounded on the device step grid (round_by_step with
# e.g. 0.1, or a Fahrenheit step converted to Celsius), while read-back values
# pass through convert_to_float's 0.01 grid. The two grids are not
# binary-float compatible, so exact equality between a written and a read-back
# setpoint is unreliable. 0.01 covers both the float-grid noise (~1e-14) and
# the worst legitimate write-vs-readback divergence (half the 0.01 read grid,
# 0.005), while staying far below the smallest distinguishable setpoint step
# (0.1) — it can never conflate two distinct setpoints.
SETPOINT_MATCH_TOLERANCE = 0.01


def matches_any_setpoint(
    value: float | None,
    setpoints: set[float],
    tolerance: float = SETPOINT_MATCH_TOLERANCE,
) -> bool:
    """Check whether a setpoint matches any element of a set within a tolerance.

    Written setpoints (rounded on the device step grid) and read-back
    setpoints (rounded on convert_to_float's 0.01 grid) land on different
    binary-float grids, so callers compare them with this tolerance-based
    check instead of exact set membership.

    Parameters
    ----------
    value : float | None
            the setpoint to look for, or None when no value is available
    setpoints : set[float]
            the setpoints to compare against
    tolerance : float
            maximum absolute difference still considered a match
            (default: SETPOINT_MATCH_TOLERANCE)

    Returns
    -------
    bool
            True if value is not None and lies within tolerance of any
            element of setpoints, False otherwise (including for an
            empty set)
    """
    if value is None:
        return False
    return any(abs(value - setpoint) <= tolerance for setpoint in setpoints)


# Half a whole degree Fahrenheit, in Kelvin: how far a setpoint Home
# Assistant published in whole degrees may lie above the one the device holds.
_HALF_FAHRENHEIT_DEGREE = 5.0 / 18.0

# A whole degree Fahrenheit, in Kelvin: the grid of a setpoint Home Assistant
# publishes in whole degrees.
_WHOLE_FAHRENHEIT_DEGREE = 5.0 / 9.0

# The temperatures a climate state publishes at the precision of its entity.
_PRECISION_ATTRIBUTES = (
    "min_temp",
    "max_temp",
    "current_temperature",
    "temperature",
    "target_temp_low",
    "target_temp_high",
)


def published_in_whole_fahrenheit(state: State | None, system_unit: str) -> bool:
    """Whether Home Assistant publishes this climate state in whole degrees Fahrenheit.

    The state does not name the precision it was rounded to, so it is read
    off the temperatures published with it, the setpoints among them: every
    one of them a whole degree. An entity that states halves or tenths shows
    a finer value in at least one of them nearly always; a reading and a
    setpoint that both land on a whole degree at once are rare.
    """
    if system_unit != UnitOfTemperature.FAHRENHEIT or state is None:
        return False
    values = [
        convert_to_float(str(state.attributes.get(key)), "", "published precision")
        for key in _PRECISION_ATTRIBUTES
    ]
    present = [value for value in values if value is not None]
    return bool(present) and all(_published_grid(value) == 1.0 for value in present)


def published_setpoint_grid(
    step: float, state: State | None, system_unit: str
) -> float:
    """Return the grid, as a °C delta, a setpoint is written to a device on.

    The device holds its setpoint on its own ``step``. A state Home Assistant
    publishes in whole degrees Fahrenheit rounds that setpoint once more, so
    a setpoint written between two whole degrees comes back on one of its
    neighbours and never as written. Written on whole degrees, it comes back
    unchanged; a head holding half degrees Celsius (0.9 °F) is barely finer
    than that. The coarser of the two grids is the one written on.

    It also covers a step whose unit the state does not tell: Home Assistant
    publishes ``target_temp_step`` in the device's own unit and names no
    unit for it, so the step of a head working in Celsius is read in
    Fahrenheit.

    Parameters
    ----------
    step : float
            the device's setpoint step in °C
    state : State | None
            the device state the setpoint is published in
    system_unit : str
            the configured system temperature unit

    Returns
    -------
    float
            the grid a setpoint is written on, as a °C delta
    """
    if published_in_whole_fahrenheit(state, system_unit):
        return max(step, _WHOLE_FAHRENHEIT_DEGREE)
    return step


def as_published_setpoint(
    value: float | None, state: State | None, system_unit: str
) -> float | None:
    """Return ``value`` the way Home Assistant publishes it back, in °C.

    A state published in whole degrees Fahrenheit reports a setpoint the
    device holds on the whole degree nearest to it. A device step coarser
    than a whole degree Fahrenheit, a whole degree Celsius say, puts the
    held setpoint between two of them, so the report differs from the value
    written by up to half a degree Fahrenheit. Compared with a report, the
    written value is taken on that same degree. Any other state publishes
    the value as it is, and no value stays none.

    Parameters
    ----------
    value : float | None
            the setpoint in °C as the device holds it
    state : State | None
            the device state the setpoint is published in
    system_unit : str
            the configured system temperature unit

    Returns
    -------
    float | None
            the setpoint in °C as the state reports it
    """
    if value is None or not published_in_whole_fahrenheit(state, system_unit):
        return value
    fahrenheit = round(value * 9.0 / 5.0 + 32.0)
    return (fahrenheit - 32.0) * 5.0 / 9.0


def setpoint_at_minimum(
    setpoint: float | None,
    min_temp: float | None,
    *,
    step: float | None,
    whole_degrees: bool,
) -> bool:
    """Whether a setpoint a device reports sits at the thermostat's minimum.

    ``min_temp`` is the lowest setpoint Better Thermostat writes to the
    device, and the device holds the first point of its ``step`` grid at or
    above it: that is where it is parked. It reports that back on the 0.01
    grid of a reading. On a Fahrenheit system the minimum lies inward of the
    device's own, so a device turned down to its end stop reports less than
    it. And a device Home Assistant publishes in whole degrees Fahrenheit
    (``whole_degrees``) may report a parked setpoint up to half a degree
    above the one it holds. All of these are the device at its minimum; a
    setpoint any higher is one the user chose.
    """
    if setpoint is None or min_temp is None:
        return False
    parked = min_temp
    if step:
        parked = max(min_temp, round_by_step(min_temp, step, Rounding.up))
    slack = SETPOINT_MATCH_TOLERANCE
    if whole_degrees:
        slack += _HALF_FAHRENHEIT_DEGREE
    return setpoint <= parked + slack


class Rounding:
    """Rounding helpers for stable step-based rounding.

    Provides minor offsets to avoid floating point rounding artifacts when
    converting values to integer steps.
    """

    @staticmethod
    def up(x: float) -> float:
        """Round up with a tiny epsilon to avoid FP artifacts."""
        return math.ceil(x - 0.0001)

    @staticmethod
    def down(x: float) -> float:
        """Round down with a tiny epsilon to avoid FP artifacts."""
        return math.floor(x + 0.0001)

    @staticmethod
    def nearest(x: float) -> float:
        """Round to nearest step with a small epsilon to avoid up-rounding."""
        return round(x - 0.0001)


# A value closer than this to a point of the step grid is on it.
# Temperatures are read on a 0.01 grid and a Fahrenheit step is held to four
# decimals, so a value meant to sit on the grid misses it by up to half a
# reading step, and rounding it up or down would move it a whole step. A
# value a full reading step away is a different reading and keeps its
# direction.
_STEP_GRID_SNAP = 0.005


def round_by_step(
    value: float, step: float, f_rounding: Callable[[float], float] = Rounding.nearest
) -> float:
    """Round the value based on the allowed decimal 'step' size.

    A value closer than ``_STEP_GRID_SNAP`` to a grid point is taken as that
    point whatever the rounding direction; on a step too fine for that, a
    quarter of the step stands in for it.

    Parameters
    ----------
    value : float
            the value to round
    step : float
            size of one step
    f_rounding : callable
            rounding function (default: Rounding.nearest)

    Returns
    -------
    float
            the rounded value
    """
    # convert to integer number of steps for rounding, then convert back to decimal
    steps = value / step
    nearest = round(steps)
    if abs(steps - nearest) * step < min(_STEP_GRID_SNAP, step / 4):
        return nearest * step
    return f_rounding(steps) * step


class ValveEntityInfo(TypedDict):
    """A valve position helper entity discovered for one TRV.

    Attributes
    ----------
    entity_id : str
        Entity ID of the helper.
    writable : bool
        Whether the helper sits in a domain the integration can write to.
    reason : str
        Which classification matched; the primary key candidates are ranked
        by, and logged with the pick.
    domain : str
        Home Assistant domain the helper lives in.
    """

    entity_id: str
    writable: bool
    reason: str
    domain: str


# Known translation_key values used by TRV integrations for valve-related entities.
# These are stable, language-independent identifiers set by the integration.
_VALVE_TRANSLATION_KEYS: dict[str, str] = {
    "valve_position": "valve_position",
    "valve_opening_degree": "valve_opening_degree",
    "pi_heating_demand": "pi_heating_demand",
    "heating_demand": "pi_heating_demand",
    # Shelly BLU TRV uses this translation_key
    "valve": "valve_position",
}

# The closing degree is the share of the valve held shut: the complement of
# the opening Better Thermostat writes and reads back. Taken as the valve
# entity it would receive the opening percentage as it stands and report the
# opposite of what was sent, so it is never one.
_VALVE_CLOSING_TRANSLATION_KEY = "valve_closing_degree"
_VALVE_CLOSING_DESCRIPTORS = ("valve_closing_degree", "valve closing degree")

# The Sonoff TRV-ZBT's idle_valve_position is the opening the device holds
# while it does not heat. Better Thermostat writes it alongside
# heating_valve_position and reads the valve back from the latter, so the
# idle opening is never the valve entity.
_VALVE_IDLE_DESCRIPTORS = ("idle_valve_position",)

# Device models whose valve takes a position only as a pair of numbers that
# their model quirk writes together: the Sonoff TRVZB's opening and closing
# degree, the TRV-ZBT's heating and idle opening. The adapter's channel
# writes the one number this lookup finds, which would leave the other at
# its old value, so on these models that number is read back but not
# offered as writable. The names are lower case and compared without regard
# to case, as the quirk modules match.
_MODELS_WITH_A_PAIRED_VALVE = frozenset({"trv-zbt", "trvzb"})


async def find_valve_entity(
    self: AdapterProbeHost, entity_id: str, *, trv: Trv | None = None
) -> ValveEntityInfo | None:
    """Locate a per-TRV valve position helper entity, if available.

    Parameters
    ----------
    self : AdapterProbeHost
        Host providing Home Assistant access and the name to log under.
    entity_id : str
        Entity ID of the TRV to look up.
    trv : Trv or None
        Record of the TRV, which remembers the warning about a disabled
        helper so it is logged once; None where no record exists yet.

    Returns
    -------
    ValveEntityInfo or None
        The entity_id, whether it appears writable, and the detection
        reason; None if no related entity could be found.
    """
    entity_registry = er.async_get(self.hass)
    reg_entity = entity_registry.async_get(entity_id)
    if reg_entity is None:
        return None

    # Some integrations (notably certain Zigbee stacks) may expose valve helpers
    # under a different Home Assistant device_id than the climate entity.
    # To support these, also match candidates by shared device identifiers.
    dev_reg = dr.async_get(self.hass)
    device_id = reg_entity.device_id
    base_device = dev_reg.async_get(device_id) if device_id is not None else None
    base_identifiers: set[tuple[str, str]] = set(
        base_device.identifiers if base_device is not None else set()
    )

    # Only a main device carries a model; a child device has none. Zigbee2MQTT
    # names the model in model_id, ZHA in model, which may carry a
    # description in parentheses after it. A registry that names none leaves
    # the model the TRV's quirk was chosen by.
    base_model = (
        base_device.model_id or base_device.model
        if isinstance(base_device, dr.DeviceEntry)
        else None
    )
    if not base_model and trv is not None:
        base_model = trv.model
    # The name is cut before the parentheses as the model the quirk is
    # loaded for is, so a model this set names here is driven by the quirk
    # that writes the pair.
    paired_valve = (
        isinstance(base_model, str)
        and re.sub(r"\s*\(.*\)\s*$", "", base_model).strip().lower()
        in _MODELS_WITH_A_PAIRED_VALVE
    )

    config_entry_id = reg_entity.config_entry_id
    if config_entry_id is None:
        return None
    entity_entries = async_entries_for_config_entry(entity_registry, config_entry_id)
    preferred_domains = {"number", "input_number"}

    def _device_matches(candidate: er.RegistryEntry) -> bool:
        # Strong match: same device
        if _shares_device(candidate, reg_entity.device_id):
            return True
        # Fallback: match by shared device identifiers
        if not base_identifiers:
            return False
        cand_device_id = candidate.device_id
        if not cand_device_id:
            return False
        cand_device = dev_reg.async_get(cand_device_id)
        cand_identifiers = cand_device.identifiers if cand_device is not None else set()
        return bool(base_identifiers.intersection(cand_identifiers))

    def _classify_by_translation_key(entity: er.RegistryEntry) -> str | None:
        """Classify entity by its translation_key (stable, language-independent)."""
        tk = entity.translation_key
        if tk and tk in _VALVE_TRANSLATION_KEYS:
            return _VALVE_TRANSLATION_KEYS[tk]
        return None

    def _classify(uid: str, candidate_entity_id: str, original_name: str) -> str | None:
        """Classify by string matching (fallback for integrations without translation_key)."""
        descriptor = f"{uid} {candidate_entity_id} {original_name}".lower()
        # Sonoff TRVZB (and some others) expose explicit valve degree entities
        if "valve_opening_degree" in descriptor:
            return "valve_opening_degree"

        # Existing patterns
        if "pi_heating_demand" in descriptor:
            return "pi_heating_demand"
        if "valve_position" in descriptor:
            return "valve_position"

        # Generic fallbacks: try to catch "valve ... position/opening/degree"
        if "valve" in descriptor and (
            "position" in descriptor
            or "opening" in descriptor
            or "degree" in descriptor
        ):
            return "valve_generic"

        if descriptor.endswith("_position") or descriptor.endswith(" position"):
            return "position"
        return None

    def _is_closing_degree(entity: er.RegistryEntry) -> bool:
        if entity.translation_key == _VALVE_CLOSING_TRANSLATION_KEY:
            return True
        descriptor = (
            f"{entity.unique_id or ''} {entity.entity_id or ''} "
            f"{entity.original_name or ''}"
        ).lower()
        return any(
            marker in descriptor
            for marker in (*_VALVE_CLOSING_DESCRIPTORS, *_VALVE_IDLE_DESCRIPTORS)
        )

    def _score(reason: str, writable: bool, domain: str) -> tuple[int, int, int]:
        # Higher is better. A writable entity is a valve channel and a
        # read-only one only reports, so writability ranks above the name.
        reason_score = {
            "valve_opening_degree": 100,
            "valve_position": 90,
            "pi_heating_demand": 80,
            "valve_generic": 60,
            "position": 50,
        }.get(reason, 0)
        writable_score = 1 if writable else 0
        domain_score = 1 if domain in preferred_domains else 0
        return (writable_score, reason_score, domain_score)

    best: ValveEntityInfo | None = None
    best_score: tuple[int, int, int] = (-1, -1, -1)
    disabled_match: str | None = None

    for entity in entity_entries:
        uid = entity.unique_id or ""
        if not _device_matches(entity) or _is_closing_degree(entity):
            continue

        # Prefer translation_key (stable, language-independent) over string matching
        reason = _classify_by_translation_key(entity)
        if reason is None:
            reason = _classify(uid, entity.entity_id or "", entity.original_name or "")
        if reason is None:
            continue
        if entity.disabled_by is not None:
            disabled_match = disabled_match or entity.entity_id
            continue
        domain = (entity.entity_id or "").split(".", 1)[0]
        writable = domain in preferred_domains and not paired_valve
        info: ValveEntityInfo = {
            "entity_id": entity.entity_id,
            "writable": writable,
            "reason": reason,
            "domain": domain,
        }

        score = _score(reason, writable, domain)
        if best is None or score > best_score:
            best = info
            best_score = score

    if best is not None:
        _LOGGER.debug(
            "better thermostat: Found %s valve helper %s for %s (reason=%s)",
            "writable" if best["writable"] else "read-only",
            best["entity_id"],
            entity_id,
            best["reason"],
        )
        return best

    if disabled_match is not None:
        _report_disabled_sibling(
            self, trv, entity_id, disabled_match, "valve position", _ENABLE_AND_RELOAD
        )
    _LOGGER.debug(
        "better thermostat: Could not find valve position entity for %s", entity_id
    )
    return None


async def find_battery_entity(
    self: BetterThermostat, entity_id: str, _visited: set[str] | None = None
) -> str | None:
    """Find the battery entity related to the given entity's device.

    Returns the `entity_id` of the battery sensor attached to the same device
    as `entity_id`, or None if none found.

    For groups, returns the battery entity with the lowest battery level
    among all group members.
    """
    entity_registry = er.async_get(self.hass)

    entity_info = entity_registry.entities.get(entity_id)

    if entity_info is None:
        return None

    device_id = entity_info.device_id

    # Groups and virtual entities have no device_id
    # Check if this is a group and resolve member batteries
    if device_id is None:
        state = self.hass.states.get(entity_id)
        if state and "entity_id" in state.attributes:
            # It's a group - find battery with lowest level among members
            return await _find_lowest_battery_in_group(
                self, state.attributes["entity_id"], _visited
            )
        return None

    for entity in entity_registry.entities.values():
        if is_sibling_entry(entity, device_id) and (
            entity.device_class == "battery"
            or entity.original_device_class == "battery"
        ):
            return entity.entity_id

    return None


async def _find_lowest_battery_in_group(
    self: BetterThermostat, member_ids: Iterable[str], visited: set[str] | None = None
) -> str | None:
    """Find the battery entity with the lowest level among group members.

    Parameters
    ----------
    self :
        BetterThermostat instance
    member_ids :
        list of entity_id strings to search
    visited :
        set of already visited entity_ids to prevent infinite recursion

    Returns
    -------
    entity_id of the battery with lowest level, or None if no batteries found
    """
    if visited is None:
        visited = set()

    lowest_battery_id = None
    lowest_battery_level = None

    for member_id in member_ids:
        # Skip already visited entities to prevent infinite recursion
        if member_id in visited:
            continue
        visited.add(member_id)

        battery_id = await find_battery_entity(self, member_id, visited)
        if battery_id is None:
            continue

        battery_state = self.hass.states.get(battery_id)
        if battery_state is None:
            continue

        try:
            level = float(battery_state.state)
        except ValueError, TypeError:
            _LOGGER.debug(
                "better_thermostat: non-numeric battery state '%s' for %s",
                battery_state.state,
                battery_id,
            )
            continue

        if lowest_battery_level is None or level < lowest_battery_level:
            lowest_battery_level = level
            lowest_battery_id = battery_id

    return lowest_battery_id


# Known translation_key values used by TRV integrations for calibration entities.
# These are stable, language-independent identifiers set by the integration.
_CALIBRATION_TRANSLATION_KEYS: set[str] = {
    "local_temperature_calibration",
    "temperature_calibration",
    "temperature_offset",
    "calibration_temperature",
    "local_temperature_offset",
    # eq3btsmart uses "offset" as translation_key for its temperature offset
    "offset",
    # Home Assistant's tuya integration names the offset of a TRV this way
    "temp_correction",
}

# Domains the calibration write path can address (number.set_value or
# select option handling).  Read-only entities such as the Zigbee2MQTT
# sensor.*_local_temperature must never be picked as calibration target.
_CALIBRATION_ENTITY_DOMAINS: set[str] = {"number", "select"}

# Unique id of a number Z-Wave JS creates for a configuration parameter:
# ``<home id>.<node id>-112-<endpoint>-<parameter>``, where 112 is the
# Configuration command class. Such a number publishes the parameter's raw
# value in whatever unit the parameter defines: the Eurotronic Spirit's
# temperature offset counts tenths of a degree Celsius and reserves -128 for
# "external sensor".
_ZWAVE_CONFIGURATION_PARAMETER: Final = re.compile(r"^\d+\.\d+-112-\d+-")

# A unit counting degrees Celsius or a decimal fraction of one: "°C",
# "0.1 °C", "0.01°C".
_CELSIUS_UNIT: Final = re.compile(r"^(?:(?P<fraction>0\.0?1)\s*)?°\s*C$")


def celsius_unit_divisor(unit: object) -> int | None:
    """Return how many counts of ``unit`` make one degree Celsius.

    Parameters
    ----------
    unit : object
        Unit of measurement an entity publishes, as Home Assistant stores
        it in the state attributes or the entity registry.

    Returns
    -------
    int or None
        1 for ``°C``, 10 for ``0.1 °C``, 100 for ``0.01 °C``, and None for
        any other unit or none at all.
    """
    if not isinstance(unit, str):
        return None
    match = _CELSIUS_UNIT.match(unit.strip())
    if match is None:
        return None
    fraction = match.group("fraction")
    if fraction is None:
        return 1
    return 10 if fraction == "0.1" else 100


def _is_unusable_zwave_configuration_parameter(entry: er.RegistryEntry) -> bool:
    """Whether ``entry`` is a Z-Wave JS configuration parameter of no known unit.

    A configuration parameter counted in degrees Celsius or a decimal
    fraction of one is read and written through that unit; any other
    parameter carries a unit an offset cannot be converted from.
    """
    return (
        entry.platform == "zwave_js"
        and bool(_ZWAVE_CONFIGURATION_PARAMETER.match(entry.unique_id))
        and celsius_unit_divisor(entry.unit_of_measurement) is None
    )


async def find_local_calibration_entity(
    self: AdapterProbeHost, entity_id: str, *, trv: Trv | None = None
) -> str | None:
    """Find the local calibration entity for the TRV.

    Uses the entity registry's ``translation_key`` and ``original_name``
    for a stable, language-independent lookup.  Falls back to the legacy
    unique_id / entity_id string matching for older integrations.
    Only writable candidates (``number`` or ``select`` entities) are
    considered, and a Z-Wave JS configuration parameter only when its unit
    counts degrees Celsius, because its raw value carries the parameter's
    own unit.

    Parameters
    ----------
    self :
            self instance of better_thermostat
    entity_id :
            entity id of the TRV to find the local calibration entity for
    trv :
            record of the TRV, which remembers the warning about a disabled
            helper so it is logged once; None where no record exists yet

    Returns
    -------
    str
            the entity_id of the local calibration entity
    None
            if no local calibration entity was found
    """
    entity_registry = er.async_get(self.hass)
    reg_entity = entity_registry.async_get(entity_id)
    if reg_entity is None:
        return None
    config_entry_id = reg_entity.config_entry_id
    if config_entry_id is None:
        return None
    entity_entries = async_entries_for_config_entry(entity_registry, config_entry_id)
    calibration_entity = None
    disabled_match: str | None = None
    candidates = [
        entity
        for entity in entity_entries
        if _shares_device(entity, reg_entity.device_id)
        and not on_other_matter_endpoint(reg_entity, entity)
        and entity.domain in _CALIBRATION_ENTITY_DOMAINS
        and not _is_unusable_zwave_configuration_parameter(entity)
    ]
    # First pass: match by translation_key (preferred, stable approach)
    for entity in candidates:
        tk = entity.translation_key
        if tk and tk in _CALIBRATION_TRANSLATION_KEYS:
            if entity.disabled_by is not None:
                disabled_match = disabled_match or entity.entity_id
                continue
            _LOGGER.debug(
                "better thermostat: Found local calibration entity %s for %s (translation_key=%s)",
                entity.entity_id,
                entity_id,
                tk,
            )
            calibration_entity = entity.entity_id
            break

    # Second pass: fallback to string matching on unique_id / entity_id / original_name.
    # Restricted to writable calibration domains: a read-only sensor sharing
    # the same substring (e.g. sensor.*_local_temperature) is never a valid
    # match, and without the restriction the winner depended on registry
    # iteration order, which is not guaranteed.
    if calibration_entity is None:
        for entity in candidates:
            descriptor = f"{entity.unique_id} {entity.entity_id} {entity.original_name or ''}".lower()
            if (
                "temperature_calibration" in descriptor
                or "temperature_offset" in descriptor
                or "temperatur_offset" in descriptor
                or "temperature_correction" in descriptor
                or "local_temperature" in descriptor
            ):
                if entity.disabled_by is not None:
                    disabled_match = disabled_match or entity.entity_id
                    continue
                _LOGGER.debug(
                    "better thermostat: Found local calibration entity %s for %s (string match)",
                    entity.entity_id,
                    entity_id,
                )
                calibration_entity = entity.entity_id
                break

    if calibration_entity is None:
        if disabled_match is not None:
            _report_disabled_sibling(
                self,
                trv,
                entity_id,
                disabled_match,
                "local calibration",
                _ENABLE_AND_RELOAD,
            )
        _LOGGER.debug(
            "better thermostat: Could not find local calibration entity for %s",
            entity_id,
        )

    return calibration_entity


async def get_trv_intigration(self: _RegistryHost, entity_id: str) -> str:
    """Get the integration of the TRV.

    Parameters
    ----------
    self :
            self instance of better_thermostat
    entity_id :
            entity id of the TRV to look up

    Returns
    -------
    str
            the integration of the TRV
    """
    entity_reg = er.async_get(self.hass)
    entry = entity_reg.async_get(entity_id)
    if entry is None:
        return "generic_thermostat"
    try:
        return entry.platform
    except AttributeError:
        return "generic_thermostat"


# The Eurotronic Comet Zigbee reports the model of its predecessor, the Spirit
# Zigbee, SPZB0001. Zigbee2MQTT tells the two apart by date codes it lists,
# which the device registry does not carry, and ZHA does not tell them apart
# at all. Every Comet on record carries an IEEE address of Nordic
# Semiconductor's block f4:ce:36, every Spirit one of 00:15:8d.
_COMET_PREDECESSOR_MODEL: Final = "SPZB0001"
_COMET_MODEL: Final = "COZB0001"
_COMET_IEEE_PREFIX: Final = "f4ce36"
_IEEE_ADDRESS: Final = re.compile(
    r"(?<![0-9a-f])(?:0x)?((?:[0-9a-f]{2}:){7}[0-9a-f]{2}|[0-9a-f]{16})(?![0-9a-f])"
)


def _zigbee_ieee(device: dr.DeviceEntry) -> str | None:
    """Return the device's IEEE address as 16 lowercase hex digits.

    ZHA registers it as the device's Zigbee connection, Zigbee2MQTT inside
    its identifier (``zigbee2mqtt_0x…``), and deCONZ at the start of its
    identifier.

    Parameters
    ----------
    device : dr.DeviceEntry
        Device registry entry to read.

    Returns
    -------
    str | None
        The address, or None when the entry names none.
    """
    candidates = [
        value for kind, value in device.connections if kind == dr.CONNECTION_ZIGBEE
    ]
    candidates += [value for _domain, value in device.identifiers]
    for candidate in candidates:
        match = _IEEE_ADDRESS.search(candidate.lower())
        if match is not None:
            return match.group(1).replace(":", "")
    return None


async def get_device_model(
    self: _DeviceModelHost, entity_id: str, *, configured_model: str | None = None
) -> str:
    """Determine the device model from the Device Registry entry.

    Priority: model_id > model (before parens) > model > config > "generic"

    A device reporting SPZB0001 from an IEEE address of the Eurotronic
    Comet's block is the Comet, and answers as COZB0001.

    Parameters
    ----------
    self :
            any object exposing ``hass`` and ``device_name``
    entity_id :
            entity id of the TRV to look up
    configured_model :
            model the caller already has configured, consulted only when the
            device registry names none; without one the answer falls through
            to ``"generic"``

    Returns
    -------
    str
            the detected model, or ``"generic"`` when nothing is known
    """
    selected: str | None = None
    source: str = "none"

    try:
        entity_reg = er.async_get(self.hass)
        entry = entity_reg.async_get(entity_id)
        dev_reg = dr.async_get(self.hass)
        device = None
        dev_id = entry.device_id if entry is not None else None
        if isinstance(dev_id, str) and dev_id:
            device = dev_reg.async_get(dev_id)
        # Selection exclusively via Device-Registry. Only a main device
        # carries a manufacturer and a model; a child device has neither.
        manufacturer, dev_model, dev_model_id = (
            (device.manufacturer, device.model, device.model_id)
            if isinstance(device, dr.DeviceEntry)
            else (None, None, None)
        )
        _LOGGER.debug(
            "better_thermostat %s: device registry -> manufacturer=%s model=%s model_id=%s name=%s identifiers=%s",
            self.device_name,
            manufacturer,
            dev_model,
            dev_model_id,
            device.name if device is not None else None,
            list(device.identifiers) if device is not None else [],
        )

        if isinstance(dev_model_id, str) and len(dev_model_id.strip()) >= 2:
            selected = dev_model_id.strip()
            source = "devreg.model_id"
        else:
            _LOGGER.debug(
                "better_thermostat %s: device.model raw='%s'",
                self.device_name,
                dev_model,
            )
            if isinstance(dev_model, str) and dev_model.strip():
                # Extract model before parentheses: "MODEL (Desc)" -> "MODEL"
                model_clean: str = re.sub(r"\s*\(.*\)\s*$", "", dev_model).strip()
                if len(model_clean) >= 2:
                    selected = model_clean
                    source = "devreg.model(before_parens)"
                elif len(dev_model.strip()) >= 2:
                    selected = dev_model.strip()
                    source = "devreg.model"
        if (
            selected == _COMET_PREDECESSOR_MODEL
            and isinstance(device, dr.DeviceEntry)
            and (_zigbee_ieee(device) or "").startswith(_COMET_IEEE_PREFIX)
        ):
            selected = _COMET_MODEL
            source = f"{source}+ieee_prefix"
    except Exception:
        # Registry access is best effort; the fallback chain below still
        # yields a model name.
        _LOGGER.debug(
            "better_thermostat %s: device registry lookup for %s failed",
            self.device_name,
            entity_id,
            exc_info=True,
        )

    # Final fallback: configured model, then generic
    if (
        not selected
        and configured_model is not None
        and len(configured_model.strip()) >= 2
    ):
        selected = configured_model.strip()
        source = "config.model"
    if not selected:
        selected = GENERIC_MODEL
        source = "default"

    _LOGGER.debug(
        "better_thermostat %s: get_device_model(%s) selected='%s' via %s",
        self.device_name,
        entity_id,
        selected,
        source,
    )
    return selected


async def async_fire_logbook_entry(
    self: BetterThermostat, key: str, default_msg: str
) -> None:
    """Fire a logbook entry safely, with fallback translations."""
    # Home Assistant assigns ``hass`` when the entity is added to a platform.
    hass_obj = self.hass
    log_msg = default_msg
    if hass_obj is not None:
        try:
            translations = await translation.async_get_translations(
                hass_obj, hass_obj.config.language, "entity", integrations=[DOMAIN]
            )
            log_msg = translations.get(
                f"component.{DOMAIN}.entity.sensor.logbook.state.{key}", default_msg
            )
        except Exception:
            _LOGGER.debug(
                "better_thermostat: logbook translation for %s unavailable",
                key,
                exc_info=True,
            )

        # The entity id follows ``hass`` during platform setup, so an entry
        # fired in between names the id the configured name will produce.
        entity_id = self.entity_id
        if not entity_id:
            entity_id = f"climate.{slugify(self.device_name)}"

        hass_obj.bus.async_fire(
            "logbook_entry",
            {
                "name": self.device_name,
                "message": log_msg,
                "entity_id": entity_id,
                "domain": DOMAIN,
            },
        )


def is_bt_climate_entity(entry: er.RegistryEntry) -> bool:
    """Return True if the registry entry is a Better Thermostat climate entity.

    The device trigger/action/condition entry points use this to filter a
    device's entities down to the one BT climate entity: it must belong to
    this integration (platform) and be a climate entity (domain).
    """
    return entry.platform == DOMAIN and entry.domain == CLIMATE_DOMAIN
