"""Config flow for Better Thermostat."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Collection, Iterable, Mapping
import copy
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
import logging
import math
from typing import Final, Literal, NotRequired, TypedDict, cast, override

from homeassistant import config_entries
from homeassistant.components.climate.const import (
    PRESET_ACTIVITY,
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_SLEEP,
    HVACMode,
)
from homeassistant.const import (
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import Optional, section
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    selector,
    translation,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.field_visibility import ConditionOperator, FieldCondition
from homeassistant.util.unit_conversion import (
    TemperatureConverter,
    TemperatureDeltaConverter,
)
import probatio as vol

from . import (
    DOMAIN,
    BetterThermostatConfigEntry,
    other_entries_controlling,
    trv_entity_ids,
)
from .adapters.base import DeviceChannels, holds_reserved_value
from .adapters.delegate import load_adapter
from .adapters.ramses_cc import is_heating_zone
from .adapters.types import TrvAdapter
from .model_fixes.model_quirks import (
    get_model_quirks_name,
    load_model_quirks,
    quirk_ignores_calibration_offset,
    quirk_writes_valve,
)
from .model_fixes.ZWA021 import (
    EXTERNAL_TEMPERATURE_OFFSET as ZWA021_EXTERNAL_TEMPERATURE_OFFSET,
)
from .utils.advanced_flags import as_bool as _as_bool
from .utils.const import (
    CONF_AIRING_TEMPERATURE_DROP,
    CONF_AVAILABILITY_GUARD,
    CONF_AVAILABILITY_GUARD_GRACE_SECONDS,
    CONF_BOOST_DURATION_MINUTES,
    CONF_CALIBRATION,
    CONF_CALIBRATION_MODE,
    CONF_CHILD_LOCK,
    CONF_CONTROL_THERMOSTAT,
    CONF_COOLER,
    CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE,
    CONF_DOOR_OFF_DELAY,
    CONF_DOOR_OFF_DELAY_AFTER,
    CONF_DOOR_SENSORS,
    CONF_FLOW_TEMPERATURE_SENSOR,
    CONF_HEAT_AUTO_SWAPPED,
    CONF_HOMEMATICIP,
    CONF_HUMIDITY_SENSOR,
    CONF_KEEP_SENSOR_SELECTION,
    CONF_MODEL,
    CONF_MPC_V2_PLANT_PRESET,
    CONF_NO_OFF_SYSTEM_MODE,
    CONF_OFF_TEMPERATURE,
    CONF_OUTDOOR_SENSOR,
    CONF_PERSON_DELAY_SECONDS,
    CONF_PERSONS,
    CONF_PREDICTIVE_DISTURBANCE,
    CONF_PRESENCE_SENSORS,
    CONF_PRESETS,
    CONF_PROTECT_OVERHEATING,
    CONF_ROOM_DELAY_SECONDS,
    CONF_SLEEP_VALVE_TOLERANCE,
    CONF_TARGET_TEMP_MAX,
    CONF_TARGET_TEMP_MIN,
    CONF_TARGET_TEMP_STEP,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CONF_TOLERANCE,
    CONF_VALVE_MAINTENANCE,
    CONF_WEATHER,
    CONF_WINDOW_OFF_DELAY,
    CONF_WINDOW_OFF_DELAY_AFTER,
    CONF_WINDOW_SENSORS,
    DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS,
    DEFAULT_CALIBRATION_MODE,
    DEFAULT_PERSON_DELAY_SECONDS,
    DEFAULT_ROOM_DELAY_SECONDS,
    NEW_ENTRY_BOOST_DURATION_MINUTES,
    SIGNAL_CONFIG_CHANGED,
    TARGET_TEMP_BOUND_AUTO,
    VALVE_CALIBRATION_MODES,
    CalibrationMode,
    CalibrationOutput,
    MpcV2PlantPreset,
)
from .utils.entity_prefill import suggested_entity
from .utils.entry_schema import StoredChoice, TrvAdvanced, target_temperature_bound
from .utils.helpers import (
    configured_calibration_mode,
    configured_calibration_output,
    device_offers_mode,
    entry_name,
    entry_settings,
    find_local_calibration_entity,
    get_device_model,
    get_trv_intigration,
    is_bt_climate_entity,
    regulates_on_bound_sensor,
    supports_single_target_temperature,
    supports_temperature_range,
)
from .utils.preset_manager import DEFAULT_ENABLED_PRESETS
from .utils.quick_setup_rules import (
    QuickRoom,
    QuickRoomSettings,
    QuickTrvSettings,
    RoomSize,
    RoomType,
    detected_calibration_output,
    room_settings,
    trv_settings,
)
from .utils.stored_values import is_json_object
from .utils.trv_facts import TrvFacts

_LOGGER = logging.getLogger(__name__)

CONFIG_WALKTHROUGH_URL = (
    "https://better-thermostat.org/setup/configuration-walkthrough/"
)


# The dropdown offers whole degrees Celsius. Bounds are stored as strings, the
# way the target temperature step is, so one reader covers both.
_TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE = {"auto": TARGET_TEMP_BOUND_AUTO} | {
    f"min_max_{degree}": f"{float(degree)}" for degree in range(41)
}
_TARGET_TEMP_MIN_MAX_VALUE_TO_SELECTOR = {
    value: key for key, value in _TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE.items()
}


def _resolve_min_max_selector_token(value: object) -> str:
    """Return the selector token for a stored bound or for a submitted token.

    Parameters
    ----------
    value :
            a stored bound such as ``"25.0"`` or a selector token such as
            ``"min_max_25"``

    Returns
    -------
    str
            the matching selector token, or ``"auto"`` when nothing matches
    """
    key = str(value)
    if key in _TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE:
        return key
    return _TARGET_TEMP_MIN_MAX_VALUE_TO_SELECTOR.get(key, "auto")


TEMP_MIN_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        # Stable selector tokens keep labels translatable without changing stored values.
        options=list(_TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE),
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="target_temp_min",
    )
)

TEMP_MAX_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        # Stable selector tokens keep labels translatable without changing stored values.
        options=list(_TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE),
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="target_temp_max",
    )
)

_TARGET_TEMP_STEP_SELECTOR_TO_VALUE = {
    "auto_legacy": "0.0",
    "auto": "",
    "step_0_1": "0.1",
    "step_0_2": "0.2",
    "step_0_25": "0.25",
    "step_0_5": "0.5",
    "step_1_0": "1.0",
}
_TARGET_TEMP_STEP_VALUE_TO_SELECTOR = {
    value: key for key, value in _TARGET_TEMP_STEP_SELECTOR_TO_VALUE.items()
}

TEMP_STEP_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        # Stable selector tokens keep labels translatable without changing stored values.
        options=list(_TARGET_TEMP_STEP_SELECTOR_TO_VALUE),
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="target_temp_step",
    )
)


_CALIBRATION_MODE_CHOICES: tuple[CalibrationMode, ...] = (
    CalibrationMode.HEATING_POWER_CALIBRATION,
    CalibrationMode.DEFAULT,
    CalibrationMode.MPC_CALIBRATION,
    CalibrationMode.MPC_V2_CALIBRATION,
    CalibrationMode.AGGRESSIVE_CALIBRATION,
    CalibrationMode.TPI_CALIBRATION,
    CalibrationMode.PID_CALIBRATION,
    CalibrationMode.NO_CALIBRATION,
)

CALIBRATION_MODE_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=list(_CALIBRATION_MODE_CHOICES),
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="calibration_mode",
    )
)


_MPC_V2_PLANT_PRESET_CHOICES: tuple[MpcV2PlantPreset, ...] = (
    MpcV2PlantPreset.AUTO,
    MpcV2PlantPreset.SMALL_ROOM,
    MpcV2PlantPreset.MEDIUM_ROOM,
    MpcV2PlantPreset.LARGE_ROOM,
)


MPC_V2_PLANT_PRESET_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=list(_MPC_V2_PLANT_PRESET_CHOICES),
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="mpc_v2_plant_preset",
    )
)


class SetupMode(StrEnum):
    """How the config flow builds a new entry, named after the step it runs."""

    QUICK = "quick"
    FULL = "full"


QUICK_ROOM_TYPE_FIELD: Final = "room_type"
QUICK_ROOM_SIZE_FIELD: Final = "room_size"
QUICK_SENSORS_SECTION: Final = "sensors"

ROOM_TYPE_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[room_type.value for room_type in RoomType],
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="room_type",
    )
)

ROOM_SIZE_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[room_size.value for room_size in RoomSize],
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="room_size",
    )
)


PRESET_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[
            PRESET_ECO,
            PRESET_AWAY,
            PRESET_BOOST,
            PRESET_COMFORT,
            PRESET_HOME,
            PRESET_SLEEP,
            PRESET_ACTIVITY,
        ],
        mode=selector.SelectSelectorMode.DROPDOWN,
        multiple=True,
        translation_key="presets",
    )
)


# The outdoor threshold is entered and stored in the system unit, so the
# suggestion is this temperature expressed in that unit.
_OFF_TEMPERATURE_DEFAULT_CELSIUS = 20

_UserFieldDefaults = TypedDict(  # noqa: UP013
    "_UserFieldDefaults",
    {
        "tolerance": float,
        "target_temp_min": str,
        "target_temp_max": str,
        "target_temp_step": str,
    },
)

_USER_FIELD_DEFAULTS: Final[_UserFieldDefaults] = {
    CONF_TOLERANCE: 0.0,
    CONF_TARGET_TEMP_MIN: TARGET_TEMP_BOUND_AUTO,
    CONF_TARGET_TEMP_MAX: TARGET_TEMP_BOUND_AUTO,
    CONF_TARGET_TEMP_STEP: "0.0",
}

# Whether the user step builds a new entry or edits the options of one.
type _FlowMode = Literal["create", "update"]

# The error the confirm step shows when the advanced step hands one on.
type _ConfirmError = Literal["no_off_mode"]

# The user step's settings as the flow normalises a submission. The
# thermostats are entity ids here; the stored entry holds a bundle per
# thermostat in their place. A delay or the preset list the submission does
# not carry is left out, and the stored value stands. The keys are spelled
# as strings for the reason ``utils/entry_schema.py`` gives.
_UserDraft = TypedDict(  # noqa: UP013
    "_UserDraft",
    {
        "name": str,
        "thermostat": list[str],
        "cooler": str | None,
        "control_thermostat": str | None,
        "temperature_sensor": str | None,
        "window_sensors": str | None,
        "door_sensors": str | None,
        "humidity_sensor": str | None,
        "outdoor_sensor": str | None,
        "flow_temperature_sensor": str | None,
        "weather": str | None,
        "availability_guard": str | None,
        "availability_guard_grace_seconds": NotRequired[int],
        "persons": list[str],
        "presence_sensors": list[str],
        "person_delay_seconds": NotRequired[int],
        "room_delay_seconds": NotRequired[int],
        "window_off_delay": NotRequired[int],
        "window_off_delay_after": NotRequired[int],
        "door_off_delay": NotRequired[int],
        "door_off_delay_after": NotRequired[int],
        "off_temperature": int,
        "presets": NotRequired[list[str] | None],
        "tolerance": float,
        "target_temp_min": str,
        "target_temp_max": str,
        "target_temp_step": str,
        "distribute_valve_by_trv_temperature": bool,
    },
)

# One thermostat's advanced options as the flow normalises a submission. The
# choices are kept as submitted; the plant preset and the flow temperature are
# left out when the submission does not carry them. The flow temperature is in
# the system unit.
_AdvancedDraft = TypedDict(  # noqa: UP013
    "_AdvancedDraft",
    {
        "calibration": StoredChoice,
        "calibration_mode": StoredChoice,
        "mpc_v2_plant_preset": NotRequired[StoredChoice],
        "protect_overheating": bool,
        "no_off_system_mode": bool,
        "heat_auto_swapped": bool,
        "valve_maintenance": bool,
        "child_lock": bool,
        "homematicip": bool,
        "keep_sensor_selection": bool,
        "predictive_disturbance": bool,
    },
)


@dataclass(slots=True)
class _TrvDraft:
    """One thermostat while a flow configures it.

    ``stored`` is the thermostat the way the entry stores it: for one the
    entry already has, a copy of its stored mapping with every key it carries,
    known or not, in the stored order. Its ``adapter`` slot is always stored
    as ``None``; the loaded module lives in ``adapter`` for as long as the
    flow runs. ``advanced`` is what the thermostat's advanced step submitted,
    and replaces the stored advanced options once it is set.
    """

    entity_id: str
    integration: str | None
    adapter: TrvAdapter | None
    stored: dict[str, object]
    advanced: _AdvancedDraft | None = None

    def stored_advanced(self) -> Mapping[str, object] | None:
        """Return the advanced options the entry holds for this thermostat."""
        advanced = self.stored.get("advanced")
        return advanced if is_json_object(advanced) else None

    def to_stored(self) -> dict[str, object]:
        """Return the thermostat in the shape the entry stores."""
        stored = dict(self.stored)
        stored["adapter"] = None
        if self.advanced is not None:
            stored["advanced"] = _stored_advanced(self.advanced)
        return stored


@dataclass(frozen=True, slots=True)
class _AdvancedContext:
    """What the advanced step of one thermostat offers and defaults to."""

    entity_id: str
    channels: DeviceChannels
    default_calibration: CalibrationOutput
    homematic: bool
    has_auto: bool
    default_calibration_mode: CalibrationMode = DEFAULT_CALIBRATION_MODE
    valve_only: bool = False
    bound_sensor: bool = False


async def _offset_selects_external_temperature(
    flow: ConfigFlow | OptionsFlowHandler, trv: _TrvDraft
) -> bool:
    """Tell whether a Z-Wave Spirit/ZWA021 offset holds its external-sensor value."""
    if trv.integration != "zwave_js":
        return False
    stored_model = trv.stored.get("model")
    model = await get_device_model(
        flow,
        trv.entity_id,
        configured_model=stored_model if isinstance(stored_model, str) else None,
    )
    if get_model_quirks_name(model) != "ZWA021":
        return False
    offset_entity = await find_local_calibration_entity(flow, trv.entity_id)
    state = flow.hass.states.get(offset_entity) if offset_entity else None
    return state is not None and holds_reserved_value(
        state, ZWA021_EXTERNAL_TEMPERATURE_OFFSET
    )


def _bound_sensor_errors(
    context: _AdvancedContext, advanced: _AdvancedDraft
) -> dict[str, str]:
    """Reject a calibration for a TRV that regulates on a bound sensor.

    Such a TRV controls the room on the sensor bound to it. A calibration
    mode would compute a second control loop on top of it, so only no
    calibration is accepted.
    """
    if (
        context.bound_sensor
        and configured_calibration_mode(advanced) is not CalibrationMode.NO_CALIBRATION
    ):
        return {CONF_CALIBRATION_MODE: "bound_sensor_calibration_mode"}
    return {}


def _valve_only_errors(
    context: _AdvancedContext, advanced: _AdvancedDraft
) -> dict[str, str]:
    """Reject controllers that cannot drive a device's sole actuator."""
    if (
        context.valve_only
        and configured_calibration_output(advanced)
        == CalibrationOutput.DIRECT_VALVE_BASED
        and configured_calibration_mode(advanced) not in VALVE_CALIBRATION_MODES
    ):
        return {CONF_CALIBRATION_MODE: "valve_only_calibration_mode"}
    return {}


