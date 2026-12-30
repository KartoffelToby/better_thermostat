"""The quick setup rules: room facts and TRV facts in, per-TRV settings out."""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils import const
from custom_components.better_thermostat.utils.calibration.modes import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    MpcV2PlantPreset,
)
from custom_components.better_thermostat.utils.quick_setup_rules import (
    QuickRoom,
    RoomSize,
    RoomType,
    trv_settings,
)
from custom_components.better_thermostat.utils.trv_facts import TrvFacts

LIVING_ROOM = QuickRoom(room_type=RoomType.LIVING, room_size=RoomSize.AUTO)

OFFSET_TRV = TrvFacts(offset_write=True, offers_off_mode=True)
VALVE_TRV = TrvFacts(valve_write=True, offers_off_mode=True)
OFFSET_AND_VALVE_TRV = TrvFacts(
    offset_write=True, valve_write=True, offers_off_mode=True
)


def test_room_choices_are_the_stored_option_values() -> None:
    """The room type and room size choices carry the values the form offers."""
    assert list(RoomType) == ["living", "bedroom", "bathroom", "kitchen", "other"]
    assert list(RoomSize) == ["small", "medium", "large", "auto"]


def test_const_re_exports_the_calibration_choices() -> None:
    """``utils/const.py`` hands out the calibration choices of the HA-free module."""
    assert const.CalibrationMode is CalibrationMode
    assert const.CalibrationOutput is CalibrationOutput


@pytest.mark.parametrize(
    ("facts", "calibration_output"),
    [
        (OFFSET_TRV, CalibrationOutput.LOCAL_BASED),
        (VALVE_TRV, CalibrationOutput.DIRECT_VALVE_BASED),
        (OFFSET_AND_VALVE_TRV, CalibrationOutput.LOCAL_BASED),
        (TrvFacts(), CalibrationOutput.TARGET_TEMP_BASED),
    ],
    ids=["offset", "valve", "offset-and-valve", "unidentified"],
)
def test_detected_channel_sets_the_calibration_output_with_mpc_v2(
    facts: TrvFacts, calibration_output: CalibrationOutput
) -> None:
    """A TRV is calibrated through its best detected channel with MPC v2."""
    settings = trv_settings(LIVING_ROOM, facts)

    assert settings.calibration_output is calibration_output
    assert settings.calibration_mode is CalibrationMode.MPC_V2_CALIBRATION


@pytest.mark.parametrize(
    ("room_size", "plant_preset"),
    [
        (RoomSize.SMALL, MpcV2PlantPreset.SMALL_ROOM),
        (RoomSize.MEDIUM, MpcV2PlantPreset.MEDIUM_ROOM),
        (RoomSize.LARGE, MpcV2PlantPreset.LARGE_ROOM),
        (RoomSize.AUTO, MpcV2PlantPreset.AUTO),
    ],
)
def test_room_size_sets_the_plant_preset(
    room_size: RoomSize, plant_preset: MpcV2PlantPreset
) -> None:
    """The room size picks the MPC v2 plant preset."""
    room = QuickRoom(room_type=RoomType.BEDROOM, room_size=room_size)

    assert trv_settings(room, OFFSET_TRV).mpc_v2_plant_preset is plant_preset


def test_bound_sensor_gets_no_calibration_on_the_target_temperature() -> None:
    """A TRV on a bound sensor runs no second control loop."""
    facts = TrvFacts(bound_sensor=True, offset_write=True, offers_off_mode=True)

    settings = trv_settings(LIVING_ROOM, facts)

    assert settings.calibration_mode is CalibrationMode.NO_CALIBRATION
    assert settings.calibration_output is CalibrationOutput.TARGET_TEMP_BASED


def test_spirit_external_offset_gets_no_calibration_on_the_detected_output() -> None:
    """A Spirit/ZWA021 whose offset selects its external sensor is not corrected."""
    facts = TrvFacts(
        external_offset=True, offset_write=True, valve_write=True, offers_off_mode=True
    )

    settings = trv_settings(LIVING_ROOM, facts)

    assert settings.calibration_mode is CalibrationMode.NO_CALIBRATION
    assert settings.calibration_output is CalibrationOutput.LOCAL_BASED


@pytest.mark.parametrize("homematic", [True, False])
def test_other_flags_keep_the_advanced_step_defaults(homematic: bool) -> None:
    """HomematicIP follows the integration; the user-only flags stay off."""
    facts = TrvFacts(offset_write=True, homematic=homematic, offers_off_mode=True)

    settings = trv_settings(LIVING_ROOM, facts)

    assert settings.homematicip is homematic
    assert settings.protect_overheating is True
    assert settings.child_lock is False
    assert settings.heat_auto_swapped is False
    assert settings.keep_sensor_selection is False
