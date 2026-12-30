"""Better Thermostat Number Platform."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from typing import TYPE_CHECKING, Final, override

from homeassistant.components.climate.const import (
    PRESET_ACTIVITY,
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    HVACMode,
)
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, Platform, UnitOfTemperature, UnitOfTime
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util.unit_conversion import TemperatureConverter

from . import BetterThermostatConfigEntry, LiveSetting, store_live_setting
from .climate import _supersede_held_reports
from .core.target_change import ChangeCause
from .entity import (
    ControlsOneTrv,
    FollowsThermostat,
    RestoresLastAvailableState,
    TrvNamedEntity,
    current_trv_name,
    remove_unclaimed_registry_entries,
)
from .tracked_entities import PidNumberRef, PresetNumberRef
from .utils.absence import follow_preset_temperature
from .utils.calibration.pid import (
    DEFAULT_PID_KD,
    DEFAULT_PID_KI,
    DEFAULT_PID_KP,
    PID_GAIN_LIMITS,
    PidGain,
    build_pid_key,
    build_pid_loop_key,
    pid_bucket_prefix,
    pid_gain_in_use,
    pid_loop_state,
    set_pid_gain,
)
from .utils.command_context import call_context, pass_call_context
from .utils.const import (
    CONF_AIRING_TEMPERATURE_DROP,
    CONF_BOOST_DURATION_MINUTES,
    CONF_OFF_TEMPERATURE,
    CONF_SLEEP_VALVE_TOLERANCE,
    CONF_TOLERANCE,
    MAX_AIRING_TEMPERATURE_DROP_KELVIN,
    MAX_BOOST_DURATION_MINUTES,
    MAX_SLEEP_VALVE_TOLERANCE_KELVIN,
    MIN_AIRING_TEMPERATURE_DROP_KELVIN,
    MIN_SLEEP_VALVE_TOLERANCE_KELVIN,
    CalibrationMode,
    CalibrationOutput,
)
from .utils.helpers import (
    async_normalize_bt_entity_ids,
    configured_calibration_mode,
    configured_calibration_output,
    convert_to_float_celsius,
    get_cool_temperature_range,
    get_heat_temperature_range,
)
from .utils.scheduler import request_control_cycle
from .utils.target_changes import change_cause

if TYPE_CHECKING:
    from .climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# Every entity is pushed and none polls; actions are not limited per platform.
PARALLEL_UPDATES = 0

_PRESET_TRANSLATION_KEYS = {
    PRESET_ECO: "preset_eco",
    PRESET_AWAY: "preset_away",
    PRESET_BOOST: "preset_boost",
    PRESET_COMFORT: "preset_comfort",
    PRESET_HOME: "preset_home",
    PRESET_SLEEP: "preset_sleep",
    PRESET_ACTIVITY: "preset_activity",
}
# With a cooler configured the heating preset becomes the lower bound of a
# range, so it needs its own name next to the cooling preset upper bound.
_PRESET_MIN_TRANSLATION_KEYS = {
    preset: f"{key}_min" for preset, key in _PRESET_TRANSLATION_KEYS.items()
}
_PRESET_MAX_TRANSLATION_KEYS = {
    preset: f"{key}_max" for preset, key in _PRESET_TRANSLATION_KEYS.items()
}


@dataclass(frozen=True, slots=True)
class _GainSetting:
    """What the number of one PID gain offers.

    Attributes
    ----------
    minimum, maximum : float
        The range the number offers, the one the controller keeps a stored
        gain to.
    step : float
        The step the number moves in.
    default : float
        The value the number shows before the gain has been learned or set.
    """

    minimum: float
    maximum: float
    step: float
    default: float


_PID_GAIN_SETTINGS: Final[dict[PidGain, _GainSetting]] = {
    "kp": _GainSetting(*PID_GAIN_LIMITS["kp"], step=0.1, default=DEFAULT_PID_KP),
    "ki": _GainSetting(*PID_GAIN_LIMITS["ki"], step=0.001, default=DEFAULT_PID_KI),
    "kd": _GainSetting(*PID_GAIN_LIMITS["kd"], step=1.0, default=DEFAULT_PID_KD),
}


# The outdoor thresholds the thermostat reads as one, in the system unit: it
# ignores a stored threshold outside -100 to 150, and the options flow stores
# whole degrees.
_OFF_TEMPERATURE_MIN: Final = -99.0
_OFF_TEMPERATURE_MAX: Final = 149.0
_OFF_TEMPERATURE_STEP: Final = 1.0

# The widest tolerance the number offers, in kelvin. The thermostat reads a
# wider one too but warns that it makes the control sluggish.
_TOLERANCE_MAX_KELVIN: Final = 10.0
_TOLERANCE_STEP: Final = 0.1

_AIRING_DROP_STEP_KELVIN: Final = 0.5
_BOOST_DURATION_STEP_MINUTES: Final = 5


def _is_usable_setting(
    bt_climate: BetterThermostat, value: float, setting: str
) -> bool:
    """Return whether ``value`` is a finite number, and warn when it is not.

    ``number.set_value`` accepts ``nan``, and every comparison with NaN is
    false, so it passes Home Assistant's range check and every clamp of the
    setting it lands in. It is refused before anything is stored.
    """
    if math.isfinite(value):
        return True
    _LOGGER.warning(
        "Better Thermostat %s: %s is not a usable %s, keeping the current value",
        bt_climate.device_name,
        value,
        setting,
    )
    return False


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BetterThermostatConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Better Thermostat numbers."""
    bt_climate = entry.runtime_data.climate
    if not bt_climate:
        _LOGGER.warning(
            "Better Thermostat climate entity not found for entry %s. "
            "Numbers will not be added.",
            entry.entry_id,
        )
        return

    numbers: list[NumberEntity] = []
    preset_unique_ids: dict[str, PresetNumberRef] = {}
    pid_unique_ids: dict[str, PidNumberRef] = {}
    # Create number entities for each preset mode (except NONE)
    _LOGGER.debug(
        "Better Thermostat Number: Found preset modes: %s", bt_climate.preset_modes
    )
    has_heater = len(bt_climate.real_trvs) > 0
    has_cooler = bt_climate.cooler_entity_id is not None
    for preset_mode in bt_climate.preset_modes:
        if preset_mode == PRESET_NONE:
            continue
        if has_heater:
            numbers.append(BetterThermostatPresetNumber(bt_climate, preset_mode))
            preset_unique_ids[
                BetterThermostatPresetNumber.build_unique_id(
                    bt_climate.unique_id, preset_mode
                )
            ] = PresetNumberRef(preset_mode)
        if has_cooler:
            numbers.append(BetterThermostatPresetCoolNumber(bt_climate, preset_mode))
            preset_unique_ids[
                BetterThermostatPresetCoolNumber.build_unique_id(
                    bt_climate.unique_id, preset_mode
                )
            ] = PresetNumberRef(preset_mode)

    # Create PID numbers for each TRV if PID calibration is enabled
    has_multiple_trvs = len(bt_climate.all_trvs) > 1
    for trv_config in bt_climate.all_trvs:
        trv_entity_id = trv_config.get("trv")
        if not trv_entity_id:
            continue

        advanced = trv_config.get("advanced", {})
        calibration_mode = configured_calibration_mode(advanced)
        calibration_output = configured_calibration_output(advanced)

        if calibration_mode == CalibrationMode.PID_CALIBRATION:
            for gain in _PID_GAIN_SETTINGS:
                numbers.append(
                    BetterThermostatPIDNumber(
                        bt_climate, trv_entity_id, gain, has_multiple_trvs
                    )
                )
                pid_unique_ids[
                    BetterThermostatPIDNumber.build_unique_id(
                        bt_climate.unique_id, trv_entity_id, gain
                    )
                ] = PidNumberRef(trv_entity_id, gain)

        if calibration_output == CalibrationOutput.DIRECT_VALVE_BASED:
            numbers.append(
                BetterThermostatValveMaxOpeningNumber(
                    bt_climate, trv_entity_id, has_multiple_trvs
                )
            )

    unit = hass.config.units.temperature_unit
    if bt_climate.outdoor_sensor_entity_id or bt_climate.weather_entity_id:
        numbers.append(BetterThermostatOffTemperatureNumber(bt_climate, entry, unit))
    numbers.append(BetterThermostatToleranceNumber(bt_climate, entry, unit))
    if bt_climate.window_sensor_entity_id is not None:
        numbers.append(
            BetterThermostatAiringTemperatureDropNumber(bt_climate, entry, unit)
        )
    if PRESET_BOOST in bt_climate.preset_modes:
        numbers.append(BetterThermostatBoostDurationNumber(bt_climate, entry))
    if has_heater and PRESET_SLEEP in bt_climate.preset_modes:
        numbers.append(
            BetterThermostatSleepValveToleranceNumber(bt_climate, entry, unit)
        )
    if has_heater:
        numbers.append(BetterThermostatTargetOffsetNumber(bt_climate, unit))

    # Track created number entities for cleanup
    tracked = entry.runtime_data.tracked_entities
    tracked.preset_numbers = preset_unique_ids
    tracked.pid_numbers = pid_unique_ids

    _LOGGER.debug(
        "Better Thermostat %s: Created %d preset and %d PID number entities",
        bt_climate.device_name,
        len(preset_unique_ids),
        len(pid_unique_ids),
    )

    remove_unclaimed_registry_entries(
        er.async_get(hass),
        entry,
        Platform.NUMBER,
        (number.unique_id for number in numbers),
        bt_climate,
    )
    async_normalize_bt_entity_ids(hass, entry, Platform.NUMBER)
    async_add_entities(numbers)