def _int_or(value: object, fallback: int) -> int:
    """Return ``int(value)``, or ``fallback`` when ``int()`` refuses the value."""
    if not isinstance(value, int | float | str):
        return fallback
    try:
        return int(value)
    except ValueError:
        return fallback


def _float_or(value: object, fallback: float) -> float:
    """Return ``float(value)``, or ``fallback`` when ``float()`` refuses it."""
    if not isinstance(value, int | float | str):
        return fallback
    try:
        return float(value)
    except ValueError:
        return fallback


def _submitted_choice(value: object, fallback: StoredChoice) -> StoredChoice:
    """Return a submitted choice, or ``fallback`` when it is not a scalar."""
    if value is None or isinstance(value, str | int | float):
        return value
    return fallback


def _entity_or_none(value: object) -> str | None:
    """Return a submitted entity id, with an emptied selector read as none."""
    return value if isinstance(value, str) and value else None


def _merge_presence_source(
    merged: dict[str, object],
    *,
    source: tuple[str, list[str]],
    delay: tuple[str, int | None],
) -> None:
    """Write one field of the presence sources and its delay into ``merged``.

    Without an entity the field leaves no key behind. A delay counts only next
    to its field, so without an entity a stored delay stays as it is and none
    is added.
    """
    source_key, entity_ids = source
    delay_key, delay_seconds = delay
    if not entity_ids:
        merged.pop(source_key, None)
        return
    merged[source_key] = entity_ids
    if delay_seconds is not None:
        merged[delay_key] = delay_seconds


def _merged_settings(
    base: Mapping[str, object], draft: _UserDraft
) -> dict[str, object]:
    """Return ``base`` with the user step's settings written over it.

    The keys ``base`` holds keep their place and the others follow in the
    order the user step lists them, so a key ``draft`` leaves out keeps its
    stored value.
    """
    merged = copy.deepcopy(dict(base))
    merged[CONF_NAME] = draft[CONF_NAME]
    merged[CONF_THERMOSTAT] = list(draft[CONF_THERMOSTAT])
    merged[CONF_COOLER] = draft[CONF_COOLER]
    merged[CONF_CONTROL_THERMOSTAT] = draft[CONF_CONTROL_THERMOSTAT]
    merged[CONF_TEMPERATURE_SENSOR] = draft[CONF_TEMPERATURE_SENSOR]
    merged[CONF_WINDOW_SENSORS] = draft[CONF_WINDOW_SENSORS]
    merged[CONF_DOOR_SENSORS] = draft[CONF_DOOR_SENSORS]
    merged[CONF_HUMIDITY_SENSOR] = draft[CONF_HUMIDITY_SENSOR]
    merged[CONF_OUTDOOR_SENSOR] = draft[CONF_OUTDOOR_SENSOR]
    merged[CONF_FLOW_TEMPERATURE_SENSOR] = draft[CONF_FLOW_TEMPERATURE_SENSOR]
    merged[CONF_WEATHER] = draft[CONF_WEATHER]
    merged[CONF_AVAILABILITY_GUARD] = draft[CONF_AVAILABILITY_GUARD]
    if CONF_AVAILABILITY_GUARD_GRACE_SECONDS in draft:
        merged[CONF_AVAILABILITY_GUARD_GRACE_SECONDS] = draft[
            CONF_AVAILABILITY_GUARD_GRACE_SECONDS
        ]
    _merge_presence_source(
        merged,
        source=(CONF_PERSONS, draft[CONF_PERSONS]),
        delay=(CONF_PERSON_DELAY_SECONDS, draft.get(CONF_PERSON_DELAY_SECONDS)),
    )
    _merge_presence_source(
        merged,
        source=(CONF_PRESENCE_SENSORS, draft[CONF_PRESENCE_SENSORS]),
        delay=(CONF_ROOM_DELAY_SECONDS, draft.get(CONF_ROOM_DELAY_SECONDS)),
    )
    if CONF_WINDOW_OFF_DELAY in draft:
        merged[CONF_WINDOW_OFF_DELAY] = draft[CONF_WINDOW_OFF_DELAY]
    if CONF_WINDOW_OFF_DELAY_AFTER in draft:
        merged[CONF_WINDOW_OFF_DELAY_AFTER] = draft[CONF_WINDOW_OFF_DELAY_AFTER]
    if CONF_DOOR_OFF_DELAY in draft:
        merged[CONF_DOOR_OFF_DELAY] = draft[CONF_DOOR_OFF_DELAY]
    if CONF_DOOR_OFF_DELAY_AFTER in draft:
        merged[CONF_DOOR_OFF_DELAY_AFTER] = draft[CONF_DOOR_OFF_DELAY_AFTER]
    merged[CONF_OFF_TEMPERATURE] = draft[CONF_OFF_TEMPERATURE]
    if CONF_PRESETS in draft:
        merged[CONF_PRESETS] = draft[CONF_PRESETS]
    merged[CONF_TOLERANCE] = draft[CONF_TOLERANCE]
    merged[CONF_TARGET_TEMP_MIN] = draft[CONF_TARGET_TEMP_MIN]
    merged[CONF_TARGET_TEMP_MAX] = draft[CONF_TARGET_TEMP_MAX]
    merged[CONF_TARGET_TEMP_STEP] = draft[CONF_TARGET_TEMP_STEP]
    merged[CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE] = draft[
        CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE
    ]
    return merged


def _stored_advanced(draft: _AdvancedDraft) -> TrvAdvanced:
    """Return one thermostat's advanced options in the shape the entry stores."""
    stored: TrvAdvanced = {
        CONF_CALIBRATION: draft[CONF_CALIBRATION],
        CONF_CALIBRATION_MODE: draft[CONF_CALIBRATION_MODE],
    }
    if CONF_MPC_V2_PLANT_PRESET in draft:
        stored[CONF_MPC_V2_PLANT_PRESET] = draft[CONF_MPC_V2_PLANT_PRESET]
    stored[CONF_PROTECT_OVERHEATING] = draft[CONF_PROTECT_OVERHEATING]
    stored[CONF_NO_OFF_SYSTEM_MODE] = draft[CONF_NO_OFF_SYSTEM_MODE]
    stored[CONF_HEAT_AUTO_SWAPPED] = draft[CONF_HEAT_AUTO_SWAPPED]
    stored[CONF_VALVE_MAINTENANCE] = draft[CONF_VALVE_MAINTENANCE]
    stored[CONF_CHILD_LOCK] = draft[CONF_CHILD_LOCK]
    stored[CONF_HOMEMATICIP] = draft[CONF_HOMEMATICIP]
    stored[CONF_KEEP_SENSOR_SELECTION] = draft[CONF_KEEP_SENSOR_SELECTION]
    stored[CONF_PREDICTIVE_DISTURBANCE] = draft[CONF_PREDICTIVE_DISTURBANCE]
    return stored


def _advanced_draft(settings: QuickTrvSettings) -> _AdvancedDraft:
    """Return the quick setup's settings of one TRV as the advanced step's draft."""
    return {
        CONF_CALIBRATION: settings.calibration_output.value,
        CONF_CALIBRATION_MODE: settings.calibration_mode.value,
        CONF_MPC_V2_PLANT_PRESET: settings.mpc_v2_plant_preset.value,
        CONF_PROTECT_OVERHEATING: settings.protect_overheating,
        CONF_NO_OFF_SYSTEM_MODE: settings.no_off_system_mode,
        CONF_HEAT_AUTO_SWAPPED: settings.heat_auto_swapped,
        CONF_VALVE_MAINTENANCE: settings.valve_maintenance,
        CONF_CHILD_LOCK: settings.child_lock,
        CONF_HOMEMATICIP: settings.homematicip,
        CONF_KEEP_SENSOR_SELECTION: settings.keep_sensor_selection,
        CONF_PREDICTIVE_DISTURBANCE: False,
    }


def _stored_settings(
    settings: Mapping[str, object], thermostats: Iterable[_TrvDraft]
) -> dict[str, object]:
    """Return the settings a flow writes, with each thermostat as stored."""
    stored = dict(settings)
    stored[CONF_THERMOSTAT] = [trv.to_stored() for trv in thermostats]
    return stored


def _whole_degrees_in(system_unit: str, celsius: int) -> int:
    """Return an absolute temperature in the system unit, in whole degrees."""
    if system_unit == UnitOfTemperature.FAHRENHEIT:
        return round(
            TemperatureConverter.convert(
                celsius, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT
            )
        )
    return celsius


def _interval_in(system_unit: str, celsius: float) -> float:
    """Return a temperature interval in the system unit, in two decimals."""
    if system_unit == UnitOfTemperature.FAHRENHEIT:
        return round(
            TemperatureDeltaConverter.convert(
                celsius, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT
            ),
            2,
        )
    return celsius


def _off_temperature_default(system_unit: str) -> int:
    """Return the suggested outdoor threshold in the system unit, in whole degrees."""
    return _whole_degrees_in(system_unit, _OFF_TEMPERATURE_DEFAULT_CELSIUS)


async def _quirk_valve_support(
    flow: ConfigFlow | OptionsFlowHandler,
    entity_id: str,
    configured_model: str | None = None,
) -> bool:
    """Answer whether this TRV's model quirk drives its valve.

    The model comes from the device registry and its quirk is loaded the way
    the running thermostat loads it, so the calibration strategies the flow
    offers are the ones the write path can carry out.

    Parameters
    ----------
    flow : ConfigFlow | OptionsFlowHandler
        The flow the probe runs in, supplying Home Assistant access and the
        instance name the model lookup logs against.
    entity_id : str
        Entity ID of the TRV to probe.
    configured_model : str | None
        Model stored for the TRV, which the lookup falls back to when the
        device registry has none, as it does for the running thermostat.

    Returns
    -------
    bool
        True when the TRV's model has a quirk of its own that writes the
        valve, False when it has none and when the model cannot be read.
    """
    try:
        model = await get_device_model(
            flow, entity_id, configured_model=configured_model
        )
        quirks = await load_model_quirks(flow, model, entity_id)
    except RuntimeError, ValueError, TypeError, AttributeError, ImportError:
        _LOGGER.debug("model quirk probe failed", exc_info=True)
        return False
    return quirk_writes_valve(quirks)


async def _quirk_ignores_offset(
    flow: ConfigFlow | OptionsFlowHandler,
    entity_id: str,
    configured_model: str | None = None,
) -> bool:
    """Answer whether this TRV's model quirk declares its offset ignored.

    The quirk is probed the way ``_quirk_valve_support`` probes it.

    Parameters
    ----------
    flow : ConfigFlow | OptionsFlowHandler
        The flow the probe runs in, supplying Home Assistant access and the
        instance name the model lookup logs against.
    entity_id : str
        Entity ID of the TRV to probe.
    configured_model : str | None
        Model stored for the TRV, which the lookup falls back to when the
        device registry has none.

    Returns
    -------
    bool
        True when the TRV's model has a quirk of its own declaring that the
        device ignores its calibration offset, False when it has none and
        when the model cannot be read.
    """
    try:
        model = await get_device_model(
            flow, entity_id, configured_model=configured_model
        )
        quirks = await load_model_quirks(flow, model, entity_id)
    except RuntimeError, ValueError, TypeError, AttributeError, ImportError:
        _LOGGER.debug("model quirk probe failed", exc_info=True)
        return False
    return quirk_ignores_calibration_offset(quirks, flow, entity_id)


