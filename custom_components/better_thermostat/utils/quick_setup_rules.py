"""The rules the quick setup derives a TRV's settings from."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from .calibration.modes import CalibrationMode, CalibrationOutput
from .calibration.plant_preset import MpcV2PlantPreset
from .trv_facts import TrvFacts


class RoomType(StrEnum):
    """The usage of the room the quick step asks for."""

    LIVING = "living"
    BEDROOM = "bedroom"
    BATHROOM = "bathroom"
    KITCHEN = "kitchen"
    OTHER = "other"


class RoomSize(StrEnum):
    """The approximate floor area of the room; ``AUTO`` lets the controller learn it."""

    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"
    AUTO = "auto"


PLANT_PRESET_BY_ROOM_SIZE: Final[Mapping[RoomSize, MpcV2PlantPreset]] = (
    MappingProxyType(
        {
            RoomSize.SMALL: MpcV2PlantPreset.SMALL_ROOM,
            RoomSize.MEDIUM: MpcV2PlantPreset.MEDIUM_ROOM,
            RoomSize.LARGE: MpcV2PlantPreset.LARGE_ROOM,
            RoomSize.AUTO: MpcV2PlantPreset.AUTO,
        }
    )
)


@dataclass(frozen=True, slots=True)
class QuickRoom:
    """What the quick step knows about the room."""

    room_type: RoomType
    room_size: RoomSize
    has_outdoor_source: bool = False


@dataclass(frozen=True, slots=True)
class QuickRoomSettings:
    """The room-level settings of the quick setup, in °C and seconds.

    ``off_temperature`` is the summer cutoff and stays ``None`` without an
    outdoor source.
    """

    tolerance: float
    window_open_delay_seconds: int
    window_close_delay_seconds: int
    door_open_delay_seconds: int
    door_close_delay_seconds: int
    off_temperature: int | None


@dataclass(frozen=True, slots=True)
class QuickTrvSettings:
    """One TRV's advanced-step settings, as the quick setup derives them."""

    calibration_output: CalibrationOutput
    calibration_mode: CalibrationMode
    mpc_v2_plant_preset: MpcV2PlantPreset
    protect_overheating: bool
    no_off_system_mode: bool
    heat_auto_swapped: bool
    valve_maintenance: bool
    child_lock: bool
    homematicip: bool
    keep_sensor_selection: bool


_BATHROOM_TOLERANCE: Final = 0.1
_OTHER_ROOM_TOLERANCE: Final = 0.3
_BATHROOM_WINDOW_DELAYS_SECONDS: Final = (60, 60)
_OTHER_ROOM_WINDOW_DELAYS_SECONDS: Final = (120, 180)
_DOOR_DELAYS_SECONDS: Final = (150, 90)
_BATHROOM_OFF_TEMPERATURE: Final = 17
_OTHER_ROOM_OFF_TEMPERATURE: Final = 16


def room_settings(room: QuickRoom) -> QuickRoomSettings:
    """Return the room-level settings the quick setup stores for ``room``."""
    bathroom = room.room_type is RoomType.BATHROOM
    window_open, window_close = (
        _BATHROOM_WINDOW_DELAYS_SECONDS
        if bathroom
        else _OTHER_ROOM_WINDOW_DELAYS_SECONDS
    )
    door_open, door_close = _DOOR_DELAYS_SECONDS
    off_temperature = None
    if room.has_outdoor_source:
        off_temperature = (
            _BATHROOM_OFF_TEMPERATURE if bathroom else _OTHER_ROOM_OFF_TEMPERATURE
        )
    return QuickRoomSettings(
        tolerance=_BATHROOM_TOLERANCE if bathroom else _OTHER_ROOM_TOLERANCE,
        window_open_delay_seconds=window_open,
        window_close_delay_seconds=window_close,
        door_open_delay_seconds=door_open,
        door_close_delay_seconds=door_close,
        off_temperature=off_temperature,
    )


def detected_calibration_output(facts: TrvFacts) -> CalibrationOutput:
    """Return the output the advanced step defaults to for these facts."""
    if facts.bound_sensor:
        return CalibrationOutput.TARGET_TEMP_BASED
    if facts.offset_write:
        return CalibrationOutput.LOCAL_BASED
    if facts.valve_write:
        return CalibrationOutput.DIRECT_VALVE_BASED
    return CalibrationOutput.TARGET_TEMP_BASED


def _regulates_without_calibration(facts: TrvFacts) -> bool:
    """Tell whether the TRV already regulates on the room temperature."""
    return facts.bound_sensor or facts.external_offset


def _calibration_choice(
    room: QuickRoom, output: CalibrationOutput
) -> tuple[CalibrationMode, MpcV2PlantPreset]:
    """Return the calibration mode and plant preset of a TRV that needs a correction."""
    if room.room_type is not RoomType.BATHROOM:
        return (
            CalibrationMode.MPC_V2_CALIBRATION,
            PLANT_PRESET_BY_ROOM_SIZE[room.room_size],
        )
    if output is CalibrationOutput.DIRECT_VALVE_BASED:
        return CalibrationMode.MPC_V2_CALIBRATION, MpcV2PlantPreset.SMALL_ROOM
    return CalibrationMode.AGGRESSIVE_CALIBRATION, MpcV2PlantPreset.AUTO


def trv_settings(room: QuickRoom, facts: TrvFacts) -> QuickTrvSettings:
    """Return the settings the quick setup stores for one TRV of ``room``."""
    output = detected_calibration_output(facts)
    if _regulates_without_calibration(facts):
        calibration_mode, plant_preset = (
            CalibrationMode.NO_CALIBRATION,
            MpcV2PlantPreset.AUTO,
        )
    else:
        calibration_mode, plant_preset = _calibration_choice(room, output)
    return QuickTrvSettings(
        calibration_output=output,
        calibration_mode=calibration_mode,
        mpc_v2_plant_preset=plant_preset,
        protect_overheating=True,
        no_off_system_mode=not facts.offers_off_mode,
        heat_auto_swapped=facts.heats_only_in_auto,
        valve_maintenance=True,
        child_lock=False,
        homematicip=facts.homematic,
        keep_sensor_selection=False,
    )