class BetterThermostatTargetOffsetNumber(
    FollowsThermostat, NumberEntity, RestoreEntity
):
    """The temperature difference applied to the internal heating target."""

    _attr_has_entity_name = True
    _attr_translation_key = "target_offset"
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_step = 0.1

    def __init__(self, bt_climate: BetterThermostat, unit: UnitOfTemperature) -> None:
        """Initialize the offset number in the system temperature unit."""
        self._bt_climate = bt_climate
        self._attr_unique_id = f"{bt_climate.unique_id}_target_offset"
        self._attr_native_unit_of_measurement = unit
        self._per_kelvin = 1.8 if unit == UnitOfTemperature.FAHRENHEIT else 1.0
        self._attr_native_min_value = -10.0 * self._per_kelvin
        self._attr_native_max_value = 10.0 * self._per_kelvin

    @property
    @override
    def device_class(self) -> NumberDeviceClass:
        """Return the temperature difference device class."""
        return NumberDeviceClass.TEMPERATURE_DELTA

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the thermostat's device information."""
        return self._bt_climate.device_info

    @property
    @override
    def native_value(self) -> float:
        """Return the offset in the system temperature unit."""
        return round(self._bt_climate.target_offset * self._per_kelvin, 2)

    @override
    async def _async_restore(self) -> None:
        """Restore the last valid offset and request a control cycle."""
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        try:
            value = float(last_state.state)
        except TypeError, ValueError:
            return
        if (
            last_state.attributes.get("unit_of_measurement")
            == UnitOfTemperature.FAHRENHEIT
        ):
            value /= 1.8
        self._apply_offset(value)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the offset and request a new control cycle."""
        self._apply_offset(value / self._per_kelvin, origin=call_context(self))

    def _apply_offset(self, value: float, *, origin: Context | None = None) -> None:
        """Apply a finite, in-range offset in kelvin.

        ``origin`` is the call that sets it, which the control cycle the
        offset asks for answers; a restored offset answers none.
        """
        if not _is_usable_setting(self._bt_climate, value, "target offset"):
            return
        if not -10.0 <= value <= 10.0:
            return
        if self._bt_climate.target_offset == value:
            return
        self._bt_climate.target_offset = value
        self._bt_climate.last_user_change_monotonic = self._bt_climate.clock.monotonic()
        _supersede_held_reports(self._bt_climate, snapshot_setpoints=True)
        if (
            not self._bt_climate.startup_running
            and self._bt_climate.bt_hvac_mode != HVACMode.OFF
        ):
            request_control_cycle(self._bt_climate, origin=origin)
        self.async_write_ha_state()
        self._bt_climate.async_write_ha_state()


class BetterThermostatPresetNumber(FollowsThermostat, NumberEntity, RestoreEntity):
    """Representation of a Better Thermostat Preset Temperature Number."""

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    @staticmethod
    def build_unique_id(bt_unique_id: str, preset_mode: str) -> str:
        """Return the unique id of the number for ``preset_mode``."""
        return f"{bt_unique_id}_preset_{preset_mode}"

    def __init__(self, bt_climate: BetterThermostat, preset_mode: str) -> None:
        """Initialize the number."""
        self._bt_climate = bt_climate
        self._preset_mode = preset_mode
        self._attr_unique_id = BetterThermostatPresetNumber.build_unique_id(
            bt_climate.unique_id, preset_mode
        )
        if bt_climate.cooler_entity_id is not None:
            self._attr_translation_key = _PRESET_MIN_TRANSLATION_KEYS[preset_mode]
        else:
            self._attr_translation_key = _PRESET_TRANSLATION_KEYS[preset_mode]

    # NumberEntity types _attr_device_class as NumberDeviceClass | None and the
    # Entity base reached through FollowsThermostat and RestoreEntity as
    # str | None, so no assignment to it satisfies both; the property is
    # declared by NumberEntity alone.
    @property
    @override
    def device_class(self) -> NumberDeviceClass:
        """Return the temperature device class."""
        return NumberDeviceClass.TEMPERATURE

    # The range is the thermostat's heating channel and the step is the
    # thermostat's. Its startup resolves them from the device, which on a boot
    # runs after this entity is built, so they are read from the thermostat
    # and republished with its state.
    @property
    @override
    def native_min_value(self) -> float:
        """Return the lowest heating temperature the preset can hold."""
        return get_heat_temperature_range(self._bt_climate)[0]

    @property
    @override
    def native_max_value(self) -> float:
        """Return the highest heating temperature the preset can hold."""
        return get_heat_temperature_range(self._bt_climate)[1]

    @property
    @override
    def native_step(self) -> float:
        """Return the step the thermostat's setpoint moves in.

        Home Assistant converts this number's value and range into the system
        unit but publishes its step as given, so the step is the one of the
        system unit, as the climate entity publishes it.
        """
        return self._bt_climate.target_temperature_step or 0.1

    @override
    async def _async_restore(self) -> None:
        """Restore the preset's temperature and the target it stands for."""
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in (None, "unknown", "unavailable"):
            return
        # ``last_state.state`` is in HA's display unit, not the native
        # Celsius; normalise via the saved ``unit_of_measurement``.
        saved_unit = last_state.attributes.get("unit_of_measurement")
        val_celsius = convert_to_float_celsius(
            last_state.state,
            self._bt_climate.device_name,
            "BetterThermostatPresetNumber._async_restore",
            unit_of_measurement=saved_unit,
        )
        if val_celsius is None:
            return
        self._bt_climate.preset_mgr.update_temperature(self._preset_mode, val_celsius)
        _LOGGER.debug(
            "Restored preset %s to %s°C from number entity state (saved unit=%s)",
            self._preset_mode,
            val_celsius,
            saved_unit,
        )
        # The climate entity picks the active preset's target while this
        # platform is still being set up, so a value restored here for the
        # active preset has to be pushed onto the target it already chose. It
        # goes in the way the startup restore puts a stored target back —
        # bounded, and past the manual-change check, which reads a target that
        # differs from the preset's own temperature as the user overriding the
        # preset and switches the preset off.
        if (
            not follow_preset_temperature(self._bt_climate, self._preset_mode, None)
            and self._bt_climate.preset_mode == self._preset_mode
        ):
            bounded = self._bt_climate._bound_target_to_range(val_celsius)
            if self._bt_climate.heat_target_temperature != bounded:
                self._bt_climate.heat_target_temperature = bounded
                if self._bt_climate.bt_hvac_mode != HVACMode.OFF:
                    request_control_cycle(self._bt_climate)
        # The thermostat state carries the preset map a restart restores from,
        # so the restored value is published whether or not it moved the target.
        self._bt_climate.async_write_ha_state()

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info

    @property
    @override
    def native_value(self) -> float | None:
        """Return the value of the number."""
        return self._bt_climate.preset_mgr.get_temperature(self._preset_mode)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        if not _is_usable_setting(
            self._bt_climate, value, f"{self._preset_mode} preset temperature"
        ):
            return
        # Update the storage in the climate entity
        self._bt_climate.preset_mgr.update_temperature(self._preset_mode, value)

        # If this preset is currently active, update the target temperature immediately
        if (
            not follow_preset_temperature(
                self._bt_climate, self._preset_mode, call_context(self)
            )
            and self._bt_climate.preset_mode == self._preset_mode
        ):
            pass_call_context(self, self._bt_climate)
            with change_cause(
                self._bt_climate,
                ChangeCause.PRESET_TEMPERATURE,
                origin=call_context(self),
            ):
                await self._bt_climate.async_set_temperature(temperature=value)

        self.async_write_ha_state()
        # Force update of climate entity state to persist the new preset temperature in attributes
        self._bt_climate.async_write_ha_state()


