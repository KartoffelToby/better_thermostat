"""Device forms the integration harness can be parametrized over.

Pure data: a profile names one real-world device shape together with the
Better Thermostat configuration that belongs to it, because the two are
inseparable — a Zigbee2MQTT head *is* the mqtt integration plus local
calibration, and pairing one with the other integration describes a device
that does not exist. Every profile therefore states its integration, its
calibration strategy and whether its entity carries a device registry entry,
so the table reads as a list of devices instead of a list of overrides.
``conftest.py`` turns a profile into live entities.

A ``RoleScenario`` and a ``GroupScenario`` name the two ways a config entry
reaches more than one of them: which device plays which role in a room, and
which heads the entry drives together.
"""

from dataclasses import dataclass
from enum import StrEnum

from homeassistant.components.climate import ClimateEntityFeature, HVACMode
from homeassistant.components.number import NumberDeviceClass
from homeassistant.const import UnitOfTemperature
from homeassistant.util.unit_conversion import TemperatureConverter

TRV_ID = "climate.fake_trv"
SPARE_TRV_ID = "climate.spare_trv"
COOLER_ID = "climate.fake_cooler"

_SETPOINT_FEATURES = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.TURN_OFF
    | ClimateEntityFeature.TURN_ON
)

# A Shelly BLU TRV offers no mode but heat and implements no mode write.
_BLU_TRV_FEATURES = (
    ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_ON
)

_RANGE_FEATURES = (
    ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    | ClimateEntityFeature.TURN_OFF
    | ClimateEntityFeature.TURN_ON
)


class OffsetChannel(StrEnum):
    """How a device takes a calibration offset."""

    NONE = "none"
    NUMBER_ENTITY = "number_entity"
    ECOSYSTEM_SERVICE = "ecosystem_service"


class ValveChannel(StrEnum):
    """How a device takes a valve position."""

    NONE = "none"
    NUMBER_ENTITY = "number_entity"
    MODEL_QUIRK = "model_quirk"
    DEGREE_PAIR = "degree_pair"
    """The Sonoff TRVZB's opening and closing degree numbers, which its
    model quirk writes together."""


