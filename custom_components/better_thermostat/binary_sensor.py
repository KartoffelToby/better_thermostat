"""Better Thermostat Binary Sensor Platform.

The room's findings, one sensor each: a suspected open window, no heat
delivery and a valve stuck open. They say on the device what the
``anomalies`` attribute of the thermostat lists, and stand with the
device's sensors because a user acts on them. Two more show what the
thermostat goes by: an open window or door, and a valve at rest during
Sleep. The sustained heat loss is
a sensor of its own on the sensor platform, which also says why its
detector is silent.
"""

from __future__ import annotations

from datetime import datetime
import logging
from typing import TYPE_CHECKING, override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.climate.const import PRESET_SLEEP
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BetterThermostatConfigEntry
from .core.desired import AnomalyCode
from .core.fsm.anomaly import FaultSlot, visible_codes as anomaly_visible_codes
from .entity import FollowsThermostat, remove_unclaimed_registry_entries
from .utils.helpers import async_normalize_bt_entity_ids
from .utils.quiet_valve import resting_commands

if TYPE_CHECKING:
    from .climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)

# Every entity is pushed and none polls; actions are not limited per platform.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BetterThermostatConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the room's findings and the states it has something to show for.

    Every room gets all three findings. The window/door sensor exists only
    where a window or door sensor is configured, and the one for the valve at
    rest only where the Sleep preset is enabled.

    The registry entries of sensors this platform no longer builds are
    removed.
    """
    bt_climate = entry.runtime_data.climate
    if not bt_climate:
        _LOGGER.warning(
            "Better Thermostat climate entity not found for entry %s. "
            "Binary sensors will not be added.",
            entry.entry_id,
        )
        return

    sensors: list[BinarySensorEntity] = [
        BetterThermostatSuspectedOpenWindowBinarySensor(bt_climate),
        BetterThermostatNoHeatDeliveryBinarySensor(bt_climate),
        BetterThermostatValveStuckOpenBinarySensor(bt_climate),
    ]
    if bt_climate.has_contact_sensor:
        sensors.append(BetterThermostatWindowDoorBinarySensor(bt_climate))
    if bt_climate.real_trvs and PRESET_SLEEP in bt_climate.preset_modes:
        sensors.append(BetterThermostatValveAtRestBinarySensor(bt_climate))
    remove_unclaimed_registry_entries(
        er.async_get(hass),
        entry,
        Platform.BINARY_SENSOR,
        (sensor.unique_id for sensor in sensors),
        bt_climate,
    )
    async_normalize_bt_entity_ids(hass, entry, Platform.BINARY_SENSOR)
    async_add_entities(sensors, True)


class _BtBinarySensor(FollowsThermostat, BinarySensorEntity):
    """Base class for the binary sensors of a thermostat."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unique_id_suffix: str

    def __init__(self, bt_climate: BetterThermostat) -> None:
        """Initialize the binary sensor."""
        self._bt_climate = bt_climate
        self._attr_unique_id = f"{bt_climate.unique_id}_{self._unique_id_suffix}"

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return self._bt_climate.device_info


class _BtAnomalyBinarySensor(_BtBinarySensor):
    """Base class for the sensors that report an anomaly of the room.

    A sensor is on for as long as the thermostat lists its anomaly, and
    names the moment it was first reported. While anomaly detection is off
    nothing watches the room, so the sensor is unavailable: off would read
    as a room without a problem.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _anomaly_code: AnomalyCode
    _since: datetime | None = None

    @override
    @callback
    def _async_write_ha_state(self) -> None:
        """Stamp the moment the anomaly was first reported, then publish.

        The state's own last change starts over whenever the sensor has been
        unavailable; this moment stays for as long as the anomaly does.
        """
        if not self.is_on:
            self._since = None
        elif self._since is None:
            self._since = self._bt_climate.clock.utcnow()
        super()._async_write_ha_state()

    def _since_attribute(self) -> str | None:
        """Return the moment the anomaly was first reported, as ISO 8601."""
        return None if self._since is None else self._since.isoformat()

    @property
    @override
    def available(self) -> bool:
        """Return whether the anomaly region watches the room."""
        return (
            self._bt_climate._available
            and self._bt_climate.kernel_state.anomaly_detection
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the thermostat lists this sensor's anomaly."""
        room_codes, _ = anomaly_visible_codes(self._bt_climate.kernel_state.anomaly)
        return self._anomaly_code in room_codes