async def _load_adapter_info(
    flow: ConfigFlow | OptionsFlowHandler,
    integration: str | None,
    entity_id: str | None,
    *,
    existing_adapter: TrvAdapter | None = None,
    configured_model: str | None = None,
) -> tuple[TrvAdapter | None, DeviceChannels]:
    adapter = existing_adapter
    channels = DeviceChannels()

    if integration and entity_id:
        if adapter is None:
            try:
                adapter = await load_adapter(flow, integration, entity_id)
            except RuntimeError, ValueError, TypeError:
                _LOGGER.debug("load_adapter failed", exc_info=True)

        if adapter is not None:
            try:
                channels = await adapter.get_info(flow, entity_id)
            except RuntimeError, ValueError, TypeError, AttributeError:
                _LOGGER.debug("adapter get_info failed", exc_info=True)

    # A model quirk owns the valve of the devices it covers, whichever adapter
    # serves the ecosystem they are paired through, so the adapter's answer is
    # not the whole of the valve surface.
    if (
        entity_id
        and not channels.valve_write
        and await _quirk_valve_support(flow, entity_id, configured_model)
    ):
        channels = replace(channels, valve_write=True)

    # An offset entity the device ignores is no channel to calibrate through,
    # so the offset calibration is neither offered nor the default.
    if (
        entity_id
        and channels.offset_write
        and await _quirk_ignores_offset(flow, entity_id, configured_model)
    ):
        channels = replace(channels, offset_write=False)

    return adapter, channels


def _trv_supports_auto(
    flow: config_entries.ConfigFlow | config_entries.OptionsFlow, entity_id: str | None
) -> bool:
    if not entity_id:
        return False
    trv_state = flow.hass.states.get(entity_id)
    if not trv_state:
        return False
    hvac_modes = trv_state.attributes.get("hvac_modes") or []
    return device_offers_mode(hvac_modes, HVACMode.AUTO)


def _without_balance_mode(source: Mapping[str, object]) -> dict[str, object]:
    """Return ``source`` with its ``balance_mode`` read as a calibration mode.

    An older entry can carry the ``balance_mode`` that ``calibration_mode``
    replaced. ``pid`` reads as the PID calibration mode; ``heuristic`` and
    ``none`` leave the calibration mode as chosen, or on the default when
    none is. ``source`` itself is left as it is.
    """
    view = dict(source)
    balance_mode = view.get("balance_mode")
    if balance_mode == "pid":
        view[CONF_CALIBRATION_MODE] = CalibrationMode.PID_CALIBRATION.value
        view.pop("balance_mode", None)
    elif balance_mode in ("heuristic", "none"):
        if CONF_CALIBRATION_MODE not in view:
            view[CONF_CALIBRATION_MODE] = DEFAULT_CALIBRATION_MODE.value
        view.pop("balance_mode", None)
    return view


def _build_advanced_fields(
    *,
    sources: Iterable[Mapping[str, object] | None],
    default_calibration: CalibrationOutput,
    default_calibration_mode: CalibrationMode = DEFAULT_CALIBRATION_MODE,
    homematic: bool,
    has_auto: bool,
    channels: DeviceChannels | None = None,
    system_unit: str,
    bound_sensor: bool = False,
    ramses: bool = False,
) -> OrderedDict[vol.Marker, object]:
    views = [_without_balance_mode(source) for source in sources if source is not None]

    def get_value(key: str, fallback: object) -> object:
        """Get value from first source dict that contains the key."""
        for view in views:
            if key in view:
                return view[key]
        return fallback

    def get_bool(key: str, fallback: bool) -> bool:
        """Get boolean value from sources, converting string representations."""
        return _as_bool(get_value(key, fallback), fallback)

    def get_choice(key: str, choices: Collection[str], fallback: str) -> str:
        """Get a value the selector offers, or ``fallback`` for any other.

        A stored value the selector does not offer, such as an output the
        thermostat no longer supports or a mode that is not a string, would
        be refused when the user submits the form unchanged.
        """
        value = get_value(key, fallback)
        return value if isinstance(value, str) and value in choices else fallback

    channels = channels or DeviceChannels()
    options = []
    if channels.valve_write:
        options.append(CalibrationOutput.DIRECT_VALVE_BASED)

    options.append(CalibrationOutput.TARGET_TEMP_BASED)

    if channels.offset_write:
        options.append(CalibrationOutput.LOCAL_BASED)

    calib_default = get_choice(CONF_CALIBRATION, options, default_calibration)

    calib_selector = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key="calibration_output",
        )
    )
    ordered: OrderedDict[vol.Marker, object] = OrderedDict()

    # 1) Calibration + protection flags
    ordered[vol.Required(CONF_CALIBRATION, default=calib_default)] = calib_selector
    # A TRV that regulates on a bound sensor accepts no calibration only.
    calibration_mode_default = (
        CalibrationMode.NO_CALIBRATION.value
        if bound_sensor
        else get_choice(
            CONF_CALIBRATION_MODE, _CALIBRATION_MODE_CHOICES, default_calibration_mode
        )
    )
    ordered[vol.Required(CONF_CALIBRATION_MODE, default=calibration_mode_default)] = (
        CALIBRATION_MODE_SELECTOR
    )

    ordered[
        Optional(
            CONF_MPC_V2_PLANT_PRESET,
            visible={
                "field": CONF_CALIBRATION_MODE,
                "value": CalibrationMode.MPC_V2_CALIBRATION.value,
            },
            default=get_choice(
                CONF_MPC_V2_PLANT_PRESET,
                _MPC_V2_PLANT_PRESET_CHOICES,
                MpcV2PlantPreset.AUTO,
            ),
        )
    ] = MPC_V2_PLANT_PRESET_SELECTOR

    ordered[
        vol.Optional(
            CONF_PROTECT_OVERHEATING, default=get_bool(CONF_PROTECT_OVERHEATING, True)
        )
    ] = bool
    if not ramses:
        ordered[
            vol.Optional(
                CONF_NO_OFF_SYSTEM_MODE,
                default=get_bool(CONF_NO_OFF_SYSTEM_MODE, False),
            )
        ] = bool
        ordered[
            vol.Optional(
                CONF_HEAT_AUTO_SWAPPED, default=get_bool(CONF_HEAT_AUTO_SWAPPED, False)
            )
        ] = bool
    ordered[
        vol.Optional(
            CONF_VALVE_MAINTENANCE, default=get_bool(CONF_VALVE_MAINTENANCE, False)
        )
    ] = bool
    ordered[vol.Optional(CONF_CHILD_LOCK, default=get_bool(CONF_CHILD_LOCK, False))] = (
        bool
    )
    ordered[
        vol.Optional(CONF_HOMEMATICIP, default=get_bool(CONF_HOMEMATICIP, homematic))
    ] = bool
    ordered[
        vol.Optional(
            CONF_KEEP_SENSOR_SELECTION,
            default=get_bool(CONF_KEEP_SENSOR_SELECTION, False),
        )
    ] = bool
    ordered[
        vol.Optional(
            CONF_PREDICTIVE_DISTURBANCE,
            default=get_bool(CONF_PREDICTIVE_DISTURBANCE, False),
        )
    ] = bool

    return ordered


def _normalize_advanced_submission(
    data: Mapping[str, object],
    *,
    default_calibration: CalibrationOutput,
    default_calibration_mode: CalibrationMode = DEFAULT_CALIBRATION_MODE,
    homematic: bool,
    ramses: bool = False,
    has_auto: bool,
    stored: Mapping[str, object] | None = None,
) -> _AdvancedDraft:
    """Return the advanced step's settings from a submission.

    The room size is hidden, and so not submitted, unless the calibration mode
    is MPC v2. The room size in ``stored`` is kept then, ``auto`` when it holds
    none the step offers, so it is still there when the thermostat returns to
    MPC v2.
    """
    normalized: _AdvancedDraft = {
        CONF_CALIBRATION: _submitted_choice(
            data.get(CONF_CALIBRATION, default_calibration), default_calibration
        ),
        CONF_CALIBRATION_MODE: _submitted_choice(
            data.get(CONF_CALIBRATION_MODE, default_calibration_mode),
            default_calibration_mode,
        ),
        CONF_PROTECT_OVERHEATING: _as_bool(data.get(CONF_PROTECT_OVERHEATING), False),
        CONF_NO_OFF_SYSTEM_MODE: (
            False if ramses else _as_bool(data.get(CONF_NO_OFF_SYSTEM_MODE), False)
        ),
        CONF_HEAT_AUTO_SWAPPED: (
            False if ramses else _as_bool(data.get(CONF_HEAT_AUTO_SWAPPED), False)
        ),
        CONF_VALVE_MAINTENANCE: _as_bool(data.get(CONF_VALVE_MAINTENANCE), False),
        CONF_CHILD_LOCK: _as_bool(data.get(CONF_CHILD_LOCK), False),
        CONF_HOMEMATICIP: _as_bool(data.get(CONF_HOMEMATICIP), homematic),
        CONF_KEEP_SENSOR_SELECTION: _as_bool(
            data.get(CONF_KEEP_SENSOR_SELECTION), False
        ),
        CONF_PREDICTIVE_DISTURBANCE: _as_bool(
            data.get(CONF_PREDICTIVE_DISTURBANCE), False
        ),
    }
    if CONF_MPC_V2_PLANT_PRESET in data:
        normalized[CONF_MPC_V2_PLANT_PRESET] = _submitted_choice(
            data[CONF_MPC_V2_PLANT_PRESET], MpcV2PlantPreset.AUTO
        )
    elif stored is not None:
        preset = stored.get(CONF_MPC_V2_PLANT_PRESET)
        normalized[CONF_MPC_V2_PLANT_PRESET] = (
            str(preset)
            if preset in _MPC_V2_PLANT_PRESET_CHOICES
            else MpcV2PlantPreset.AUTO.value
        )

    _LOGGER.debug("Normalized advanced submission: %s", normalized)

    return normalized


def _mapping_seconds(duration: Mapping[str, object]) -> int | None:
    """Return a duration mapping in seconds, or ``None`` if it is not usable.

    A mapping whose parts do not read as numbers has no duration, and a
    negative one is none.
    """
    try:
        seconds = cv.time_period_dict(duration).total_seconds()
    except vol.Invalid, TypeError, ValueError, OverflowError:
        return None
    return int(seconds) if seconds >= 0 else None


def _duration_dict_to_seconds(duration: object) -> int:
    if duration is None:
        return 0
    if isinstance(duration, (int, float)):
        try:
            return max(int(duration), 0)
        except OverflowError, ValueError:
            return 0
    if is_json_object(duration):
        return _mapping_seconds(duration) or 0
    return 0


def _duration_replacement(stored: object, fallback: int) -> int | None:
    """Return the seconds to store in place of a duration the setup cannot use.

    ``None`` means ``stored`` can stay as it is: it is empty, or it reads as a
    finite number that is not negative. A readable duration mapping is
    converted, and anything else becomes ``fallback``.
    """
    if stored is None or stored == "":
        return None
    if is_json_object(stored):
        seconds = _mapping_seconds(stored)
        return fallback if seconds is None else seconds
    return None if 0 <= _float_or(stored, -1.0) < math.inf else fallback


def _seconds_to_duration_dict(value: object) -> dict[str, int]:
    """Return stored seconds as the duration selector's mapping.

    Numbers read as the setup reads them, in any notation ``float()`` takes.
    One that is not finite or negative is shown as no duration.
    """
    seconds_stored = _float_or(value or 0, 0.0)
    total = max(int(seconds_stored), 0) if math.isfinite(seconds_stored) else 0
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return {"hours": hours, "minutes": minutes, "seconds": seconds}


_ROOM_SENSOR_DOMAINS: Final = ["sensor", "number", "input_number"]
_OUTDOOR_SENSOR_DOMAINS: Final = ["sensor", "input_number", "number"]
_PERSON_DOMAINS: Final = ["person", "device_tracker", "input_boolean"]
_CONTACT_SENSOR_DOMAINS: Final = ["group", "sensor", "input_boolean", "binary_sensor"]
_NEW_ENTRY_PRESETS: Final = (PRESET_ECO,)
_NO_VALUE: Final = "–"

type _DurationKey = Literal[
    "window_off_delay",
    "window_off_delay_after",
    "door_off_delay",
    "door_off_delay_after",
    "availability_guard_grace_seconds",
    "person_delay_seconds",
    "room_delay_seconds",
]
# What the setup runs on, in seconds, when the stored duration is unusable.
_DURATION_FALLBACKS: Final[tuple[tuple[_DurationKey, int], ...]] = (
    (CONF_WINDOW_OFF_DELAY, 0),
    (CONF_WINDOW_OFF_DELAY_AFTER, 0),
    (CONF_DOOR_OFF_DELAY, 0),
    (CONF_DOOR_OFF_DELAY_AFTER, 0),
    (CONF_AVAILABILITY_GUARD_GRACE_SECONDS, DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS),
    (CONF_PERSON_DELAY_SECONDS, DEFAULT_PERSON_DELAY_SECONDS),
    (CONF_ROOM_DELAY_SECONDS, DEFAULT_ROOM_DELAY_SECONDS),
)


def _entity_selector(
    *,
    domain: str | list[str],
    device_class: str | None = None,
    multiple: bool = False,
    exclude_entities: list[str] | None = None,
) -> selector.EntitySelector:
    """Return an entity selector for ``domain``, narrowed as the arguments ask."""
    selector_config = selector.EntitySelectorConfig(domain=domain, multiple=multiple)
    if device_class is not None:
        selector_config["device_class"] = device_class
    if exclude_entities:
        selector_config["exclude_entities"] = exclude_entities
    return selector.EntitySelector(selector_config)