@dataclass(frozen=True, kw_only=True)
class DeviceProfile:
    """A simulated climate device, as Better Thermostat is configured for it.

    Every temperature-shaped field is expressed in the device's own unit,
    which is what a real device reports and what the climate entity
    attributes mean.

    ``integration``, ``calibration`` and ``has_device_registry_entry`` carry
    no defaults on purpose: they decide which adapter runs and which
    discovery channels exist, so a profile that left them implicit would
    describe a different device than its docstring claims.

    ``configured_target_temperature_step`` is the config entry's step string, where
    ``"0.0"`` means "not configured". A configured step overrides the device's
    own grid for every child, so a profile that varies the device step keeps
    this at ``"0.0"``.

    ``model`` is what the device registry entry reports, and ``None`` is a
    device that reports none. It is what selects the quirk module a device is
    driven by, so a profile whose behaviour rides on a quirk names it here;
    it needs ``has_device_registry_entry`` to be readable at all.
    ``model_id`` is the model id the entry reports beside it, which Zigbee2MQTT
    fills with the model string and which takes precedence over ``model``.
    ``sw_version`` is the firmware the entry reports, and ``None`` is a device
    that reports none. A quirk that depends on the firmware reads it there.

    ``system_unit`` is the unit system of the Home Assistant instance, and
    ``None`` puts the instance on the device's own unit. A device on a system
    in the other unit has every temperature attribute converted and rounded to
    ``precision`` by Home Assistant before Better Thermostat sees it, and every
    setpoint converted back before the device sees it; ``published_unit``
    names the unit that is left for Better Thermostat to read.

    ``valve_maintenance`` is the per-device option of the same name in the
    config entry.

    ``offset_device_class`` and ``offset_unit`` describe the calibration
    number the way its integration declares it. ``None`` for both is a number
    that declares neither, which Home Assistant publishes as it is. A number of
    device class ``temperature`` in Celsius or Fahrenheit is converted into
    the system unit as an absolute temperature, the way the eQ-3 Bluetooth and
    Plugwise offsets are. A unit no converter knows, such as the ``0.1 °C``
    of a Z-Wave configuration parameter, is published as it is.

    ``offset_range`` is the ``(min, max, step)`` of the calibration number in
    its own unit, ``None`` for -12 to 12 in steps of 0.5.
    ``offset_reserved_values`` are the values it lists under
    ``reserved_values`` as standing for something other than an offset, the
    way a Z-Wave configuration parameter does.

    ``external_temperature_input`` puts the number a Sonoff TRVZB regulates on
    when told to use an external sensor onto the device: a ``temperature``
    number in Celsius, as Zigbee2MQTT discovers it. The selector that switches
    the device between that number and its own sensor comes with it and
    starts on ``external_sensor_selection``.

    ``blu_trv_external_temperature`` puts the number a Shelly BLU TRV with its
    own thermostat enabled regulates on onto the device: a ``temperature``
    number in Celsius from -50 to 50 °C, registered under the translation key
    and unique id Home Assistant's Shelly integration gives it, with no value
    until one is written.

    ``manual_mode_switch`` puts the switch a Shelly BLU TRV has under
    Zigbee2MQTT onto the device. It starts off, and a mode written to the
    climate entity switches it off again.

    ``danfoss_ally_external_sensor`` puts the number a Danfoss Ally regulates
    on when it is given the room temperature onto the device, as ZHA registers
    it: an entity id after its translation key ``external_temperature_sensor``,
    a unique id that ends with the attribute name
    ``external_measured_room_sensor``, Celsius from -80 to 35 with no device
    class, and -80 standing for no value until one is written.

    ``copies_setpoint_of`` is the entity id of another head in the same group
    whose setpoint this one takes on each time that head's setpoint changes,
    the way Tado holds the TRVs of one Tado room on one setpoint. ``None``
    holds only what is written to this head.

    ``off_target_temperature`` is the setpoint the device publishes while it
    is off, in place of the one it holds: a Tado unit shows its 5 °C minimum
    there. ``None`` publishes the held setpoint in every mode.

    ``offset_translation_key`` is the translation key the integration
    registers the calibration number under, and the end of its unique id.

    ``mode_write_setpoint`` is the setpoint the device falls back to whenever
    it is told a mode, even the one it is in: a Tuya head returns to 15 °C.
    ``None`` keeps the setpoint the device holds.

    ``setpoint_ceiling`` is the highest setpoint the device holds, below the
    ``max_temp`` it publishes: a write above it lands on the ceiling. ``None``
    holds every setpoint up to ``max_temp``.

    ``rejects_hvac_mode_writes`` makes every mode write raise
    ``NotImplementedError``, as Home Assistant's climate entity does for a
    device that implements none: a Shelly BLU TRV.
    """

    name: str
    integration: str
    calibration: str
    has_device_registry_entry: bool
    model: str | None = None
    model_id: str | None = None
    sw_version: str | None = None
    entity_id: str = TRV_ID
    entity_name: str = "fake trv"
    hvac_modes: tuple[HVACMode, ...] = (HVACMode.HEAT, HVACMode.OFF)
    hvac_mode: HVACMode = HVACMode.HEAT
    min_temp: float = 5.0
    max_temp: float = 30.0
    current_temperature: float = 19.5
    target_temperature: float | None = 20.0
    target_temperature_low: float | None = None
    target_temperature_high: float | None = None
    target_temperature_step: float = 0.5
    temperature_unit: UnitOfTemperature = UnitOfTemperature.CELSIUS
    supported_features: ClimateEntityFeature = _SETPOINT_FEATURES
    precision: float | None = None
    calibration_mode: str = "default"
    configured_target_temperature_step: str = "0.0"
    offset_channel: OffsetChannel = OffsetChannel.NONE
    valve_channel: ValveChannel = ValveChannel.NONE
    system_unit: UnitOfTemperature | None = None
    valve_maintenance: bool = False
    offset_device_class: NumberDeviceClass | None = None
    offset_unit: str | None = None
    offset_range: tuple[float, float, float] | None = None
    offset_reserved_values: tuple[tuple[int, str], ...] = ()
    external_temperature_input: bool = False
    external_sensor_selection: str = "external"
    off_target_temperature: float | None = None
    offset_translation_key: str = "local_temperature_calibration"
    mode_write_setpoint: float | None = None
    setpoint_ceiling: float | None = None
    valve_unique_id: str | None = None
    blu_trv_external_temperature: bool = False
    danfoss_ally_external_sensor: bool = False
    manual_mode_switch: bool = False
    copies_setpoint_of: str | None = None
    rejects_hvac_mode_writes: bool = False


def published_unit(profile: DeviceProfile) -> UnitOfTemperature:
    """Return the unit the device's temperature attributes are published in.

    A climate entity publishes no unit of its own: Home Assistant converts
    every temperature attribute into the system unit, so that is the unit
    Better Thermostat reads the device in, whatever the device works in.
    """
    return profile.system_unit or profile.temperature_unit


def published_precision(profile: DeviceProfile) -> float:
    """Return the precision Home Assistant rounds this device's temperatures to.

    A climate entity that sets no precision of its own is rounded to tenths
    on a Celsius system and to whole degrees on a Fahrenheit one.
    """
    if profile.precision is not None:
        return profile.precision
    if published_unit(profile) is UnitOfTemperature.CELSIUS:
        return 0.1
    return 1.0