class BetterThermostatPresetCoolNumber(BetterThermostatPresetNumber):
    """Representation of a cooling preset temperature number.

    This entity exposes the high target temperature for a single preset when a
    cooler is configured. Stored values are kept in the owning climate entity
    and are applied immediately when the represented preset is active.
    """

    @staticmethod
    @override
    def build_unique_id(bt_unique_id: str, preset_mode: str) -> str:
        """Return the unique id of the cooling number for ``preset_mode``."""
        return f"{bt_unique_id}_preset_{preset_mode}_cool"

    def __init__(self, bt_climate: BetterThermostat, preset_mode: str) -> None:
        """Initialize the cooling preset number.

        Parameters
        ----------
        bt_climate
            Better Thermostat climate entity that owns the preset settings.
        preset_mode
            Preset mode represented by this number entity.
        """
        super().__init__(bt_climate, preset_mode)
        self._attr_unique_id = BetterThermostatPresetCoolNumber.build_unique_id(
            bt_climate.unique_id, preset_mode
        )
        self._attr_translation_key = _PRESET_MAX_TRANSLATION_KEYS[preset_mode]

    @override
    async def _async_restore(self) -> None:
        """Restore the last persisted cooling preset value.

        The restored Home Assistant state is converted to Celsius before it is
        stored in the climate entity's cooling preset map.

        Returns
        -------
        None
            This method only updates internal state.
        """
        # The heating number restores into preset_mgr, this one into the
        # cooling map, so the inherited restore is not called.
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in (None, "unknown", "unavailable"):
            return
        saved_unit = last_state.attributes.get("unit_of_measurement")
        val_celsius = convert_to_float_celsius(
            last_state.state,
            self._bt_climate.device_name,
            "BetterThermostatPresetCoolNumber._async_restore",
            unit_of_measurement=saved_unit,
        )
        if val_celsius is None:
            return
        self._bt_climate._preset_cool_temperatures[self._preset_mode] = val_celsius
        _LOGGER.debug(
            "Restored cool preset %s to %s°C from number entity state (saved unit=%s)",
            self._preset_mode,
            val_celsius,
            saved_unit,
        )

    @property
    @override
    def native_min_value(self) -> float:
        """Return the lowest cooling temperature the preset can hold."""
        return get_cool_temperature_range(self._bt_climate)[0]

    @property
    @override
    def native_max_value(self) -> float:
        """Return the highest cooling temperature the preset can hold."""
        return get_cool_temperature_range(self._bt_climate)[1]

    @property
    @override
    def native_value(self) -> float | None:
        """Return the configured cooling temperature for this preset.

        Returns
        -------
        float | None
            Cooling temperature in Celsius, or ``None`` if no value is stored.
        """
        return self._bt_climate._preset_cool_temperatures.get(self._preset_mode)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the cooling temperature for this preset.

        Parameters
        ----------
        value
            Requested cooling preset temperature in Celsius.

        Returns
        -------
        None
            This method stores the preset value and updates the active cooling
            target when this preset is currently selected.
        """
        if not _is_usable_setting(
            self._bt_climate, value, f"{self._preset_mode} cooling preset temperature"
        ):
            return
        cool_value = value
        if (
            self._bt_climate.preset_mode == self._preset_mode
            and value <= self._bt_climate.heat_target_temperature
        ):
            step = self._bt_climate.bt_target_temperature_step or 0.5
            cool_value = self._bt_climate.heat_target_temperature + step

        cool_lower, cool_upper = get_cool_temperature_range(self._bt_climate)
        cool_value = min(cool_upper, max(cool_lower, cool_value))
        self._bt_climate._preset_cool_temperatures[self._preset_mode] = cool_value

        if (
            not follow_preset_temperature(
                self._bt_climate, self._preset_mode, call_context(self)
            )
            and self._bt_climate.preset_mode == self._preset_mode
        ):
            with change_cause(
                self._bt_climate,
                ChangeCause.PRESET_TEMPERATURE,
                origin=call_context(self),
            ):
                self._bt_climate.cool_target_temperature = cool_value
                self._bt_climate._enforce_cool_above_heat()
            # The ordering only moves a cooling target that is set, so it stays set.
            enforced = self._bt_climate.cool_target_temperature
            assert enforced is not None
            self._bt_climate._preset_cool_temperatures[self._preset_mode] = enforced
            if self._bt_climate.bt_hvac_mode != HVACMode.OFF:
                request_control_cycle(self._bt_climate, origin=call_context(self))

        self.async_write_ha_state()
        self._bt_climate.async_write_ha_state()


class BetterThermostatPIDNumber(
    FollowsThermostat, TrvNamedEntity, NumberEntity, RestoreEntity
):
    """Representation of a Better Thermostat PID Parameter Number."""

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    @staticmethod
    def build_unique_id(
        bt_unique_id: str, trv_entity_id: str, parameter: PidGain
    ) -> str:
        """Return the unique id of the number for one TRV's PID gain."""
        return f"{bt_unique_id}_{trv_entity_id}_pid_{parameter}"

    def __init__(
        self,
        bt_climate: BetterThermostat,
        trv_entity_id: str,
        parameter: PidGain,
        show_trv_name: bool = True,
    ) -> None:
        """Initialize the number."""
        self._bt_climate = bt_climate
        self._trv_entity_id = trv_entity_id
        self._parameter = parameter
        self._attr_unique_id = BetterThermostatPIDNumber.build_unique_id(
            bt_climate.unique_id, trv_entity_id, parameter
        )

        if show_trv_name:
            self._attr_translation_key = f"pid_{parameter}"
            self._attr_translation_placeholders = {
                "trv_name": current_trv_name(bt_climate.hass, trv_entity_id)
            }
        else:
            self._attr_translation_key = f"pid_{parameter}_no_trv"

        setting = _PID_GAIN_SETTINGS[parameter]
        self._attr_native_min_value = setting.minimum
        self._attr_native_max_value = setting.maximum
        self._attr_native_step = setting.step

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info

    @property
    @override
    def native_value(self) -> float | None:
        """Return the value of the number."""
        state_mgr = self._bt_climate.state_mgr
        if not self._bt_climate.state_loaded:
            return _PID_GAIN_SETTINGS[self._parameter].default
        return pid_gain_in_use(
            pid_loop_state(
                state_mgr.state.pid,
                build_pid_loop_key(self._bt_climate, self._trv_entity_id),
                build_pid_key(self._bt_climate, self._trv_entity_id),
            ),
            self._parameter,
        )

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        if not _is_usable_setting(
            self._bt_climate, value, f"PID {self._parameter} for {self._trv_entity_id}"
        ):
            return
        state_mgr = self._bt_climate.state_mgr
        if not self._bt_climate.state_loaded:
            _LOGGER.debug(
                "Cannot set PID %s for %s: state manager not ready",
                self._parameter,
                self._trv_entity_id,
            )
            return

        # The TRV's loop entry keeps the value for every target.
        loop_key = build_pid_loop_key(self._bt_climate, self._trv_entity_id)
        loop = pid_loop_state(
            state_mgr.state.pid,
            loop_key,
            build_pid_key(self._bt_climate, self._trv_entity_id),
        )

        _LOGGER.debug(
            "Updating PID %s of %s: %s -> %s",
            self._parameter,
            loop_key,
            pid_gain_in_use(loop, self._parameter),
            value,
        )
        set_pid_gain(loop, self._parameter, value)
        loop.auto_tune = False
        state_mgr.set_pid(loop_key, loop)
        state_mgr.reset_pid_states(pid_bucket_prefix(loop_key))

        self._bt_climate.schedule_save_state()
        self.async_write_ha_state()