def _shown_with(key: str | None) -> FieldCondition | None:
    """Return the condition that shows a field while ``key`` is filled in."""
    if key is None:
        return None
    return {"field": key, "operator": ConditionOperator.EXISTS}


def _build_user_fields(
    *,
    mode: _FlowMode,
    current: Mapping[str, object],
    user_input: Mapping[str, object] | None = None,
    system_unit: str,
    excluded_climates: Iterable[str] = (),
) -> OrderedDict[vol.Marker, object]:
    user_input = user_input or {}
    excluded_climate_ids = list(excluded_climates)
    is_create = mode == "create"
    fields: OrderedDict[vol.Marker, object] = OrderedDict()

    def resolve(key: str, fallback: object = None) -> object:
        """Resolve field value from user input, current config, or defaults."""
        if key in user_input:
            return user_input[key]
        if key in current and current[key] is not None:
            return current[key]
        return fallback

    def add_field(
        key: str,
        field_type: object,
        *,
        required: bool = False,
        default: object = None,
        shown_with: str | None = None,
    ) -> None:
        """Add a field to the form schema with appropriate validation.

        A field with ``shown_with`` is shown while the field of that key is
        filled in.
        """
        description = None
        use_default = default is not None

        if isinstance(field_type, selector.EntitySelector):
            if default not in (None, [], ""):
                description = {"suggested_value": default}
            use_default = False

        # Only entity selectors are required, and they carry their default as
        # a suggested value, never as a schema default.
        if required:
            fields[
                vol.Required(key, description=description)
                if description
                else vol.Required(key)
            ] = field_type
        elif use_default:
            fields[Optional(key, default=default, visible=_shown_with(shown_with))] = (
                field_type
            )
        else:
            fields[
                (
                    Optional(
                        key, description=description, visible=_shown_with(shown_with)
                    )
                    if description
                    else Optional(key, visible=_shown_with(shown_with))
                )
            ] = field_type

    def add_entity_selector(
        key: str,
        *,
        domain: str | list[str],
        device_class: str | None = None,
        multiple: bool = False,
        required: bool = False,
        exclude_entities: list[str] | None = None,
    ) -> None:
        """Add an entity selector field with domain and device class filtering."""
        default = resolve(key)
        if key == CONF_THERMOSTAT and isinstance(default, list):
            # The stored entry holds a bundle per thermostat, while a form
            # rebuilt after a validation error carries the plain entity ids the
            # user submitted. Both have to survive into the selector, or the
            # redisplayed form loses the thermostats the user had picked.
            default = [
                entity_id
                for item in default
                if (entity_id := item.get("trv") if is_json_object(item) else item)
            ]
        if key == CONF_THERMOSTAT and not default:
            default = None
        add_field(
            key,
            _entity_selector(
                domain=domain,
                device_class=device_class,
                multiple=multiple,
                exclude_entities=exclude_entities,
            ),
            required=required,
            default=default,
        )

    add_field(CONF_NAME, str, default=resolve(CONF_NAME, ""))

    # A Better Thermostat climate is never a device of a Better Thermostat.
    add_entity_selector(
        CONF_THERMOSTAT,
        domain="climate",
        multiple=True,
        required=True,
        exclude_entities=excluded_climate_ids,
    )
    add_entity_selector(
        CONF_COOLER,
        domain="climate",
        multiple=False,
        exclude_entities=excluded_climate_ids,
    )
    add_entity_selector(
        CONF_CONTROL_THERMOSTAT,
        domain="climate",
        multiple=False,
        exclude_entities=excluded_climate_ids,
    )

    add_entity_selector(
        CONF_TEMPERATURE_SENSOR,
        domain=_ROOM_SENSOR_DOMAINS,
        device_class="temperature",
        required=is_create,
    )
    add_entity_selector(
        CONF_HUMIDITY_SENSOR, domain=_ROOM_SENSOR_DOMAINS, device_class="humidity"
    )
    add_entity_selector(
        CONF_OUTDOOR_SENSOR, domain=_OUTDOOR_SENSOR_DOMAINS, device_class="temperature"
    )
    add_entity_selector(
        CONF_FLOW_TEMPERATURE_SENSOR,
        domain=_OUTDOOR_SENSOR_DOMAINS,
        device_class="temperature",
    )
    add_entity_selector(CONF_WINDOW_SENSORS, domain=_CONTACT_SENSOR_DOMAINS)
    add_entity_selector(CONF_DOOR_SENSORS, domain=_CONTACT_SENSOR_DOMAINS)
    add_entity_selector(CONF_WEATHER, domain="weather")

    for key, sensor_key in (
        (CONF_WINDOW_OFF_DELAY, CONF_WINDOW_SENSORS),
        (CONF_WINDOW_OFF_DELAY_AFTER, CONF_WINDOW_SENSORS),
        (CONF_DOOR_OFF_DELAY, CONF_DOOR_SENSORS),
        (CONF_DOOR_OFF_DELAY_AFTER, CONF_DOOR_SENSORS),
    ):
        if key in user_input and user_input[key] is not None:
            duration_default = user_input[key]
        else:
            stored = resolve(key, 0 if not is_create else None)
            if isinstance(stored, dict):
                duration_default = stored
            elif stored is not None:
                duration_default = _seconds_to_duration_dict(stored)
            else:
                duration_default = None
        add_field(
            key,
            selector.DurationSelector(),
            default=duration_default,
            shown_with=sensor_key,
        )

    add_entity_selector(
        CONF_AVAILABILITY_GUARD, domain=["binary_sensor", "switch", "input_boolean"]
    )
    grace = resolve(
        CONF_AVAILABILITY_GUARD_GRACE_SECONDS, DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS
    )
    add_field(
        CONF_AVAILABILITY_GUARD_GRACE_SECONDS,
        selector.DurationSelector(),
        default=grace if isinstance(grace, dict) else _seconds_to_duration_dict(grace),
        shown_with=CONF_AVAILABILITY_GUARD,
    )

    for source_key, domain, delay_key, delay_default in (
        (
            CONF_PERSONS,
            _PERSON_DOMAINS,
            CONF_PERSON_DELAY_SECONDS,
            DEFAULT_PERSON_DELAY_SECONDS,
        ),
        (
            CONF_PRESENCE_SENSORS,
            "binary_sensor",
            CONF_ROOM_DELAY_SECONDS,
            DEFAULT_ROOM_DELAY_SECONDS,
        ),
    ):
        add_entity_selector(source_key, domain=domain, multiple=True)
        delay = resolve(delay_key, delay_default)
        add_field(
            delay_key,
            selector.DurationSelector(),
            default=(
                delay if isinstance(delay, dict) else _seconds_to_duration_dict(delay)
            ),
            shown_with=source_key,
        )

    suggested_off_temperature = _off_temperature_default(system_unit)
    off_temperature_default = _int_or(
        resolve(CONF_OFF_TEMPERATURE, suggested_off_temperature),
        suggested_off_temperature,
    )
    add_field(CONF_OFF_TEMPERATURE, int, default=off_temperature_default)

    # An entry that carries no preset list runs on the PresetManager default
    # set, so that is the set the update form offers. The create form suggests a
    # single preset instead: a new entry has no enabled presets to preserve.
    add_field(
        CONF_PRESETS,
        PRESET_SELECTOR,
        default=resolve(
            CONF_PRESETS,
            list(_NEW_ENTRY_PRESETS) if is_create else list(DEFAULT_ENABLED_PRESETS),
        ),
    )

    tolerance_fallback = _USER_FIELD_DEFAULTS[CONF_TOLERANCE]
    tolerance_default = _float_or(
        resolve(CONF_TOLERANCE, tolerance_fallback), tolerance_fallback
    )
    add_field(
        CONF_TOLERANCE,
        vol.All(vol.Coerce(float), vol.Range(min=0)),
        default=tolerance_default,
    )

    for bound_key, bound_selector in (
        (CONF_TARGET_TEMP_MIN, TEMP_MIN_SELECTOR),
        (CONF_TARGET_TEMP_MAX, TEMP_MAX_SELECTOR),
    ):
        bound_default = _resolve_min_max_selector_token(
            resolve(bound_key, _USER_FIELD_DEFAULTS[bound_key])
        )
        add_field(bound_key, bound_selector, default=bound_default)

    target_step_key = str(
        resolve(CONF_TARGET_TEMP_STEP, _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_STEP])
    )
    if target_step_key in _TARGET_TEMP_STEP_SELECTOR_TO_VALUE:
        # A re-displayed form carries the submitted selector token, not a stored value.
        target_step_default = target_step_key
    else:
        target_step_default = _TARGET_TEMP_STEP_VALUE_TO_SELECTOR.get(
            target_step_key, "auto_legacy"
        )
    add_field(CONF_TARGET_TEMP_STEP, TEMP_STEP_SELECTOR, default=target_step_default)

    add_field(
        CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE,
        bool,
        default=_as_bool(resolve(CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE), False),
    )

    return fields


def _quick_schema(excluded_climates: list[str]) -> vol.Schema:
    """Return the quick step's form: the devices, the room sensor and the room."""
    return vol.Schema(
        {
            vol.Optional(CONF_NAME, default=""): str,
            vol.Required(CONF_THERMOSTAT): _entity_selector(
                domain="climate", multiple=True, exclude_entities=excluded_climates
            ),
            vol.Optional(CONF_COOLER): _entity_selector(
                domain="climate", exclude_entities=excluded_climates
            ),
            vol.Required(CONF_TEMPERATURE_SENSOR): _entity_selector(
                domain=_ROOM_SENSOR_DOMAINS, device_class="temperature"
            ),
            vol.Optional(QUICK_SENSORS_SECTION, default=dict): section(
                vol.Schema(
                    {
                        vol.Optional(CONF_HUMIDITY_SENSOR): _entity_selector(
                            domain=_ROOM_SENSOR_DOMAINS, device_class="humidity"
                        ),
                        vol.Optional(CONF_WINDOW_SENSORS): _entity_selector(
                            domain=_CONTACT_SENSOR_DOMAINS
                        ),
                        vol.Optional(CONF_DOOR_SENSORS): _entity_selector(
                            domain=_CONTACT_SENSOR_DOMAINS
                        ),
                        vol.Optional(CONF_OUTDOOR_SENSOR): _entity_selector(
                            domain=_OUTDOOR_SENSOR_DOMAINS, device_class="temperature"
                        ),
                        vol.Optional(CONF_FLOW_TEMPERATURE_SENSOR): _entity_selector(
                            domain=_OUTDOOR_SENSOR_DOMAINS, device_class="temperature"
                        ),
                        vol.Optional(CONF_WEATHER): _entity_selector(domain="weather"),
                        vol.Optional(CONF_PERSONS): _entity_selector(
                            domain=_PERSON_DOMAINS, multiple=True
                        ),
                        vol.Optional(CONF_PRESENCE_SENSORS): _entity_selector(
                            domain="binary_sensor", multiple=True
                        ),
                    }
                ),
                {"collapsed": True},
            ),
            vol.Required(QUICK_ROOM_TYPE_FIELD): ROOM_TYPE_SELECTOR,
            vol.Required(
                QUICK_ROOM_SIZE_FIELD, default=RoomSize.AUTO.value
            ): ROOM_SIZE_SELECTOR,
        }
    )


def _quick_confirm_schema() -> vol.Schema:
    """Return the quick confirm form schema when MPC v2 was chosen."""
    return vol.Schema({vol.Optional(CONF_PREDICTIVE_DISTURBANCE, default=False): bool})


def _flat_quick_submission(user_input: Mapping[str, object]) -> dict[str, object]:
    """Return a quick submission with the sensor section's fields on the top level."""
    section_input = cast(
        "Mapping[str, object]", user_input.get(QUICK_SENSORS_SECTION, {})
    )
    flat = {
        key: value for key, value in user_input.items() if key != QUICK_SENSORS_SECTION
    }
    flat.update(section_input)
    return flat


def _quick_room(flat_input: Mapping[str, object]) -> QuickRoom:
    """Return the room a flat quick step submission describes."""
    has_outdoor_source = any(
        _entity_or_none(flat_input.get(key))
        for key in (CONF_OUTDOOR_SENSOR, CONF_WEATHER)
    )
    return QuickRoom(
        room_type=RoomType(flat_input[QUICK_ROOM_TYPE_FIELD]),
        room_size=RoomSize(flat_input[QUICK_ROOM_SIZE_FIELD]),
        has_outdoor_source=has_outdoor_source,
    )


def _trvs_without_off_mode(chosen: Iterable[tuple[str, QuickTrvSettings]]) -> list[str]:
    """Return the entity ids of the TRVs the quick step gave the minimum-temperature switch."""
    return [entity_id for entity_id, settings in chosen if settings.no_off_system_mode]


def _minutes_seconds(seconds: int) -> str:
    """Return a delay as ``minutes:seconds``."""
    minutes, rest = divmod(seconds, 60)
    return f"{minutes}:{rest:02d}"


def _temperature_text(value: float, system_unit: str) -> str:
    """Return a temperature or interval with the system unit's symbol."""
    return f"{value:g} {system_unit}"