def published_temperature(profile: DeviceProfile, value: float) -> float:
    """Return ``value`` as Home Assistant publishes it for this device.

    ``value`` is in the device's own unit. It is converted into the system
    unit and rounded to the published precision by the rule Home Assistant's
    ``display_temp`` applies to a climate entity's ``min_temp``, ``max_temp``
    and temperature readings, so a device bound that does not sit on that grid
    comes out as a different temperature.
    """
    converted = TemperatureConverter.convert(
        value, profile.temperature_unit, published_unit(profile)
    )
    precision = published_precision(profile)
    if precision == 0.5:
        return round(converted * 2) / 2.0
    if precision == 0.1:
        return round(converted, 1)
    return float(round(converted))


def offset_number_id(profile: DeviceProfile) -> str:
    """Return the entity id of the calibration number on this device."""
    return f"number.{profile.entity_id.split('.', 1)[1]}_calibration"


def external_temperature_input_id(profile: DeviceProfile) -> str:
    """Return the entity id of the external temperature input on this device."""
    return f"number.{profile.entity_id.split('.', 1)[1]}_external_temperature_input"


def blu_trv_external_temperature_id(profile: DeviceProfile) -> str:
    """Return the entity id of the BLU TRV external temperature on this device."""
    return f"number.{profile.entity_id.split('.', 1)[1]}_external_temperature"


def danfoss_ally_external_sensor_id(profile: DeviceProfile) -> str:
    """Return the entity id of the Danfoss Ally external sensor input on this device."""
    return f"number.{profile.entity_id.split('.', 1)[1]}_external_temperature_sensor"


def manual_mode_switch_id(profile: DeviceProfile) -> str:
    """Return the entity id of the manual mode switch on this device."""
    return f"switch.{profile.entity_id.split('.', 1)[1]}_manual_mode"


def valve_number_id(profile: DeviceProfile) -> str:
    """Return the entity id of the valve number on this device."""
    return f"number.{profile.entity_id.split('.', 1)[1]}_valve_position"


def valve_degree_id(profile: DeviceProfile, degree: str) -> str:
    """Return the entity id of the ``valve_<degree>_degree`` number on this device."""
    return f"number.{profile.entity_id.split('.', 1)[1]}_valve_{degree}_degree"


def sensor_selector_id(profile: DeviceProfile) -> str:
    """Return the entity id of the temperature sensor selector on this device."""
    return f"select.{profile.entity_id.split('.', 1)[1]}_temperature_sensor_select"


@dataclass(frozen=True)
class GroupScenario:
    """The heads one config entry drives as a group in a single room.

    Better Thermostat holds one target temperature for the room and writes it
    to every head in ``profiles``; which head is listed first decides nothing
    but the order they appear in.
    """

    name: str
    profiles: tuple[DeviceProfile, ...]


@dataclass(frozen=True)
class RoleScenario:
    """How Better Thermostat is wired to one or two devices.

    ``cooler_entity_id`` is the entry's cooler key. It is not always
    ``cooler.entity_id``: a dual-role device is a single entity wired as
    thermostat and as cooler at the same time.
    """

    name: str
    trv: DeviceProfile
    cooler: DeviceProfile | None
    cooler_entity_id: str | None


GENERIC_HEAT_TRV = DeviceProfile(
    name="generic_heat_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    configured_target_temperature_step="0.5",
)
"""A device-less climate helper offering heat and off on half degrees Celsius.

The plainest form Better Thermostat sits in front of: no device registry
entry, so no calibration or valve channel can be discovered for it, and the
setpoint is the only thing that can be written.
"""

SPARE_HEAT_TRV = DeviceProfile(
    name="spare_heat_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id=SPARE_TRV_ID,
    entity_name="spare trv",
    configured_target_temperature_step="0.5",
)
"""A second device-less helper, for a room whose thermostat is swapped.

Identical in shape to ``GENERIC_HEAT_TRV`` and different only in identity:
what it is for is being a device the config entry has never seen.
"""

AUTO_COOL_AC = DeviceProfile(
    name="auto_cool_ac",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    hvac_modes=(HVACMode.AUTO, HVACMode.COOL, HVACMode.OFF),
    hvac_mode=HVACMode.AUTO,
)
"""A cooling-first device: it offers auto and cool, and no heating mode."""

AUTO_ONLY_TRV = DeviceProfile(
    name="auto_only_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    hvac_modes=(HVACMode.AUTO, HVACMode.OFF),
    hvac_mode=HVACMode.AUTO,
)
"""A device whose only mode besides off is auto.

Nothing in the mode list says heat, and whether auto means heating is a
question the device does not answer — only the entry's swap option does.
"""