class BetterThermostatValveMaxOpeningNumber(
    ControlsOneTrv,
    FollowsThermostat,
    TrvNamedEntity,
    NumberEntity,
    RestoresLastAvailableState,
):
    """Representation of a Better Thermostat Valve Max Opening Number."""

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = "%"

    def __init__(
        self,
        bt_climate: BetterThermostat,
        trv_entity_id: str,
        show_trv_name: bool = True,
    ) -> None:
        """Initialize the number."""
        self._bt_climate = bt_climate
        self._trv_entity_id = trv_entity_id
        self._attr_unique_id = (
            f"{bt_climate.unique_id}_{trv_entity_id}_valve_max_opening"
        )

        if show_trv_name:
            self._attr_translation_key = "valve_max_opening"
            self._attr_translation_placeholders = {
                "trv_name": current_trv_name(bt_climate.hass, trv_entity_id)
            }
        else:
            self._attr_translation_key = "valve_max_opening_no_trv"

        self._attr_native_min_value = 0.0
        self._attr_native_max_value = 100.0
        self._attr_native_step = 1.0

    @override
    async def _async_restore(self) -> None:
        """Restore the limit the valve was last given."""
        last_state = await self.async_get_last_available_state()
        if last_state is not None and last_state.state not in (
            None,
            "unknown",
            "unavailable",
        ):
            try:
                value = float(last_state.state)
                self._set_value(value)
            except TypeError, ValueError:
                pass

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info

    @property
    @override
    def native_value(self) -> float | None:
        """Return the value of the number."""
        return self._get_value()

    def _get_value(self) -> float:
        trv_state = self._bt_climate.real_trvs.get(self._trv_entity_id)
        return trv_state.valve_max_opening if trv_state is not None else 100.0

    def _set_value(self, value: float) -> None:
        trv_state = self._bt_climate.real_trvs.get(self._trv_entity_id)
        if trv_state is None:
            return
        numeric = float(value)
        if not math.isfinite(numeric):
            # Clamping against 0..100 does not remove a non-finite number,
            # it disguises it: NaN and +inf leave the clamp as 100 (the cap
            # stops limiting anything) and -inf as 0 (the valve is held
            # shut). Home Assistant's range check rejects the infinities —
            # `+inf > max_value` holds — but every comparison with NaN is
            # false, so NaN passes it. A restored or internally set value
            # meets no such check at all, which leaves this the last place
            # any of the three can still be recognised as unusable.
            _LOGGER.warning(
                "Better Thermostat %s: %s is not a usable maximum valve "
                "opening for %s, keeping %s %%",
                self._bt_climate.device_name,
                value,
                self._trv_entity_id,
                trv_state.valve_max_opening,
            )
            return
        trv_state.valve_max_opening = max(0.0, min(100.0, numeric))

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        self._set_value(value)
        self.async_write_ha_state()