def _selector_label(labels: Mapping[str, str], selector_name: str, value: str) -> str:
    """Return the catalog label of a selector option; the value itself if it has none."""
    return labels.get(
        f"component.{DOMAIN}.selector.{selector_name}.options.{value}", value
    )


def _quick_trv_line(
    entity_id: str, settings: QuickTrvSettings, labels: Mapping[str, str]
) -> str:
    """Return the confirm step's line for one TRV and the settings chosen for it.

    The plant preset only matters to the MPC v2 mode, so any other mode shows
    no preset.
    """
    mode = settings.calibration_mode
    preset = (
        _selector_label(
            labels, CONF_MPC_V2_PLANT_PRESET, settings.mpc_v2_plant_preset.value
        )
        if mode is CalibrationMode.MPC_V2_CALIBRATION
        else _NO_VALUE
    )
    return " · ".join(
        (
            f"- `{entity_id}`: "
            + _selector_label(
                labels, "calibration_output", settings.calibration_output.value
            ),
            _selector_label(labels, CONF_CALIBRATION_MODE, mode.value),
            preset,
        )
    )


def _quick_summary(
    draft: _UserDraft,
    chosen: Iterable[tuple[str, QuickTrvSettings]],
    labels: Mapping[str, str],
    system_unit: str,
) -> dict[str, str]:
    """Return the confirm step's summary of the settings the quick entry stores.

    The summer cutoff only matters with an outdoor source, so without one the
    summary shows no cutoff.
    """
    has_outdoor_source = (
        draft[CONF_OUTDOOR_SENSOR] is not None or draft[CONF_WEATHER] is not None
    )
    return {
        "name": draft[CONF_NAME],
        "trvs": "\n".join(
            _quick_trv_line(entity_id, settings, labels)
            for entity_id, settings in chosen
        ),
        "tolerance": _temperature_text(draft[CONF_TOLERANCE], system_unit),
        "window_open_delay": _minutes_seconds(draft[CONF_WINDOW_OFF_DELAY]),
        "window_close_delay": _minutes_seconds(draft[CONF_WINDOW_OFF_DELAY_AFTER]),
        "door_open_delay": _minutes_seconds(draft[CONF_DOOR_OFF_DELAY]),
        "door_close_delay": _minutes_seconds(draft[CONF_DOOR_OFF_DELAY_AFTER]),
        "summer_cutoff": _temperature_text(draft[CONF_OFF_TEMPERATURE], system_unit)
        if has_outdoor_source
        else _NO_VALUE,
    }


def _room_settings_submission(
    settings: QuickRoomSettings, system_unit: str
) -> dict[str, object]:
    """Return the user step's fields for the room-level settings of the quick step."""
    submission: dict[str, object] = {
        CONF_TOLERANCE: _interval_in(system_unit, settings.tolerance),
        CONF_WINDOW_OFF_DELAY: _seconds_to_duration_dict(
            settings.window_open_delay_seconds
        ),
        CONF_WINDOW_OFF_DELAY_AFTER: _seconds_to_duration_dict(
            settings.window_close_delay_seconds
        ),
        CONF_DOOR_OFF_DELAY: _seconds_to_duration_dict(
            settings.door_open_delay_seconds
        ),
        CONF_DOOR_OFF_DELAY_AFTER: _seconds_to_duration_dict(
            settings.door_close_delay_seconds
        ),
    }
    if settings.off_temperature is not None:
        submission[CONF_OFF_TEMPERATURE] = _whole_degrees_in(
            system_unit, settings.off_temperature
        )
    return submission


def _submitted_thermostats(value: object) -> list[str]:
    """Return the entity ids of the thermostats a submission or an entry names.

    A submission names them as entity ids, a stored entry as one bundle per
    thermostat, and a single thermostat can stand on its own.
    """
    if isinstance(value, list):
        items: list[object] = list(value)
    elif value is None:
        items = []
    else:
        items = [value]
    if items and is_json_object(items[0]):
        return [
            entity_id
            for item in items
            if is_json_object(item)
            and isinstance(entity_id := item.get("trv"), str)
            and entity_id
        ]
    return [item for item in items if isinstance(item, str)]


def _texts_or_none(value: object) -> list[str] | None:
    """Return a submitted or stored list of names, with ``None`` for no list."""
    if isinstance(value, list):
        return [name for name in value if isinstance(name, str)]
    return None


def _with_away(presets: list[str] | None) -> list[str] | None:
    """Return ``presets`` with Away among them; no list enables every preset.

    A room with a presence source switches to Away, so it has to offer it.
    """
    if presets is None or PRESET_AWAY in presets:
        return presets
    return [*presets, PRESET_AWAY]


def _submitted_selector_value(
    value: object, selector_to_value: Mapping[str, str], fallback: str
) -> str:
    """Return the stored form of a selector token, a stored value or a default.

    A selector token maps to its value. Anything else is kept as it is, with
    a missing value or an empty one that is not a token taking ``fallback``.
    """
    token = str(value)
    if token in selector_to_value:
        return selector_to_value[token]
    if value is None or value == "":
        return fallback
    return token


def _normalize_user_submission(
    user_input: Mapping[str, object],
    *,
    mode: _FlowMode,
    base: Mapping[str, object] | None = None,
    errors: dict[str, str] | None = None,
    system_unit: str,
) -> _UserDraft:
    """Return the user step's settings from a submission on top of ``base``.

    ``base`` is what the step started from: the entry's settings, or the
    settings of a submission the step sent back. The returned draft holds the
    keys the step sets; ``_merged_settings`` writes them over ``base``.
    """
    base = base or {}

    def submitted(key: str, fallback: object) -> object:
        return user_input.get(key, base.get(key, fallback))

    name = submitted(CONF_NAME, "")
    suggested_off_temperature = _off_temperature_default(system_unit)
    off_temperature = submitted(CONF_OFF_TEMPERATURE, suggested_off_temperature)
    tolerance_fallback = _USER_FIELD_DEFAULTS[CONF_TOLERANCE]

    normalized: _UserDraft = {
        CONF_NAME: name if isinstance(name, str) else "",
        CONF_THERMOSTAT: _submitted_thermostats(submitted(CONF_THERMOSTAT, [])),
        CONF_COOLER: _entity_or_none(user_input.get(CONF_COOLER)),
        CONF_CONTROL_THERMOSTAT: _entity_or_none(
            user_input.get(CONF_CONTROL_THERMOSTAT)
        ),
        CONF_TEMPERATURE_SENSOR: _entity_or_none(
            user_input.get(CONF_TEMPERATURE_SENSOR)
        ),
        CONF_WINDOW_SENSORS: _entity_or_none(user_input.get(CONF_WINDOW_SENSORS)),
        CONF_DOOR_SENSORS: _entity_or_none(user_input.get(CONF_DOOR_SENSORS)),
        CONF_HUMIDITY_SENSOR: _entity_or_none(user_input.get(CONF_HUMIDITY_SENSOR)),
        CONF_OUTDOOR_SENSOR: _entity_or_none(user_input.get(CONF_OUTDOOR_SENSOR)),
        CONF_FLOW_TEMPERATURE_SENSOR: _entity_or_none(
            user_input.get(CONF_FLOW_TEMPERATURE_SENSOR)
        ),
        CONF_WEATHER: _entity_or_none(user_input.get(CONF_WEATHER)),
        CONF_AVAILABILITY_GUARD: _entity_or_none(
            user_input.get(CONF_AVAILABILITY_GUARD)
        ),
        CONF_PERSONS: _texts_or_none(user_input.get(CONF_PERSONS)) or [],
        CONF_PRESENCE_SENSORS: _texts_or_none(user_input.get(CONF_PRESENCE_SENSORS))
        or [],
        CONF_OFF_TEMPERATURE: _int_or(off_temperature, suggested_off_temperature),
        CONF_TOLERANCE: _float_or(
            submitted(CONF_TOLERANCE, tolerance_fallback), tolerance_fallback
        ),
        CONF_TARGET_TEMP_MIN: _submitted_selector_value(
            submitted(CONF_TARGET_TEMP_MIN, _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_MIN]),
            _TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE,
            _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_MIN],
        ),
        CONF_TARGET_TEMP_MAX: _submitted_selector_value(
            submitted(CONF_TARGET_TEMP_MAX, _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_MAX]),
            _TARGET_TEMP_MIN_MAX_SELECTOR_TO_VALUE,
            _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_MAX],
        ),
        CONF_TARGET_TEMP_STEP: _submitted_selector_value(
            submitted(
                CONF_TARGET_TEMP_STEP, _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_STEP]
            ),
            _TARGET_TEMP_STEP_SELECTOR_TO_VALUE,
            _USER_FIELD_DEFAULTS[CONF_TARGET_TEMP_STEP],
        ),
        CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE: _as_bool(
            submitted(CONF_DISTRIBUTE_VALVE_BY_TRV_TEMPERATURE, False), False
        ),
    }

    is_create = mode == "create"
    if CONF_WINDOW_OFF_DELAY in user_input:
        normalized[CONF_WINDOW_OFF_DELAY] = _duration_dict_to_seconds(
            user_input[CONF_WINDOW_OFF_DELAY]
        )
    elif is_create and CONF_WINDOW_OFF_DELAY not in base:
        normalized[CONF_WINDOW_OFF_DELAY] = 0
    if CONF_WINDOW_OFF_DELAY_AFTER in user_input:
        normalized[CONF_WINDOW_OFF_DELAY_AFTER] = _duration_dict_to_seconds(
            user_input[CONF_WINDOW_OFF_DELAY_AFTER]
        )
    elif is_create and CONF_WINDOW_OFF_DELAY_AFTER not in base:
        normalized[CONF_WINDOW_OFF_DELAY_AFTER] = 0
    if CONF_DOOR_OFF_DELAY in user_input:
        normalized[CONF_DOOR_OFF_DELAY] = _duration_dict_to_seconds(
            user_input[CONF_DOOR_OFF_DELAY]
        )
    elif is_create and CONF_DOOR_OFF_DELAY not in base:
        normalized[CONF_DOOR_OFF_DELAY] = 0
    if CONF_DOOR_OFF_DELAY_AFTER in user_input:
        normalized[CONF_DOOR_OFF_DELAY_AFTER] = _duration_dict_to_seconds(
            user_input[CONF_DOOR_OFF_DELAY_AFTER]
        )
    elif is_create and CONF_DOOR_OFF_DELAY_AFTER not in base:
        normalized[CONF_DOOR_OFF_DELAY_AFTER] = 0

    if CONF_AVAILABILITY_GUARD_GRACE_SECONDS in user_input:
        normalized[CONF_AVAILABILITY_GUARD_GRACE_SECONDS] = _duration_dict_to_seconds(
            user_input[CONF_AVAILABILITY_GUARD_GRACE_SECONDS]
        )
    elif is_create and CONF_AVAILABILITY_GUARD_GRACE_SECONDS not in base:
        normalized[CONF_AVAILABILITY_GUARD_GRACE_SECONDS] = (
            DEFAULT_AVAILABILITY_GUARD_GRACE_SECONDS
        )

    if CONF_PERSON_DELAY_SECONDS in user_input:
        normalized[CONF_PERSON_DELAY_SECONDS] = _duration_dict_to_seconds(
            user_input[CONF_PERSON_DELAY_SECONDS]
        )
    if CONF_ROOM_DELAY_SECONDS in user_input:
        normalized[CONF_ROOM_DELAY_SECONDS] = _duration_dict_to_seconds(
            user_input[CONF_ROOM_DELAY_SECONDS]
        )

    # A hidden duration is not submitted and keeps its stored value. The user
    # cannot correct it in the form, so one the setup cannot use is replaced.
    for key, fallback in _DURATION_FALLBACKS:
        if key in user_input or key not in base:
            continue
        replacement = _duration_replacement(base[key], fallback)
        if replacement is not None:
            normalized[key] = replacement

    if CONF_PRESETS in user_input:
        normalized[CONF_PRESETS] = _texts_or_none(user_input[CONF_PRESETS])
    elif is_create and CONF_PRESETS not in base:
        normalized[CONF_PRESETS] = []
    if normalized[CONF_PERSONS] or normalized[CONF_PRESENCE_SENSORS]:
        if CONF_PRESETS in normalized:
            normalized[CONF_PRESETS] = _with_away(normalized[CONF_PRESETS])
        elif CONF_PRESETS in base:
            normalized[CONF_PRESETS] = _with_away(_texts_or_none(base[CONF_PRESETS]))

    if errors is not None:
        try:
            lower_bound = target_temperature_bound(normalized[CONF_TARGET_TEMP_MIN])
            upper_bound = target_temperature_bound(normalized[CONF_TARGET_TEMP_MAX])
        except ValueError:
            pass
        else:
            # A bound left on auto imposes no limit, and an entry whose two
            # bounds are equal pins the setpoint to a single value on purpose.
            if (
                lower_bound is not None
                and upper_bound is not None
                and lower_bound > upper_bound
            ):
                errors[CONF_TARGET_TEMP_MIN] = "target_temp_min_above_max"

    return normalized