HEAT_COOL_TRV = DeviceProfile(
    name="heat_cool_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    hvac_modes=(HVACMode.HEAT_COOL, HVACMode.OFF),
    hvac_mode=HVACMode.HEAT_COOL,
)
"""A device that names its one active mode heat_cool.

A single setpoint drives both directions, so the device offers one mode for
both and expects that name on the wire whenever it is to run at all.
"""

INTEGER_GRID_TRV = DeviceProfile(
    name="integer_grid_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    target_temperature_step=1.0,
)
"""A wall thermostat with a whole-degree setpoint grid."""

FAHRENHEIT_TRV = DeviceProfile(
    name="fahrenheit_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    min_temp=41.0,
    max_temp=86.0,
    current_temperature=67.1,
    target_temperature=68.0,
    target_temperature_step=1.0,
    temperature_unit=UnitOfTemperature.FAHRENHEIT,
    precision=0.1,
)
"""A device on a Fahrenheit system, reporting whole degrees Fahrenheit.

Building this profile also puts the whole Home Assistant instance on the US
customary unit system: a climate entity publishes no unit of its own, so the
system unit is the only thing Better Thermostat can read a device unit from.

``precision`` is pinned to a tenth because a climate entity on a Fahrenheit
system otherwise rounds every published temperature to a whole degree, which
is a third of a degree Celsius of drift on top of the value under test.
"""

OFF_GRID_FAHRENHEIT_TRV = DeviceProfile(
    name="off_grid_fahrenheit_trv",
    integration="mqtt",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    min_temp=4.0,
    max_temp=30.5,
    current_temperature=20.0,
    target_temperature=20.0,
    system_unit=UnitOfTemperature.FAHRENHEIT,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    valve_maintenance=True,
)
"""A Zigbee2MQTT head working in Celsius on a Fahrenheit system.

The shape of a Sonoff TRVZB or a Homematic IP head in a US installation: the
device's range is 4 to 30.5 °C, and Home Assistant publishes it in whole
degrees Fahrenheit because the entity sets no precision of its own. Neither
bound survives that: 4 °C is 39.2 °F and is published as 39 °F, which is
3.89 °C, below what the device accepts, and 30.5 °C is 86.9 °F, published as
87 °F, which is 30.56 °C, above it. Home Assistant checks a setpoint against
the unrounded bounds, so a setpoint written at a published bound is refused.

The readings, 20 °C, are 68 °F exactly, so every other value this device
publishes survives the rounding and the bounds are the only thing off grid.
It carries a calibration number and valve maintenance, which are the two
write paths besides the setpoint that a unit conversion can get wrong.
"""

MQTT_OFFSET_TRV = DeviceProfile(
    name="mqtt_offset_trv",
    integration="mqtt",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
)
"""A Zigbee2MQTT head whose calibration is a number entity on its device.

The registry entry is a precondition, not a decoration: calibration entity
discovery walks the entity registry from the device the head belongs to, so a
device-less entity has no calibration channel at all.
"""

TUYA_OFFSET_TRV = DeviceProfile(
    name="tuya_offset_trv",
    integration="tuya",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    hvac_modes=(HVACMode.OFF, HVACMode.HEAT_COOL),
    hvac_mode=HVACMode.HEAT_COOL,
    max_temp=35.0,
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    offset_translation_key="temp_correction",
    mode_write_setpoint=15.0,
)
"""A head of Home Assistant's tuya integration, driven by the generic adapter.

Its one active mode is heat_cool, its calibration is the number the tuya
integration names ``temp_correction``, and every mode written to it, even the
one it is in, puts its setpoint back to 15 °C.
"""

ZWAVE_CAPPED_TRV = DeviceProfile(
    name="zwave_capped_trv",
    integration="zwave_js",
    calibration="target_temp_based",
    has_device_registry_entry=True,
    max_temp=50.0,
    setpoint_ceiling=28.0,
)
"""A Z-Wave JS head that holds no setpoint above 28 °C while publishing 50 °C.

A Danfoss LC-13 reaches Home Assistant with the range of the command class
rather than its own, so a calibrated setpoint between the two is written and
comes back as 28 °C.
"""

ZWAVE_SPIRIT_OFFSET_TRV = DeviceProfile(
    name="zwave_spirit_offset_trv",
    integration="zwave_js",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    model="Spirit",
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    offset_translation_key="temperature_offset",
    offset_unit="0.1 °C",
    offset_range=(-128.0, 50.0, 1.0),
    offset_reserved_values=((-128, "Ext temp sensor be used for regul"),),
)
"""A Eurotronic Spirit whose offset is its Z-Wave configuration parameter 8.

The parameter counts tenths of a degree Celsius from -128 to 50 in whole
steps, and -128 stands for "use the external sensor" rather than an offset.
"""