class _BtRoomAnomalyBinarySensor(_BtAnomalyBinarySensor):
    """An anomaly of the room as a whole, with the phase its detector is in.

    The phase tells a finding that is being checked, one that is recovering
    and one that has expired apart: an expired one is still listed and no
    longer holds learning or heating.
    """

    def _slot(self) -> FaultSlot:
        """Return the fault slot of this sensor's detector."""
        raise NotImplementedError

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the phase of the detector and since when it reports."""
        return {"phase": self._slot().phase.value, "since": self._since_attribute()}


class _BtTrvAnomalyBinarySensor(_BtAnomalyBinarySensor):
    """An anomaly a single TRV can have, with the TRVs it was found on."""

    @property
    @override
    def extra_state_attributes(self) -> dict[str, list[str] | str | None]:
        """Return the TRVs the anomaly was found on and since when it is reported.

        No TRV is named for an anomaly of the whole room.
        """
        _, trv_codes = anomaly_visible_codes(self._bt_climate.kernel_state.anomaly)
        return {
            "trvs": [
                entity_id
                for entity_id, codes in trv_codes.items()
                if self._anomaly_code in codes
            ],
            "since": self._since_attribute(),
        }


class BetterThermostatSuspectedOpenWindowBinarySensor(_BtRoomAnomalyBinarySensor):
    """Sensor that reports a rapid heat loss no contact sensor explains."""

    _attr_translation_key = "suspected_open_window"
    _unique_id_suffix = "suspected_open_window"
    _anomaly_code = AnomalyCode.UNEXPECTED_RAPID_LOSS

    @override
    def _slot(self) -> FaultSlot:
        return self._bt_climate.kernel_state.anomaly.rapid_loss


class BetterThermostatNoHeatDeliveryBinarySensor(_BtTrvAnomalyBinarySensor):
    """Sensor that reports heating that is asked for and does not arrive."""

    _attr_translation_key = "no_heat_delivery"
    _unique_id_suffix = "no_heat_delivery"
    _anomaly_code = AnomalyCode.NO_HEAT_DELIVERY


class BetterThermostatValveStuckOpenBinarySensor(_BtTrvAnomalyBinarySensor):
    """Sensor that reports a valve that heats the room although it is shut."""

    _attr_translation_key = "valve_stuck_open"
    _unique_id_suffix = "valve_stuck_open"
    _anomaly_code = AnomalyCode.VALVE_STUCK_OPEN


class BetterThermostatWindowDoorBinarySensor(_BtBinarySensor):
    """Sensor that shows whether a window or door of the room is open.

    It is the thermostat's confirmed contact state, after the configured
    delays, and holds whether or not window detection is on.
    """

    _attr_translation_key = "window_door"
    _attr_device_class = BinarySensorDeviceClass.OPENING
    _unique_id_suffix = "window_door"

    @property
    @override
    def available(self) -> bool:
        """Return whether the thermostat is available."""
        return self._bt_climate._available

    @property
    @override
    def is_on(self) -> bool:
        """Return whether a window or door contact is confirmed open."""
        return self._bt_climate.contact_sensed_open


class BetterThermostatValveAtRestBinarySensor(_BtBinarySensor):
    """Sensor that shows whether the valve rests while Sleep heats the room.

    It is off while Sleep is not selected, and in Sleep while nothing is
    held: the tolerance is 0, a window is open, the heating is off, the room
    sensor has failed, or no TRV of the room is calibrated.
    """

    _attr_translation_key = "valve_at_rest"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unique_id_suffix = "valve_at_rest"

    @property
    @override
    def available(self) -> bool:
        """Return whether the thermostat is available."""
        return self._bt_climate._available

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the valve rests on a setting."""
        return bool(resting_commands(self._bt_climate))

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return when a valve of the room last took a new command."""
        given = [command.given_at for command in resting_commands(self._bt_climate)]
        return {"set_at": max(given).isoformat() if given else None}