async def _detected_channels_and_facts(
    flow: ConfigFlow | OptionsFlowHandler, trv: _TrvDraft, *, new_entry: bool = False
) -> tuple[DeviceChannels, TrvFacts]:
    """Return the channels of a TRV and the facts detected on it.

    The external offset of a Spirit/ZWA021 counts for a new entry only, as
    the advanced step reads it.
    """
    stored_model = trv.stored.get("model")
    adapter, channels = await _load_adapter_info(
        flow,
        trv.integration,
        trv.entity_id,
        existing_adapter=trv.adapter,
        configured_model=stored_model if isinstance(stored_model, str) else None,
    )
    facts = TrvFacts(
        offset_write=channels.offset_write,
        valve_write=channels.valve_write,
        valve_only=(
            adapter is not None
            and adapter.CAPABILITIES.valve_only
            and channels.valve_write
        ),
        bound_sensor=regulates_on_bound_sensor(flow.hass, trv.entity_id) is True,
        external_offset=(
            new_entry and await _offset_selects_external_temperature(flow, trv)
        ),
        homematic=bool(trv.integration and "homematic" in trv.integration.lower()),
        offers_off_mode=_offers_off_mode(flow.hass, trv.entity_id),
        heats_only_in_auto=_heats_only_in_auto(flow.hass, trv.entity_id),
    )
    return channels, facts


async def _quick_trv_facts(flow: ConfigFlow, trv: _TrvDraft) -> TrvFacts:
    """Return the facts the quick setup derives a new TRV's settings from.

    A TRV without a state has reported no modes. It counts as offering the
    off mode and gets no minimum-temperature switch, since a running
    thermostat sends the minimum temperature to a TRV without that mode
    anyway. Whether AUTO is its only heating mode is read from the modes
    the entity registry keeps for it: nothing makes up for a missing swap
    later.
    """
    _channels, facts = await _detected_channels_and_facts(flow, trv, new_entry=True)
    if flow.hass.states.get(trv.entity_id) is None:
        return replace(facts, offers_off_mode=True)
    return facts


def _offers_off_mode(hass: HomeAssistant, entity_id: str) -> bool:
    """Tell whether a TRV offers the off mode; a TRV without a state does not.

    A RAMSES RF zone offers it whatever its state reports: the adapter
    switches the zone off with its own command.
    """
    registry_entry = er.async_get(hass).async_get(entity_id)
    if registry_entry is not None and registry_entry.platform == "ramses_cc":
        return True
    state = hass.states.get(entity_id)
    hvac_modes = (state.attributes.get("hvac_modes") or []) if state else []
    return device_offers_mode(hvac_modes, HVACMode.OFF)