MATTER_NARROW_OFFSET_TRV = DeviceProfile(
    name="matter_narrow_offset_trv",
    integration="matter",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    model="18437",
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    offset_translation_key="temperature_offset",
    offset_device_class=NumberDeviceClass.TEMPERATURE_DELTA,
    offset_unit=UnitOfTemperature.CELSIUS,
    offset_range=(-12.7, 12.7, 0.1),
)
"""An Aqara W600 under Matter, registered with its Matter product id as model.

Its offset number takes the -12.7 to 12.7 °C Matter allows, while the head
applies only -5.0 to 5.0 °C; the model's quirk declares that narrower range.
"""

MATTER_FIRMWARE_OFFSET_TRV = DeviceProfile(
    name="matter_firmware_offset_trv",
    integration="matter",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    model="20480",
    sw_version="1.1.12",
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    offset_translation_key="temperature_offset",
    offset_device_class=NumberDeviceClass.TEMPERATURE_DELTA,
    offset_unit=UnitOfTemperature.CELSIUS,
    offset_range=(-12.7, 12.7, 0.1),
)
"""An IKEA LILJEBAGGE under Matter on the first firmware that applies its offset.

Firmware 1.1.6 takes the offset and ignores it, 1.1.12 applies it from -2.5 to
2.5 °C. The model's quirk reads the firmware off the device registry entry.
"""

TADO_OFFSET_TRV = DeviceProfile(
    name="tado_offset_trv",
    integration="tado",
    calibration="local_calibration_based",
    has_device_registry_entry=False,
    current_temperature=19.0,
    offset_channel=OffsetChannel.ECOSYSTEM_SERVICE,
)
"""A head whose calibration is an ecosystem service call, not an entity."""

VALVE_TRV = DeviceProfile(
    name="valve_trv",
    integration="mqtt",
    calibration="direct_valve_based",
    calibration_mode="heating_power_calibration",
    has_device_registry_entry=True,
    current_temperature=19.0,
    valve_channel=ValveChannel.NUMBER_ENTITY,
)
"""A Zigbee2MQTT head driven by its valve rather than by its setpoint.

The valve number sits on the same device as the climate entity, which is
what makes it discoverable and writable; direct valve control is the one
calibration strategy that puts a percentage on the wire at all.
"""

BOSCH_BTH_RA_VALVE_TRV = DeviceProfile(
    name="bosch_bth_ra_valve_trv",
    integration="mqtt",
    calibration="direct_valve_based",
    calibration_mode="heating_power_calibration",
    has_device_registry_entry=True,
    model="Radiator thermostat II",
    model_id="BTH-RA",
    current_temperature=19.0,
    valve_channel=ValveChannel.NUMBER_ENTITY,
)
"""A Bosch BTH-RA under Zigbee2MQTT, driven through its heating demand number.

The head keeps a demand only for as long as it keeps being written: after a
quarter of an hour without a write it hands the valve back to its own
controller. The model id selects the quirk module that keeps the demand
written; the model is the device name Zigbee2MQTT publishes beside it.
"""

SHELLY_BLU_VALVE_TRV = DeviceProfile(
    name="shelly_blu_valve_trv",
    integration="shelly",
    calibration="direct_valve_based",
    calibration_mode="heating_power_calibration",
    has_device_registry_entry=True,
    model="Shelly BLU TRV",
    hvac_modes=(HVACMode.HEAT,),
    supported_features=_BLU_TRV_FEATURES,
    rejects_hvac_mode_writes=True,
    target_temperature=None,
    valve_channel=ValveChannel.NUMBER_ENTITY,
    valve_unique_id="aabbccddeeff-blutrv:200-valve_position",
)
"""A BLU TRV whose own thermostat is disabled, exposing its valve number."""

SHELLY_BLU_Z2M_TRV = DeviceProfile(
    name="shelly_blu_z2m_trv",
    integration="mqtt",
    calibration="direct_valve_based",
    calibration_mode="heating_power_calibration",
    has_device_registry_entry=True,
    model="Thermostatic radiator valve",
    model_id="SBTR-001AEU",
    hvac_modes=(HVACMode.OFF, HVACMode.AUTO, HVACMode.HEAT),
    min_temp=4.0,
    target_temperature_step=0.1,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    valve_channel=ValveChannel.NUMBER_ENTITY,
    manual_mode_switch=True,
)
"""A BLU TRV paired directly to Zigbee2MQTT and driven through its valve.

It follows its valve number only while its manual mode switch is on, and a
mode written to it switches manual mode off.
"""