class BetterThermostatOffTemperatureNumber(FollowsThermostat, NumberEntity):
    """The outdoor temperature at which the thermostat stops heating.

    The value lives in the entry's settings, the ones the options flow edits.
    The number shows the threshold the thermostat runs on and writes a new one
    to the settings, which the thermostat takes without a reload.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "off_temperature"
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = _OFF_TEMPERATURE_MIN
    _attr_native_max_value = _OFF_TEMPERATURE_MAX
    _attr_native_step = _OFF_TEMPERATURE_STEP

    def __init__(
        self,
        bt_climate: BetterThermostat,
        entry: BetterThermostatConfigEntry,
        unit: UnitOfTemperature,
    ) -> None:
        """Initialize the number.

        Parameters
        ----------
        bt_climate : BetterThermostat
            The thermostat the threshold belongs to.
        entry : BetterThermostatConfigEntry
            The config entry the threshold is stored in.
        unit : UnitOfTemperature
            The system unit, the one the threshold is stored in.
        """
        self._bt_climate = bt_climate
        self._entry = entry
        self._unit = unit
        self._attr_unique_id = f"{bt_climate.unique_id}_off_temperature"
        self._attr_native_unit_of_measurement = unit

    # See BetterThermostatPresetNumber.device_class.
    @property
    @override
    def device_class(self) -> NumberDeviceClass:
        """Return the temperature device class."""
        return NumberDeviceClass.TEMPERATURE

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info

    @property
    @override
    def native_value(self) -> float | None:
        """Return the threshold the thermostat runs on, in the system unit."""
        celsius = self._bt_climate.off_temperature
        if celsius is None:
            return None
        return round(
            TemperatureConverter.convert(
                celsius, UnitOfTemperature.CELSIUS, self._unit
            ),
            1,
        )

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Store a new threshold, in whole degrees as the options flow does."""
        if not _is_usable_setting(self._bt_climate, value, "outdoor threshold"):
            return
        store_live_setting(self.hass, self._entry, CONF_OFF_TEMPERATURE, round(value))
        self.async_write_ha_state()


