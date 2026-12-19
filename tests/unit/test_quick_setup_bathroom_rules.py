"""The bathroom rules and the per-TRV flags of the quick setup."""

from __future__ import annotations

from homeassistant.const import UnitOfTemperature
from hypothesis import given, settings, strategies as st
import probatio as vol
import pytest

from custom_components.better_thermostat.adapters.base import DeviceChannels
from custom_components.better_thermostat.config_flow import (
    _advanced_draft,
    _AdvancedContext,
    _bound_sensor_errors,
    _build_advanced_fields,
    _valve_only_errors,
)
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

BATHROOM = QuickRoom(room_type=RoomType.BATHROOM, room_size=RoomSize.LARGE)


def _realistic_facts(facts: TrvFacts) -> bool:
    """Tell whether a device could report these facts together.

    A Spirit/ZWA021 external offset exists only on a writable offset, and a
    valve-only TRV exposes a valve and no offset.
    """
    if facts.external_offset and not facts.offset_write:
        return False
    return not (facts.valve_only and (not facts.valve_write or facts.offset_write))


trv_facts = st.builds(
    TrvFacts,
    offset_write=st.booleans(),
    valve_write=st.booleans(),
    valve_only=st.booleans(),
    bound_sensor=st.booleans(),
    external_offset=st.booleans(),
    homematic=st.booleans(),
    offers_off_mode=st.booleans(),
).filter(_realistic_facts)
rooms = st.builds(
    QuickRoom, room_type=st.sampled_from(RoomType), room_size=st.sampled_from(RoomSize)
)


@pytest.mark.parametrize(
    "facts",
    [
        TrvFacts(offset_write=True, offers_off_mode=True),
        TrvFacts(offset_write=True, valve_write=True, offers_off_mode=True),
        TrvFacts(offers_off_mode=True),
        TrvFacts(),
    ],
    ids=["offset", "offset-and-valve", "target-temperature", "unidentified"],
)
def test_bathroom_without_direct_valve_output_gets_aggressive_with_protection(
    facts: TrvFacts,
) -> None:
    """A bathroom TRV that is not driven by its valve heats up fast after airing."""
    settings = trv_settings(BATHROOM, facts)

    assert settings.calibration_mode is CalibrationMode.AGGRESSIVE_CALIBRATION
    assert settings.protect_overheating is True


@pytest.mark.parametrize("room_size", list(RoomSize))
@pytest.mark.parametrize(
    "facts",
    [TrvFacts(valve_write=True), TrvFacts(valve_write=True, valve_only=True)],
    ids=["valve", "valve-only"],
)
def test_bathroom_direct_valve_gets_mpc_v2_with_the_small_room_preset(
    facts: TrvFacts, room_size: RoomSize
) -> None:
    """A sole valve cannot run the aggressive mode, whatever the room size."""
    settings = trv_settings(
        QuickRoom(room_type=RoomType.BATHROOM, room_size=room_size), facts
    )

    assert settings.calibration_output is CalibrationOutput.DIRECT_VALVE_BASED
    assert settings.calibration_mode is CalibrationMode.MPC_V2_CALIBRATION
    assert settings.mpc_v2_plant_preset is MpcV2PlantPreset.SMALL_ROOM


def test_bathroom_trv_on_a_bound_sensor_gets_no_calibration() -> None:
    """A bound sensor already closes the loop, also in the bathroom."""
    settings = trv_settings(BATHROOM, TrvFacts(bound_sensor=True, valve_write=True))

    assert settings.calibration_mode is CalibrationMode.NO_CALIBRATION
    assert settings.calibration_output is CalibrationOutput.TARGET_TEMP_BASED


def test_bathroom_spirit_with_external_offset_gets_no_calibration() -> None:
    """The external-sensor offset needs no second correction in the bathroom."""
    facts = TrvFacts(external_offset=True, offset_write=True, valve_write=True)

    settings = trv_settings(BATHROOM, facts)

    assert settings.calibration_mode is CalibrationMode.NO_CALIBRATION


@given(room=rooms, facts=trv_facts)
def test_valve_maintenance_is_on_for_every_trv(
    room: QuickRoom, facts: TrvFacts
) -> None:
    assert trv_settings(room, facts).valve_maintenance is True


@given(room=rooms, facts=trv_facts)
def test_homematicip_is_on_exactly_for_a_homematicip_trv(
    room: QuickRoom, facts: TrvFacts
) -> None:
    assert trv_settings(room, facts).homematicip is facts.homematic


@given(room=rooms, facts=trv_facts)
def test_minimum_temperature_is_on_exactly_for_a_trv_without_an_off_mode(
    room: QuickRoom, facts: TrvFacts
) -> None:
    assert trv_settings(room, facts).no_off_system_mode is (not facts.offers_off_mode)


@given(room=rooms, facts=trv_facts)
def test_user_only_flags_keep_the_advanced_step_defaults(
    room: QuickRoom, facts: TrvFacts
) -> None:
    result = trv_settings(room, facts)

    assert result.child_lock is False
    assert result.heat_auto_swapped is False
    assert result.keep_sensor_selection is False


def _context(facts: TrvFacts) -> _AdvancedContext:
    return _AdvancedContext(
        entity_id="climate.trv",
        channels=DeviceChannels(
            offset_write=facts.offset_write, valve_write=facts.valve_write
        ),
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=facts.homematic,
        has_auto=False,
        valve_only=facts.valve_only,
        bound_sensor=facts.bound_sensor,
    )


@given(room=rooms, facts=trv_facts)
@settings(max_examples=300)
def test_every_result_passes_the_bound_sensor_and_valve_only_validators(
    room: QuickRoom, facts: TrvFacts
) -> None:
    draft = _advanced_draft(trv_settings(room, facts))
    context = _context(facts)

    assert _bound_sensor_errors(context, draft) == {}
    assert _valve_only_errors(context, draft) == {}


@given(room=rooms, facts=trv_facts)
@settings(max_examples=300)
def test_every_result_is_a_valid_stored_per_trv_setting(
    room: QuickRoom, facts: TrvFacts
) -> None:
    draft = _advanced_draft(trv_settings(room, facts))
    fields = _build_advanced_fields(
        sources=[],
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=facts.homematic,
        has_auto=False,
        channels=DeviceChannels(
            offset_write=facts.offset_write, valve_write=facts.valve_write
        ),
        system_unit=UnitOfTemperature.CELSIUS,
    )

    accepted = vol.Schema(dict(fields))(draft)

    assert accepted == draft