SHELLY_BLU_THERMOSTAT_TRV = DeviceProfile(
    name="shelly_blu_thermostat_trv",
    integration="shelly",
    calibration="target_temp_based",
    calibration_mode="no_calibration",
    has_device_registry_entry=True,
    model="Shelly BLU TRV",
    hvac_modes=(HVACMode.HEAT,),
    supported_features=_BLU_TRV_FEATURES,
    rejects_hvac_mode_writes=True,
    min_temp=4.0,
    max_temp=30.0,
    target_temperature_step=0.1,
    blu_trv_external_temperature=True,
)
"""A BLU TRV that runs its own thermostat on the room temperature BT writes.

Its own thermostat is enabled, so the Shelly integration publishes no
writable valve, only the setpoint and the external temperature number the
TRV regulates on. Better Thermostat passes its target through unchanged and
keeps that number on the room temperature.
"""

ZHA_VALVE_QUIRK_TRV = DeviceProfile(
    name="zha_valve_quirk_trv",
    integration="zha",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    model="TRVZB",
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    valve_channel=ValveChannel.MODEL_QUIRK,
)
"""A Sonoff TRVZB under ZHA whose valve only its model quirk drives.

Its valve is driven by the quirk module of its model rather than by anything
the ecosystem publishes, so the ZHA adapter finds no valve entity and the
valve channel comes from the quirk alone. The device registry model is the whole of what
makes it this device: it is what selects the quirk.
"""

ZHA_TRVZB_VALVE_DEGREES = DeviceProfile(
    name="zha_trvzb_valve_degrees",
    integration="zha",
    calibration="direct_valve_based",
    calibration_mode="heating_power_calibration",
    has_device_registry_entry=True,
    model="TRVZB",
    current_temperature=19.0,
    valve_channel=ValveChannel.DEGREE_PAIR,
)
"""A Sonoff TRVZB under ZHA driven by its valve opening and closing degree.

The opening degree holds the valve while the TRV's own controller heats, the
closing degree while it idles. Only the TRVZB quirk writes them, the closing
degree as the complement of the opening.
"""

EXTERNAL_INPUT_TRVZB = DeviceProfile(
    name="external_input_trvzb",
    integration="mqtt",
    calibration="local_calibration_based",
    has_device_registry_entry=True,
    model="TRVZB",
    current_temperature=19.0,
    offset_channel=OffsetChannel.NUMBER_ENTITY,
    external_temperature_input=True,
)
"""A Zigbee2MQTT Sonoff TRVZB that regulates on the room temperature BT writes.

The device carries an external temperature input and the selector that
points its control loop at that input instead of its own sensor. The model
selects the TRVZB quirk, which is what writes the input and the selector.
"""

ZHA_DANFOSS_ALLY_TRV = DeviceProfile(
    name="zha_danfoss_ally_trv",
    integration="zha",
    calibration="target_temp_based",
    calibration_mode="no_calibration",
    has_device_registry_entry=True,
    model="eTRV0103",
    current_temperature=19.0,
    danfoss_ally_external_sensor=True,
)
"""A Danfoss Ally under ZHA that regulates on the room temperature BT writes.

ZHA names the device ``eTRV0103``, which selects the Danfoss Ally quirk.
Better Thermostat passes its target through unchanged and keeps the
device's external sensor input on the room temperature.
"""

RANGE_ONLY_HEAT_TRV = DeviceProfile(
    name="range_only_heat_trv",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    configured_target_temperature_step="0.5",
    target_temperature=None,
    target_temperature_low=18.0,
    target_temperature_high=25.0,
    supported_features=_RANGE_FEATURES,
)
"""A heating head that publishes a band on 18-25 °C and no single setpoint.

It advertises only the range feature, so Home Assistant refuses a plain
``temperature`` payload for it; its heating setpoint is the lower bound of
the band.
"""

ROOM_AC_COOLER = DeviceProfile(
    name="room_ac_cooler",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id=COOLER_ID,
    entity_name="fake cooler",
    hvac_modes=(HVACMode.COOL, HVACMode.OFF),
    hvac_mode=HVACMode.OFF,
    min_temp=16.0,
    max_temp=30.0,
    current_temperature=22.0,
    target_temperature=24.0,
)
"""The cooling partner of a heated room, with a narrower range than the head."""

RANGED_AC_COOLER = DeviceProfile(
    name="ranged_ac_cooler",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id=COOLER_ID,
    entity_name="fake cooler",
    hvac_modes=(HVACMode.COOL, HVACMode.OFF),
    hvac_mode=HVACMode.OFF,
    min_temp=16.0,
    max_temp=30.0,
    current_temperature=22.0,
    target_temperature=None,
    target_temperature_low=20.0,
    target_temperature_high=24.0,
    supported_features=_RANGE_FEATURES,
)
"""A cooler that publishes a band instead of a setpoint.

It advertises only the range feature, so it rejects a plain ``temperature``
payload; the cooling setpoint has to arrive as the upper bound of a band.
"""