def _known_hvac_modes(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return the modes a TRV offers, as reported or as the entity registry keeps them.

    A registered TRV that carries no state has reported no mode list, and
    Home Assistant keeps the list its entity last published in the registry.
    A TRV with neither has no known mode.
    """
    state = hass.states.get(entity_id)
    if state is not None:
        published: object = state.attributes.get("hvac_modes")
    else:
        registry_entry = er.async_get(hass).async_get(entity_id)
        capabilities = None if registry_entry is None else registry_entry.capabilities
        published = None if capabilities is None else capabilities.get("hvac_modes")
    if not isinstance(published, (list, tuple)):
        return []
    return [str(mode) for mode in published]


def _heats_only_in_auto(hass: HomeAssistant, entity_id: str) -> bool:
    """Tell whether AUTO is a TRV's only heating mode; a TRV with no known mode has none."""
    hvac_modes = _known_hvac_modes(hass, entity_id)
    return device_offers_mode(hvac_modes, HVACMode.AUTO) and not any(
        device_offers_mode(hvac_modes, mode)
        for mode in (HVACMode.HEAT, HVACMode.HEAT_COOL)
    )


async def _prepare_advanced_context(
    flow: ConfigFlow | OptionsFlowHandler, trv: _TrvDraft, *, new_entry: bool = False
) -> _AdvancedContext:
    channels, facts = await _detected_channels_and_facts(flow, trv, new_entry=new_entry)
    return _AdvancedContext(
        entity_id=trv.entity_id,
        channels=channels,
        default_calibration=detected_calibration_output(facts),
        default_calibration_mode=(
            CalibrationMode.NO_CALIBRATION
            if facts.external_offset
            else DEFAULT_CALIBRATION_MODE
        ),
        homematic=facts.homematic,
        has_auto=_trv_supports_auto(flow, trv.entity_id),
        valve_only=facts.valve_only,
        bound_sensor=facts.bound_sensor,
    )


async def _new_trv_draft(
    flow: ConfigFlow | OptionsFlowHandler, entity_id: str
) -> tuple[_TrvDraft, str]:
    """Return the draft of a thermostat the entry does not have yet, and its model."""
    integration = await get_trv_intigration(flow, entity_id)
    model = await get_device_model(flow, entity_id)
    adapter = await load_adapter(flow, integration, entity_id)
    draft = _TrvDraft(
        entity_id=entity_id,
        integration=integration,
        adapter=adapter,
        stored={
            "trv": entity_id,
            "integration": integration,
            "model": model,
            "adapter": None,
        },
    )
    return draft, model


async def _stored_trv_draft(
    flow: OptionsFlowHandler, entity_id: str, stored: Mapping[str, object]
) -> _TrvDraft:
    """Return the draft of a thermostat the entry has, from its stored mapping.

    The mapping is kept as stored, except that an integration or a model
    that is not a string is looked up again the way a new thermostat's is.
    Setup refuses a thermostat without an integration, so saving the
    options is how such an entry is repaired.
    """
    copied = copy.deepcopy(dict(stored))
    copied["adapter"] = None
    integration = copied.get("integration")
    if not isinstance(integration, str):
        integration = await get_trv_intigration(flow, entity_id)
        copied["integration"] = integration
    model = copied.get("model")
    if "model" in copied and model is not None and not isinstance(model, str):
        copied["model"] = await get_device_model(flow, entity_id)
    return _TrvDraft(
        entity_id=entity_id, integration=integration, adapter=None, stored=copied
    )


def _in_use_placeholders(
    hass: HomeAssistant,
    trv_entity_ids_to_check: Iterable[str],
    entry_id: str | None,
    kept: Iterable[str] = (),
) -> dict[str, str] | None:
    """Name the first thermostat another entry controls, and that entry.

    Thermostats in ``kept`` are skipped. ``None`` means every thermostat is
    free for the entry ``entry_id`` (``None`` for an entry not yet created).
    """
    kept_ids = set(kept)
    for trv_entity_id in trv_entity_ids_to_check:
        if trv_entity_id in kept_ids:
            continue
        owners = other_entries_controlling(hass, trv_entity_id, entry_id)
        if owners:
            return {"trv": trv_entity_id, "entry": entry_name(owners[0])}
    return None


def _other_role_placeholders(
    hass: HomeAssistant,
    heaters: Iterable[str],
    control_thermostat: str | None,
    entry_id: str | None,
    kept: Iterable[str] = (),
) -> tuple[str, dict[str, str]] | None:
    """Name a climate another entry has in the other role, and its field.

    A control thermostat heats nothing, so a thermostat another entry
    controls is none, and another entry's control thermostat is no thermostat
    to control. The climates in ``kept`` are skipped. ``None`` means no
    climate is taken that way for the entry ``entry_id`` (``None`` for an
    entry not yet created).
    """
    kept_ids = set(kept)
    if control_thermostat and control_thermostat not in kept_ids:
        owners = other_entries_controlling(hass, control_thermostat, entry_id)
        if owners:
            return CONF_CONTROL_THERMOSTAT, {
                "trv": control_thermostat,
                "entry": entry_name(owners[0]),
            }
    gained = set(heaters) - kept_ids
    for other in hass.config_entries.async_entries(DOMAIN):
        mirrored = entry_settings(other).get(CONF_CONTROL_THERMOSTAT)
        if other.entry_id != entry_id and mirrored in gained:
            return CONF_THERMOSTAT, {"trv": mirrored, "entry": entry_name(other)}
    return None


def _entity_known(hass: HomeAssistant, entity_id: str) -> bool:
    """Tell whether Home Assistant has a state or an entity registry entry for it."""
    return (
        hass.states.get(entity_id) is not None
        or er.async_get(hass).async_get(entity_id) is not None
    )


def _unknown_placeholders(
    hass: HomeAssistant,
    trv_entity_ids_to_check: Iterable[str],
    kept: Iterable[str] = (),
) -> dict[str, str] | None:
    """Name the first thermostat Home Assistant knows nothing about.

    A thermostat is known once it has a state or an entity registry entry; one
    that is registered but not reporting yet, as on a boot, is known. The
    thermostats in ``kept`` are skipped: an entry keeps a thermostat that went
    away, so its other settings can still be saved. ``None`` means every
    thermostat is known.
    """
    kept_ids = set(kept)
    for trv_entity_id in trv_entity_ids_to_check:
        if trv_entity_id in kept_ids:
            continue
        if not _entity_known(hass, trv_entity_id):
            return {"trv": trv_entity_id}
    return None


# The errors a climate field reports for a climate Better Thermostat cannot
# drive, and the placeholder that names the climate: one for a Better
# Thermostat climate, one for a climate that takes no target temperature.
_UNUSABLE_CLIMATE_ERRORS: Final = {
    CONF_THERMOSTAT: ("trv", "trv_is_better_thermostat", "trv_no_target_temperature"),
    CONF_COOLER: (
        "cooler",
        "cooler_is_better_thermostat",
        "cooler_no_target_temperature",
    ),
    CONF_CONTROL_THERMOSTAT: (
        "control_thermostat",
        "control_thermostat_is_better_thermostat",
        "control_thermostat_no_target_temperature",
    ),
}


def _better_thermostat_climates(hass: HomeAssistant) -> list[str]:
    """Return the entity ids of every Better Thermostat climate entity."""
    return sorted(
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if is_bt_climate_entity(entry)
    )


def _entity_prefill(hass: HomeAssistant) -> dict[str, str]:
    """Return the outdoor sensor, flow sensor and weather entity a new entry suggests.

    Each one is chosen on its own from the existing entries. Without a
    candidate, the weather entity is the only one Home Assistant has.
    """
    entries = hass.config_entries.async_entries(DOMAIN)
    prefill: dict[str, str] = {}
    for key in (CONF_OUTDOOR_SENSOR, CONF_FLOW_TEMPERATURE_SENSOR, CONF_WEATHER):
        stored = [
            (entry_settings(entry).get(key), entry.created_at) for entry in entries
        ]
        if suggestion := suggested_entity(stored, partial(_entity_known, hass)):
            prefill[key] = suggestion
    if CONF_WEATHER not in prefill:
        weather_entities = hass.states.async_entity_ids("weather")
        if len(weather_entities) == 1:
            prefill[CONF_WEATHER] = weather_entities[0]
    return prefill


def _unusable_climate_error(
    hass: HomeAssistant,
    field: str,
    climate_entity_ids: Iterable[str],
    kept: Iterable[str] = (),
) -> tuple[str, dict[str, str]] | None:
    """Name the first climate of ``field`` Better Thermostat cannot drive.

    A Better Thermostat climate is never a device of a Better Thermostat; the
    entity registry tells it apart, so it is refused whether it reports or
    not. A climate whose state advertises neither a single target temperature
    nor a range refuses every setpoint Better Thermostat would send. A control
    thermostat is read and written through its single target, so a range
    alone does not make it usable. One
    without a state or an unavailable one says nothing about its features, as
    on a boot, and is not judged by them; neither are the climates in
    ``kept``, which the entry drives already. ``None`` means every climate is
    usable; otherwise the field's error and the placeholder naming the
    climate.
    """
    placeholder, bt_error, no_setpoint_error = _UNUSABLE_CLIMATE_ERRORS[field]
    registry = er.async_get(hass)
    kept_ids = set(kept)
    for entity_id in climate_entity_ids:
        registry_entry = registry.async_get(entity_id)
        if registry_entry is not None and is_bt_climate_entity(registry_entry):
            return bt_error, {placeholder: entity_id}
        state = hass.states.get(entity_id)
        # RAMSES RF controller and ventilation entities are not heating zones.
        # Do not infer an entity type from missing attributes at startup.
        if (
            field == CONF_THERMOSTAT
            and registry_entry is not None
            and registry_entry.platform == "ramses_cc"
            and state is not None
            and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and not is_heating_zone(state)
        ):
            return "ramses_requires_heating_zone", {placeholder: entity_id}
        if (
            entity_id in kept_ids
            or state is None
            or state.state == STATE_UNAVAILABLE
            or supports_single_target_temperature(state)
            or (field != CONF_CONTROL_THERMOSTAT and supports_temperature_range(state))
        ):
            continue
        return no_setpoint_error, {placeholder: entity_id}
    return None


def _report_unusable_climates(
    hass: HomeAssistant,
    errors: dict[str, str],
    placeholders: dict[str, str],
    *,
    heaters: Iterable[str],
    cooler: str | None,
    control_thermostat: str | None,
    kept: Iterable[str] = (),
) -> None:
    """Add the errors for thermostats and a cooler Better Thermostat cannot drive.

    A thermostat field that reports an error already keeps it. ``kept`` are
    the climates the entry drives already.
    """
    kept_ids = list(kept)
    if CONF_THERMOSTAT not in errors:
        unusable = _unusable_climate_error(hass, CONF_THERMOSTAT, heaters, kept_ids)
        if unusable:
            errors[CONF_THERMOSTAT] = unusable[0]
            placeholders.update(unusable[1])
    if cooler:
        unusable = _unusable_climate_error(hass, CONF_COOLER, [cooler], kept_ids)
        if unusable:
            errors[CONF_COOLER] = unusable[0]
            placeholders.update(unusable[1])
    if control_thermostat:
        if control_thermostat in [*heaters, cooler]:
            errors[CONF_CONTROL_THERMOSTAT] = "control_thermostat_is_device"
            placeholders["control_thermostat"] = control_thermostat
            return
        unusable = _unusable_climate_error(
            hass, CONF_CONTROL_THERMOSTAT, [control_thermostat], kept_ids
        )
        if unusable:
            errors[CONF_CONTROL_THERMOSTAT] = unusable[0]
            placeholders.update(unusable[1])


def _user_submission_errors(
    hass: HomeAssistant,
    draft: _UserDraft,
    errors: dict[str, str],
    placeholders: dict[str, str],
) -> None:
    """Add the errors a new entry's name, thermostats, cooler and control thermostat give.

    A missing name, no thermostat, a thermostat Home Assistant does not
    know, a thermostat or cooler Better Thermostat cannot drive, and a
    control thermostat it cannot use each add their error, and the
    placeholders the error text names.
    """
    if not draft[CONF_NAME]:
        errors["base"] = "no_name"
    heaters = draft[CONF_THERMOSTAT]
    if not heaters:
        errors[CONF_THERMOSTAT] = "no_heater"
    unknown = _unknown_placeholders(hass, heaters) if heaters else None
    if unknown:
        errors[CONF_THERMOSTAT] = "trv_not_found"
        placeholders.update(unknown)
    _report_unusable_climates(
        hass,
        errors,
        placeholders,
        heaters=heaters,
        cooler=draft[CONF_COOLER],
        control_thermostat=draft[CONF_CONTROL_THERMOSTAT],
    )


async def _new_trv_bundle(
    flow: ConfigFlow, heaters: Iterable[str]
) -> tuple[list[_TrvDraft], str]:
    """Return the drafts of a new entry's thermostats and the model it stores."""
    bundle: list[_TrvDraft] = []
    models: list[str] = []
    for entity_id in heaters:
        draft, model = await _new_trv_draft(flow, entity_id)
        bundle.append(draft)
        models.append(model)
    return bundle, "/".join(models)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for Better Thermostat."""

    VERSION = 18
    # Minor version 2 keeps the settings in the entry's options. 1.9 shares
    # the major version, so it still loads such an entry, and from 1.9.3 on it
    # reads the options as well.
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize the config flow."""
        self.device_name = ""
        # The user step's settings, with the thermostats as entity ids.
        self.data: dict[str, object] | None = None
        self._user_draft: _UserDraft | None = None
        self.trv_bundle: list[_TrvDraft] = []
        self.i = 0
        self._active_trv: _TrvDraft | None = None
        super().__init__()

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: BetterThermostatConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Get the options flow for this handler."""
        return OptionsFlowHandler(config_entry)

    async def async_step_confirm(
        self,
        user_input: dict[str, object] | None = None,
        confirm_type: _ConfirmError | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle user-confirmation of discovered node."""
        errors: dict[str, str] = {}
        if user_input is not None:
            return await self._create_entry()
        if confirm_type is not None:
            errors["base"] = confirm_type
        # The user step sets the settings before any step that leads here.
        assert self._user_draft is not None
        return self.async_show_form(
            step_id="confirm",
            errors=errors,
            description_placeholders={
                "name": self._user_draft[CONF_NAME],
                "trv": ",".join(trv.entity_id for trv in self.trv_bundle),
            },
        )

    async def _create_entry(self) -> config_entries.ConfigFlowResult:
        """Create the entry from the settings and the bundle the steps collected."""
        # The user step sets the settings before any step that leads here.
        assert self.data is not None and self._user_draft is not None
        name = self._user_draft[CONF_NAME]
        entity_ids = [trv.entity_id for trv in self.trv_bundle]
        options = _stored_settings(self.data, self.trv_bundle) | {
            CONF_BOOST_DURATION_MINUTES: NEW_ENTRY_BOOST_DURATION_MINUTES
        }
        _LOGGER.debug("Confirm: %s", options[CONF_THERMOSTAT])
        unique_trv_string = "_".join(entity_ids)
        await self.async_set_unique_id(f"{name}_{unique_trv_string}")
        _LOGGER.debug("Creating entry with heater bundle: %s", options[CONF_THERMOSTAT])
        self._abort_if_unique_id_configured()
        # Another flow can have created an entry for one of these
        # thermostats while this one waited on its forms, so the
        # check runs again with nothing awaited before the entry.
        control_thermostat = options.get(CONF_CONTROL_THERMOSTAT)
        if abort := self._in_use_abort(
            entity_ids,
            control_thermostat if isinstance(control_thermostat, str) else None,
        ):
            return abort
        return self.async_create_entry(title=name, data={}, options=options)

    async def async_step_advanced(
        self, user_input: dict[str, object] | None = None, trv: _TrvDraft | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the advanced step of the config flow."""
        if trv is None:
            trv = self._active_trv
        # The step is entered with a TRV and submitted for the one it showed.
        assert trv is not None

        self._active_trv = trv
        ctx = await _prepare_advanced_context(self, trv, new_entry=True)
        existing_adv = trv.stored_advanced()
        _LOGGER.debug(
            "ConfigFlow advanced step called (index=%s, trv=%s) with user_input=%s",
            self.i,
            ctx.entity_id,
            user_input,
        )

        errors: dict[str, str] = {}
        if user_input is not None:
            advanced_data = _normalize_advanced_submission(
                user_input,
                default_calibration=ctx.default_calibration,
                default_calibration_mode=ctx.default_calibration_mode,
                homematic=ctx.homematic,
                ramses=trv.integration == "ramses_cc",
                has_auto=ctx.has_auto,
                stored=existing_adv or {},
            )
            errors = _bound_sensor_errors(ctx, advanced_data) | _valve_only_errors(
                ctx, advanced_data
            )
            if not errors:
                _LOGGER.debug(
                    "ConfigFlow advanced step storing data for %s (index %s): %s",
                    trv.entity_id,
                    self.i,
                    advanced_data,
                )
                self.trv_bundle[self.i].advanced = advanced_data
                self.trv_bundle[self.i].adapter = None

                self.i += 1
                self._active_trv = None
                if len(self.trv_bundle) > self.i:
                    _LOGGER.debug(
                        "ConfigFlow advanced step moving to next TRV index=%s", self.i
                    )
                    return await self.async_step_advanced(None, self.trv_bundle[self.i])

                if not all(
                    _offers_off_mode(self.hass, configured.entity_id)
                    for configured in self.trv_bundle
                ):
                    return await self.async_step_confirm(None, "no_off_mode")
                return await self.async_step_confirm()

        fields = _build_advanced_fields(
            sources=(user_input, existing_adv),
            default_calibration=ctx.default_calibration,
            default_calibration_mode=ctx.default_calibration_mode,
            homematic=ctx.homematic,
            ramses=trv.integration == "ramses_cc",
            has_auto=ctx.has_auto,
            channels=ctx.channels,
            system_unit=self.hass.config.units.temperature_unit,
            bound_sensor=ctx.bound_sensor,
        )
        _LOGGER.debug(
            "ConfigFlow advanced step showing form for trv=%s with defaults=%s",
            ctx.entity_id,
            existing_adv,
        )

        return self.async_show_form(
            step_id="advanced",
            data_schema=vol.Schema(fields),
            errors=errors,
            last_step=False,
            description_placeholders={
                "trv": ctx.entity_id or "-",
                "docs_url": CONFIG_WALKTHROUGH_URL,
            },
        )

    def _in_use_abort(
        self, heaters: Iterable[str], control_thermostat: str | None = None
    ) -> config_entries.ConfigFlowResult | None:
        """Return the abort for a climate another entry has, if any."""
        in_use = _in_use_placeholders(self.hass, heaters, None)
        if not in_use and (
            other_role := _other_role_placeholders(
                self.hass, heaters, control_thermostat, None
            )
        ):
            in_use = other_role[1]
        if in_use:
            return self.async_abort(
                reason="trv_in_use", description_placeholders=in_use
            )
        return None

    async def _accept_user_submission(
        self,
        submission: Mapping[str, object],
        *,
        base: Mapping[str, object],
        errors: dict[str, str],
        placeholders: dict[str, str],
    ) -> tuple[_UserDraft, config_entries.ConfigFlowResult | None]:
        """Store a new entry's room settings and build the drafts of its TRVs.

        Return the room settings the entry stores, and the abort when a TRV
        is controlled by another entry. An invalid submission fills ``errors``
        and builds no draft.
        """
        normalized = _normalize_user_submission(
            submission,
            mode="create",
            base=base,
            errors=errors,
            system_unit=self.hass.config.units.temperature_unit,
        )
        settings = _merged_settings(base, normalized)
        self.data = settings
        self._user_draft = normalized
        _LOGGER.debug("ConfigFlow user step normalized data: %s", settings)
        heaters = normalized[CONF_THERMOSTAT]
        _user_submission_errors(self.hass, normalized, errors, placeholders)
        if errors:
            return normalized, None
        if abort := self._in_use_abort(heaters, normalized[CONF_CONTROL_THERMOSTAT]):
            return normalized, abort
        self.trv_bundle, settings[CONF_MODEL] = await _new_trv_bundle(self, heaters)
        _LOGGER.debug("ConfigFlow user step built trv bundle: %s", self.trv_bundle)
        return normalized, None

    @override
    async def async_step_user(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Show the setup mode menu, or handle a submission of the user form."""
        if user_input is None:
            return await self.async_step_menu()
        return await self.async_step_full(user_input)

    async def async_step_menu(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Offer the setup modes, the quick one first."""
        return self.async_show_menu(
            step_id="menu", menu_options=[mode.value for mode in SetupMode]
        )

    async def async_step_quick(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Ask for the devices and the room, and derive every TRV's settings."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            flat_input = _flat_quick_submission(user_input)
            room = _quick_room(flat_input)
            draft, abort = await self._accept_user_submission(
                flat_input
                | {CONF_PRESETS: list(_NEW_ENTRY_PRESETS)}
                | _room_settings_submission(
                    room_settings(room), self.hass.config.units.temperature_unit
                ),
                base={},
                errors=errors,
                placeholders=placeholders,
            )
            if abort:
                return abort
            if not errors:
                chosen: list[tuple[str, QuickTrvSettings]] = []
                for trv in self.trv_bundle:
                    facts = await _quick_trv_facts(self, trv)
                    settings = trv_settings(room, facts)
                    trv.advanced = _advanced_draft(settings)
                    trv.adapter = None
                    chosen.append((trv.entity_id, settings))
                return await self._show_quick_summary(draft, chosen)

        return self.async_show_form(
            step_id=SetupMode.QUICK.value,
            data_schema=self.add_suggested_values_to_schema(
                _quick_schema(_better_thermostat_climates(self.hass)),
                {QUICK_SENSORS_SECTION: _entity_prefill(self.hass)}
                if user_input is None
                else user_input,
            ),
            errors=errors,
            last_step=False,
            description_placeholders={
                "docs_url": CONFIG_WALKTHROUGH_URL,
                **placeholders,
            },
        )

    def _apply_quick_confirm_input(self, user_input: dict[str, object] | None) -> None:
        """Apply the room-behavior learning option from the quick confirm step."""
        if user_input and user_input.get(CONF_PREDICTIVE_DISTURBANCE):
            for trv in self.trv_bundle:
                assert trv.advanced is not None
                trv.advanced[CONF_PREDICTIVE_DISTURBANCE] = True

    async def async_step_quick_confirm(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Create the entry the quick step's summary showed."""
        self._apply_quick_confirm_input(user_input)
        return await self._create_entry()

    async def async_step_quick_confirm_no_off_mode(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Create the entry the quick step's summary showed."""
        self._apply_quick_confirm_input(user_input)
        return await self._create_entry()

    async def _show_quick_summary(
        self, draft: _UserDraft, chosen: list[tuple[str, QuickTrvSettings]]
    ) -> config_entries.ConfigFlowResult:
        """Show what the quick step chose, and name the TRVs without an off mode."""
        labels = await translation.async_get_translations(
            self.hass, self.hass.config.language, "selector", [DOMAIN]
        )
        placeholders = _quick_summary(
            draft, chosen, labels, self.hass.config.units.temperature_unit
        )
        uses_mpc_v2 = any(
            settings.calibration_mode is CalibrationMode.MPC_V2_CALIBRATION
            for _, settings in chosen
        )
        step_id = "quick_confirm"
        if without_off_mode := _trvs_without_off_mode(chosen):
            step_id = "quick_confirm_no_off_mode"
            placeholders["trv_without_off_mode"] = ", ".join(
                f"`{entity_id}`" for entity_id in without_off_mode
            )
        return self.async_show_form(
            step_id=step_id,
            data_schema=_quick_confirm_schema() if uses_mpc_v2 else None,
            description_placeholders=placeholders,
        )

    async def async_step_full(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Show the user form, or handle its submission."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        current = self.data or {}

        if user_input is not None:
            _LOGGER.debug("ConfigFlow user step received input: %s", user_input)
            _draft, abort = await self._accept_user_submission(
                user_input, base=current, errors=errors, placeholders=placeholders
            )
            if abort:
                return abort
            if not errors:
                return await self.async_step_advanced(None, self.trv_bundle[0])

        fields = _build_user_fields(
            mode="create",
            current=_entity_prefill(self.hass) if self.data is None else self.data,
            user_input=user_input,
            system_unit=self.hass.config.units.temperature_unit,
            excluded_climates=_better_thermostat_climates(self.hass),
        )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(fields),
            errors=errors,
            last_step=False,
            description_placeholders={
                "docs_url": CONFIG_WALKTHROUGH_URL,
                **placeholders,
            },
        )


SETTINGS_WITHOUT_A_FORM_FIELD: Final[tuple[str, ...]] = (
    CONF_AIRING_TEMPERATURE_DROP,
    CONF_BOOST_DURATION_MINUTES,
    CONF_SLEEP_VALVE_TOLERANCE,
)


def _with_current_fieldless_settings(
    options: Mapping[str, object], stored: Mapping[str, object]
) -> dict[str, object]:
    """Return ``options`` with the settings no form shows as ``stored`` has them.

    The options flow reads the entry in its first step and writes it in the
    last. A setting without a form field can change in between, through its
    number for example, and the user submitted no word on it. One that
    ``stored`` does not carry is left out.
    """
    current = dict(options)
    for key in SETTINGS_WITHOUT_A_FORM_FIELD:
        if key in stored:
            current[key] = stored[key]
        else:
            current.pop(key, None)
    return current


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Handle a option flow for a config entry."""

    def __init__(self, config_entry: BetterThermostatConfigEntry) -> None:
        """Initialize options flow."""
        self.i = 0
        self.trv_bundle: list[_TrvDraft] = []
        self.device_name = ""
        self._last_step = False
        # The entry's settings with the user step's written over them, with
        # the thermostats as entity ids.
        self.updated_config: dict[str, object] = {}
        self._active_trv: _TrvDraft | None = None
        # Do not set `self.config_entry` directly; store in a private attribute
        # to avoid deprecated behavior. The framework will set `config_entry` on
        # the options flow object as needed.
        self._config_entry = config_entry
        super().__init__()

    async def async_step_init(
        self, _user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the options."""
        return await self.async_step_user()

    async def async_step_advanced(
        self, user_input: dict[str, object] | None = None, trv: _TrvDraft | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the advanced options."""
        if trv is None:
            trv = self._active_trv
        # The step is entered with a TRV and submitted for the one it showed.
        assert trv is not None

        self._active_trv = trv
        ctx = await _prepare_advanced_context(self, trv)
        existing_adv = trv.stored_advanced()
        _LOGGER.debug(
            "OptionsFlow advanced step called (index=%s, trv=%s) with user_input=%s",
            self.i,
            ctx.entity_id,
            user_input,
        )

        errors: dict[str, str] = {}
        if user_input is not None:
            advanced_data = _normalize_advanced_submission(
                user_input,
                default_calibration=ctx.default_calibration,
                default_calibration_mode=ctx.default_calibration_mode,
                homematic=ctx.homematic,
                ramses=trv.integration == "ramses_cc",
                has_auto=ctx.has_auto,
                stored=existing_adv or {},
            )
            errors = _bound_sensor_errors(ctx, advanced_data) | _valve_only_errors(
                ctx, advanced_data
            )
            if not errors:
                _LOGGER.debug(
                    "OptionsFlow advanced step storing data for %s (index %s): %s",
                    trv.entity_id,
                    self.i,
                    advanced_data,
                )
                self.trv_bundle[self.i].advanced = advanced_data
                self.trv_bundle[self.i].adapter = None

                self.i += 1

                if len(self.trv_bundle) > self.i:
                    self._active_trv = None
                    return await self.async_step_advanced(None, self.trv_bundle[self.i])

                options = _with_current_fieldless_settings(
                    _stored_settings(self.updated_config, self.trv_bundle),
                    entry_settings(self._config_entry),
                )
                _LOGGER.debug("Updated config: %s", options)
                _LOGGER.debug(
                    "OptionsFlow writing heater bundle: %s", options[CONF_THERMOSTAT]
                )

                # Another entry can have taken a thermostat this one gains while
                # the forms were open, so the check runs again with nothing
                # awaited before the write.
                taken = self._taken_elsewhere(
                    [configured.entity_id for configured in self.trv_bundle],
                    options.get(CONF_CONTROL_THERMOSTAT),
                )
                if taken:
                    self.i = 0
                    self.trv_bundle = []
                    self._active_trv = None
                    return self._show_user_form(
                        options, {taken[0]: "trv_in_use"}, taken[1]
                    )

                # The comparison reads the entry as stored, so it runs before the
                # write; the signal goes out only once the write has happened.
                algorithms_changed = self._calibration_algorithms_changed(options)

                # The whole configuration lives in the entry's options. The data
                # is emptied in the same update, so an entry 1.9 saved last, whose
                # settings are in its data, is written - and so reloaded - once
                # rather than twice.
                self.hass.config_entries.async_update_entry(
                    self._config_entry, data={}, options=options
                )
                if (
                    self._config_entry.state
                    is config_entries.ConfigEntryState.SETUP_ERROR
                ):
                    # The update listener that reloads the entry on a write is
                    # registered by a setup that succeeded, so an entry whose
                    # setup failed is set up again here, with the settings just
                    # written.
                    self.hass.config_entries.async_schedule_reload(
                        self._config_entry.entry_id
                    )
                if algorithms_changed:
                    # Dynamic entity management adds and removes algorithm sensors.
                    async_dispatcher_send(
                        self.hass,
                        SIGNAL_CONFIG_CHANGED.format(self._config_entry.entry_id),
                    )
                self._active_trv = None
                # The options are written above already; finishing the flow with
                # the same options leaves the entry unchanged and reloads nothing.
                name = options.get(CONF_NAME)
                return self.async_create_entry(
                    title=name if isinstance(name, str) else None, data=options
                )

        fields = _build_advanced_fields(
            sources=(user_input, existing_adv),
            default_calibration=ctx.default_calibration,
            default_calibration_mode=ctx.default_calibration_mode,
            homematic=ctx.homematic,
            ramses=trv.integration == "ramses_cc",
            has_auto=ctx.has_auto,
            channels=ctx.channels,
            system_unit=self.hass.config.units.temperature_unit,
            bound_sensor=ctx.bound_sensor,
        )
        _LOGGER.debug(
            "OptionsFlow advanced step showing form for trv=%s with defaults=%s",
            ctx.entity_id,
            existing_adv,
        )
        self.device_name = "-"
        self._last_step = self.i == len(self.trv_bundle) - 1

        return self.async_show_form(
            step_id="advanced",
            data_schema=vol.Schema(fields),
            errors=errors,
            last_step=self._last_step,
            description_placeholders={
                "trv": ctx.entity_id or "-",
                "docs_url": CONFIG_WALKTHROUGH_URL,
            },
        )

    async def async_step_user(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the user step."""
        errors: dict[str, str] = {}
        in_use_placeholders: dict[str, str] = {}
        if user_input is not None:
            _LOGGER.debug("OptionsFlow user step received input: %s", user_input)
            stored_settings: Mapping[str, object] = entry_settings(self._config_entry)
            normalized = _normalize_user_submission(
                user_input,
                mode="update",
                base=stored_settings,
                errors=errors,
                system_unit=self.hass.config.units.temperature_unit,
            )
            self.updated_config = _merged_settings(stored_settings, normalized)
            _LOGGER.debug(
                "OptionsFlow user step normalized data: %s", self.updated_config
            )
            heaters = normalized[CONF_THERMOSTAT]
            # The room sensor is required, but in this form it is optional so
            # the stored one can be pre-filled; an emptied selector arrives as
            # a missing key.
            if not normalized[CONF_TEMPERATURE_SENSOR]:
                errors[CONF_TEMPERATURE_SENSOR] = "no_sensor"
            in_use = self._in_use_placeholders(heaters)
            if in_use:
                errors[CONF_THERMOSTAT] = "trv_in_use"
                in_use_placeholders = in_use
            unknown = _unknown_placeholders(
                self.hass, heaters, kept=trv_entity_ids(self._config_entry)
            )
            if unknown:
                errors[CONF_THERMOSTAT] = "trv_not_found"
                in_use_placeholders = unknown
            _report_unusable_climates(
                self.hass,
                errors,
                in_use_placeholders,
                heaters=heaters,
                cooler=normalized[CONF_COOLER],
                control_thermostat=normalized[CONF_CONTROL_THERMOSTAT],
                kept=self._kept_climates(),
            )
            if not errors and (
                taken := self._taken_elsewhere(
                    heaters, normalized[CONF_CONTROL_THERMOSTAT]
                )
            ):
                errors[taken[0]] = "trv_in_use"
                in_use_placeholders = taken[1]

            if not errors:
                self.trv_bundle = []

                # The stored thermostats by entity id.
                existing_trvs = _stored_thermostats(
                    entry_settings(self._config_entry).get(CONF_THERMOSTAT)
                )

                for entity_id in heaters:
                    if entity_id in existing_trvs:
                        self.trv_bundle.append(
                            await _stored_trv_draft(
                                self, entity_id, existing_trvs[entity_id]
                            )
                        )
                    else:
                        # This is a new TRV added during edit
                        draft, _model = await _new_trv_draft(self, entity_id)
                        self.trv_bundle.append(draft)

                _LOGGER.debug(
                    "OptionsFlow user step built trv bundle: %s", self.trv_bundle
                )

                if self.trv_bundle:
                    return await self.async_step_advanced(None, self.trv_bundle[0])

                errors[CONF_THERMOSTAT] = "no_heater"

        return self._show_user_form(
            entry_settings(self._config_entry), errors, in_use_placeholders, user_input
        )

    def _in_use_placeholders(
        self, trv_entity_ids_to_check: Iterable[str]
    ) -> dict[str, str] | None:
        """Name a thermostat this entry gains that another entry controls.

        A thermostat belongs to one entry. An overlap the entry already has is
        left alone; only a thermostat it gains is checked.
        """
        return _in_use_placeholders(
            self.hass,
            trv_entity_ids_to_check,
            self._config_entry.entry_id,
            kept=trv_entity_ids(self._config_entry),
        )

    def _taken_elsewhere(
        self, heaters: Iterable[str], control_thermostat: object
    ) -> tuple[str, dict[str, str]] | None:
        """Name a climate this entry gains that another entry has, and its field.

        That is a thermostat another entry controls, or a climate another
        entry has in the other role.
        """
        in_use = self._in_use_placeholders(heaters)
        if in_use:
            return CONF_THERMOSTAT, in_use
        return _other_role_placeholders(
            self.hass,
            heaters,
            control_thermostat if isinstance(control_thermostat, str) else None,
            self._config_entry.entry_id,
            kept=self._kept_climates(),
        )

    def _kept_climates(self) -> list[str]:
        """Return the thermostats and the cooler the entry drives already."""
        settings = entry_settings(self._config_entry)
        others = (settings.get(CONF_COOLER), settings.get(CONF_CONTROL_THERMOSTAT))
        return [
            *trv_entity_ids(self._config_entry),
            *(entity_id for entity_id in others if isinstance(entity_id, str)),
        ]

    def _show_user_form(
        self,
        current: Mapping[str, object],
        errors: dict[str, str],
        placeholders: Mapping[str, str],
        user_input: Mapping[str, object] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Show the user step prefilled from ``current`` and ``user_input``."""
        # A Better Thermostat climate the entry drives already stays
        # selectable, so the form can be submitted and name the problem.
        kept = set(self._kept_climates())
        fields = _build_user_fields(
            mode="update",
            current=current,
            user_input=user_input,
            system_unit=self.hass.config.units.temperature_unit,
            excluded_climates=[
                entity_id
                for entity_id in _better_thermostat_climates(self.hass)
                if entity_id not in kept
            ],
        )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(fields),
            errors=errors,
            last_step=False,
            description_placeholders={
                "docs_url": CONFIG_WALKTHROUGH_URL,
                **placeholders,
            },
        )

    def _calibration_algorithms_changed(self, options: Mapping[str, object]) -> bool:
        """Return whether ``options`` change the set of calibration algorithms."""
        old_algorithms = self._get_active_algorithms(entry_settings(self._config_entry))
        new_algorithms = self._get_active_algorithms(options)

        if old_algorithms != new_algorithms:
            algorithms_added = new_algorithms - old_algorithms
            algorithms_removed = old_algorithms - new_algorithms

            _LOGGER.info(
                "Better Thermostat %s: Calibration algorithms changed. Added: %s, Removed: %s",
                options.get(CONF_NAME, "unknown"),
                [alg.value for alg in algorithms_added],
                [alg.value for alg in algorithms_removed],
            )
            return True
        return False

    @staticmethod
    def _get_active_algorithms(config: Mapping[str, object]) -> set[CalibrationMode]:
        """Get set of calibration algorithms currently in use by any TRV."""
        thermostats = config.get(CONF_THERMOSTAT)
        if not isinstance(thermostats, list):
            return set()

        active_algorithms: set[CalibrationMode] = set()
        for trv in thermostats:
            if not is_json_object(trv):
                continue
            advanced = trv.get("advanced", {})
            if not is_json_object(advanced):
                continue
            calibration_mode = configured_calibration_mode(advanced)
            if calibration_mode is not None:
                active_algorithms.add(calibration_mode)

        return active_algorithms


def _stored_thermostats(value: object) -> dict[str, Mapping[str, object]]:
    """Return the thermostats an entry stores, by entity id."""
    if not isinstance(value, list):
        return {}
    return {
        entity_id: trv
        for trv in value
        if is_json_object(trv)
        and isinstance(entity_id := trv.get("trv"), str)
        and entity_id
    }