class _TemperatureDifferenceNumber(FollowsThermostat, NumberEntity):
    """A temperature difference that is one of the entry's live settings.

    Home Assistant converts a difference between units as one, without the
    offset of an absolute temperature. Like the outdoor threshold, the value
    lives in the entry's settings and applies without a reload.
    """

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _setting: LiveSetting
    _setting_name: str

    def __init__(
        self,
        bt_climate: BetterThermostat,
        entry: BetterThermostatConfigEntry,
        unit: UnitOfTemperature,
    ) -> None:
        """Initialize the number.

        Parameters
        ----------
        bt_climate : BetterThermostat
            The thermostat the setting belongs to.
        entry : BetterThermostatConfigEntry
            The config entry the setting is stored in.
        unit : UnitOfTemperature
            The system unit, the one the setting is stored in.
        """
        self._bt_climate = bt_climate
        self._entry = entry
        self._attr_unique_id = f"{bt_climate.unique_id}_{self._setting}"
        self._attr_native_unit_of_measurement = unit
        self._per_kelvin = 1.8 if unit == UnitOfTemperature.FAHRENHEIT else 1.0

    # See BetterThermostatPresetNumber.device_class.
    @property
    @override
    def device_class(self) -> NumberDeviceClass:
        """Return the temperature difference device class."""
        return NumberDeviceClass.TEMPERATURE_DELTA

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info

    def _in_kelvin(self) -> float:
        """Return the value the thermostat runs on."""
        raise NotImplementedError

    @property
    @override
    def native_value(self) -> float:
        """Return the value the thermostat runs on, in the system unit."""
        return round(self._in_kelvin() * self._per_kelvin, 2)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Store a new value."""
        if not _is_usable_setting(self._bt_climate, value, self._setting_name):
            return
        store_live_setting(self.hass, self._entry, self._setting, round(value, 2))
        self.async_write_ha_state()


class BetterThermostatToleranceNumber(_TemperatureDifferenceNumber):
    """The tolerance the room drops below its target before heating resumes."""

    _attr_translation_key = "tolerance"
    _attr_native_min_value = 0.0
    _attr_native_step = _TOLERANCE_STEP
    _setting = CONF_TOLERANCE
    _setting_name = "tolerance"

    def __init__(
        self,
        bt_climate: BetterThermostat,
        entry: BetterThermostatConfigEntry,
        unit: UnitOfTemperature,
    ) -> None:
        """Initialize the number with its widest tolerance in the system unit."""
        super().__init__(bt_climate, entry, unit)
        self._attr_native_max_value = _TOLERANCE_MAX_KELVIN * self._per_kelvin

    @override
    def _in_kelvin(self) -> float:
        """Return the tolerance the thermostat runs on."""
        return self._bt_climate.tolerance


class BetterThermostatAiringTemperatureDropNumber(_TemperatureDifferenceNumber):
    """How far the room may cool before an airing counts as finished."""

    _attr_translation_key = "airing_temperature_drop"
    _setting = CONF_AIRING_TEMPERATURE_DROP
    _setting_name = "airing temperature drop"

    def __init__(
        self,
        bt_climate: BetterThermostat,
        entry: BetterThermostatConfigEntry,
        unit: UnitOfTemperature,
    ) -> None:
        """Initialize the number with its range and step in the system unit."""
        super().__init__(bt_climate, entry, unit)
        self._attr_native_min_value = (
            MIN_AIRING_TEMPERATURE_DROP_KELVIN * self._per_kelvin
        )
        self._attr_native_max_value = (
            MAX_AIRING_TEMPERATURE_DROP_KELVIN * self._per_kelvin
        )
        self._attr_native_step = _AIRING_DROP_STEP_KELVIN * self._per_kelvin

    @override
    def _in_kelvin(self) -> float:
        """Return the drop the thermostat runs on."""
        return self._bt_climate.airing_temperature_drop_kelvin


class BetterThermostatSleepValveToleranceNumber(_TemperatureDifferenceNumber):
    """How far the room may drift during Sleep before the valve is set again.

    A tolerance of 0 leaves Sleep controlled like any other preset. The step
    is the smallest tolerance a valve rests by, so nothing lies between the two.
    """

    _attr_translation_key = "sleep_valve_tolerance"
    _attr_native_min_value = 0.0
    _setting = CONF_SLEEP_VALVE_TOLERANCE
    _setting_name = "sleep valve tolerance"

    def __init__(
        self,
        bt_climate: BetterThermostat,
        entry: BetterThermostatConfigEntry,
        unit: UnitOfTemperature,
    ) -> None:
        """Initialize the number with its range and step in the system unit."""
        super().__init__(bt_climate, entry, unit)
        self._attr_native_step = round(
            MIN_SLEEP_VALVE_TOLERANCE_KELVIN * self._per_kelvin, 1
        )
        self._attr_native_max_value = round(
            MAX_SLEEP_VALVE_TOLERANCE_KELVIN * self._per_kelvin, 1
        )

    @override
    def _in_kelvin(self) -> float:
        """Return the tolerance the thermostat runs on."""
        return self._bt_climate.sleep_valve_tolerance_kelvin


class BetterThermostatBoostDurationNumber(FollowsThermostat, NumberEntity):
    """How long a boost lasts before it ends by itself.

    A duration of 0 leaves the end of a boost to the user. Like the
    tolerance, it lives in the entry's settings and applies without a reload,
    also to a boost that is running.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "boost_duration"
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0.0
    _attr_native_max_value = float(MAX_BOOST_DURATION_MINUTES)
    _attr_native_step = _BOOST_DURATION_STEP_MINUTES
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(
        self, bt_climate: BetterThermostat, entry: BetterThermostatConfigEntry
    ) -> None:
        """Initialize the number.

        Parameters
        ----------
        bt_climate : BetterThermostat
            The thermostat the duration belongs to.
        entry : BetterThermostatConfigEntry
            The config entry the duration is stored in.
        """
        self._bt_climate = bt_climate
        self._entry = entry
        self._attr_unique_id = f"{bt_climate.unique_id}_boost_duration"

    @property
    @override
    def device_class(self) -> NumberDeviceClass:
        """Return the duration device class."""
        return NumberDeviceClass.DURATION

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info

    @property
    @override
    def native_value(self) -> float:
        """Return the duration the thermostat runs on, in minutes."""
        return self._bt_climate.boost_duration_minutes

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Store a new duration, in whole minutes."""
        if not _is_usable_setting(self._bt_climate, value, "boost duration"):
            return
        store_live_setting(
            self.hass, self._entry, CONF_BOOST_DURATION_MINUTES, round(value)
        )
        self.async_write_ha_state()