DUAL_ROLE_AC = DeviceProfile(
    name="dual_role_ac",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    hvac_modes=(HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF),
    hvac_mode=HVACMode.HEAT,
    current_temperature=22.0,
)
"""One entity that heats and cools, wired as thermostat and as cooler."""


def _group_member(letter: str) -> DeviceProfile:
    """Return one plain heat head of a group, identified by ``letter``.

    Identical to every other member in everything but identity. A group of
    these answers the questions that need several heads and nothing else, so
    any other difference between them would be a second variable.
    """
    return DeviceProfile(
        name=f"group_trv_{letter}",
        integration="generic_thermostat",
        calibration="target_temp_based",
        has_device_registry_entry=False,
        entity_id=f"climate.group_trv_{letter}",
        entity_name=f"group trv {letter}",
        configured_target_temperature_step="0.5",
    )


GROUP_OF_THREE = GroupScenario(
    name="three_identical_heads",
    profiles=tuple(_group_member(letter) for letter in ("a", "b", "c")),
)
"""Three interchangeable heads in one room.

Three rather than two so that a majority is not yet everybody: with two
heads, one dissenter is already half the room, and a rule that waits for all
of them looks exactly like one that waits for most.
"""

MIXED_GRID_A = DeviceProfile(
    name="mixed_grid_a",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id="climate.mixed_half_degree_trv",
    entity_name="mixed half degree trv",
    target_temperature_step=0.5,
)
"""The half-degree head of a room whose two heads are not the same model."""

MIXED_GRID_B = DeviceProfile(
    name="mixed_grid_b",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id="climate.mixed_whole_degree_trv",
    entity_name="mixed whole degree trv",
    hvac_modes=(HVACMode.HEAT_COOL, HVACMode.OFF),
    hvac_mode=HVACMode.HEAT_COOL,
    min_temp=7.0,
    max_temp=28.0,
    target_temperature_step=1.0,
)
"""The whole-degree head of that room, which also names its mode differently.

Its range is narrower than its partner's at both ends as well, so the two do
not even agree on which temperatures they can be asked for.
"""

MIXED_GRID_GROUP = GroupScenario(
    name="mixed_grid_group", profiles=(MIXED_GRID_A, MIXED_GRID_B)
)
"""Two heads that agree on nothing but the room they heat.

Neither profile configures a setpoint step, because a configured step is
entry-wide and would flatten the very axis this scenario exists for.
"""

SHARED_SETPOINT_LEADER = DeviceProfile(
    name="shared_setpoint_leader",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id="climate.shared_setpoint_leader_trv",
    entity_name="shared setpoint leader trv",
)
"""The head of a Tado room whose setpoint the room's other head copies."""

SHARED_SETPOINT_FOLLOWER = DeviceProfile(
    name="shared_setpoint_follower",
    integration="generic_thermostat",
    calibration="target_temp_based",
    has_device_registry_entry=False,
    entity_id="climate.shared_setpoint_follower_trv",
    entity_name="shared setpoint follower trv",
    copies_setpoint_of="climate.shared_setpoint_leader_trv",
)
"""The head of a Tado room that takes on the other head's setpoint.

It holds a setpoint written to it until the leader's setpoint changes. Where
the two heads read alike the copy changes nothing; a head that reads warmer
is written a setpoint of its own, which the copy then replaces.
"""

SHARED_SETPOINT_GROUP = GroupScenario(
    name="shared_setpoint_group",
    profiles=(SHARED_SETPOINT_FOLLOWER, SHARED_SETPOINT_LEADER),
)
"""Two heads that the system they belong to keeps on one setpoint.

The follower is listed first, so Better Thermostat writes it before the
leader, and the leader's write then reaches the follower as well.
"""

VALVE_GROUP_WARM = DeviceProfile(
    name="valve_group_warm",
    integration="mqtt",
    calibration="direct_valve_based",
    calibration_mode="mpc_calibration",
    has_device_registry_entry=True,
    entity_id="climate.valve_group_warm_trv",
    entity_name="valve group warm trv",
    current_temperature=21.0,
    valve_channel=ValveChannel.NUMBER_ENTITY,
)
"""The head sitting in the warmer half of a room driven by its valves."""

VALVE_GROUP_COLD = DeviceProfile(
    name="valve_group_cold",
    integration="mqtt",
    calibration="direct_valve_based",
    calibration_mode="mpc_calibration",
    has_device_registry_entry=True,
    entity_id="climate.valve_group_cold_trv",
    entity_name="valve group cold trv",
    current_temperature=18.0,
    valve_channel=ValveChannel.NUMBER_ENTITY,
)
"""The head by the draughty window, three Kelvin colder than its partner.

Same model as its partner and different only in what it measures, so a
difference between the openings the two are commanded could come from that
reading alone.
"""

VALVE_GROUP = GroupScenario(
    name="valve_group", profiles=(VALVE_GROUP_WARM, VALVE_GROUP_COLD)
)
"""A room whose two heads are driven by valve position rather than setpoint.

One group-level valve command reaches both heads, and it runs under the MPC
modes alone.
"""

HEAT_ONLY = RoleScenario(
    name="heat_only", trv=GENERIC_HEAT_TRV, cooler=None, cooler_entity_id=None
)

SEPARATE_COOLER = RoleScenario(
    name="separate_cooler",
    trv=GENERIC_HEAT_TRV,
    cooler=ROOM_AC_COOLER,
    cooler_entity_id=COOLER_ID,
)

RANGED_COOLER = RoleScenario(
    name="ranged_cooler",
    trv=GENERIC_HEAT_TRV,
    cooler=RANGED_AC_COOLER,
    cooler_entity_id=COOLER_ID,
)

DUAL_ROLE = RoleScenario(
    name="dual_role", trv=DUAL_ROLE_AC, cooler=None, cooler_entity_id=TRV_ID
)

SINGLE_ROLE_PROFILES = (
    GENERIC_HEAT_TRV,
    AUTO_COOL_AC,
    AUTO_ONLY_TRV,
    HEAT_COOL_TRV,
    INTEGER_GRID_TRV,
    FAHRENHEIT_TRV,
    OFF_GRID_FAHRENHEIT_TRV,
    MQTT_OFFSET_TRV,
    TUYA_OFFSET_TRV,
    ZWAVE_CAPPED_TRV,
    ZWAVE_SPIRIT_OFFSET_TRV,
    MATTER_NARROW_OFFSET_TRV,
    MATTER_FIRMWARE_OFFSET_TRV,
    TADO_OFFSET_TRV,
    VALVE_TRV,
    BOSCH_BTH_RA_VALVE_TRV,
    SHELLY_BLU_VALVE_TRV,
    SHELLY_BLU_Z2M_TRV,
    SHELLY_BLU_THERMOSTAT_TRV,
    ZHA_DANFOSS_ALLY_TRV,
    RANGE_ONLY_HEAT_TRV,
)
"""Every profile a test can drive as the single controlled device."""

ROLE_SCENARIOS = (HEAT_ONLY, SEPARATE_COOLER, RANGED_COOLER, DUAL_ROLE)
"""Every wiring of a room a test can drive."""

GROUP_SCENARIOS = (GROUP_OF_THREE, MIXED_GRID_GROUP, VALVE_GROUP, SHARED_SETPOINT_GROUP)
"""Every group of heads a test can drive as one room."""

SHAPES_FROM_REPORTS: dict[str, DeviceProfile | RoleScenario | GroupScenario] = {
    "a BLU TRV controlled only through its valve number": SHELLY_BLU_VALVE_TRV,
    "a BLU TRV that leaves manual mode on a mode command": SHELLY_BLU_Z2M_TRV,
    "a head that drops a valve demand it is not written again": (
        BOSCH_BTH_RA_VALVE_TRV
    ),
    "a BLU TRV that regulates on the room temperature it is given": (
        SHELLY_BLU_THERMOSTAT_TRV
    ),
    "a Danfoss Ally under ZHA that regulates on the room temperature it is given": (
        ZHA_DANFOSS_ALLY_TRV
    ),
    "a head that offers no heating mode at all": AUTO_COOL_AC,
    "a head whose calibration is a number entity on its device": MQTT_OFFSET_TRV,
    "one entity wired as thermostat and as cooler": DUAL_ROLE,
    "a thermostat entity with no device registry entry": GENERIC_HEAT_TRV,
    "a room with several heads that can disagree": GROUP_OF_THREE,
    "a room whose heads the system they belong to keeps on one setpoint": (
        SHARED_SETPOINT_GROUP
    ),
    "a head that resets its setpoint whenever it is told a mode": TUYA_OFFSET_TRV,
    "a head that holds no setpoint as high as the maximum it publishes": (
        ZWAVE_CAPPED_TRV
    ),
    "a head whose offset counts tenths of a degree and reserves a value": (
        ZWAVE_SPIRIT_OFFSET_TRV
    ),
    "a head that applies less of its offset than its number entity takes": (
        MATTER_NARROW_OFFSET_TRV
    ),
    "a head that applies its offset only from a later firmware on": (
        MATTER_FIRMWARE_OFFSET_TRV
    ),
}
"""The device shapes users have reported a bug against, by what they are.

A report teaches the project a shape of device or wiring it did not have. The
regression test that closes the report covers the one path the bug sat on; the
entry here is what makes the whole integration suite run against that shape
from then on. Adding to this table is half of closing such a report — see
CONTRIBUTING.md.

A report about the config flow or about entity startup has no device shape and
does not belong here; those live in their own scenario files.
"""
