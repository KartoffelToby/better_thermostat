"""A heat source is flagged only when the room itself cools less than passively.

The slow baseline learns from heating steps as well, so at rest it stands
too low and the observer's deviation from it reads a gain in a room that
only cools down. The room has to confirm the gain: its cooling residual,
read over the last 60 to 90 minutes, says how much less it cooled than it
does by itself.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
    HeatSourceStrength,
    SourceReading,
)
from tests.factories import record_observer_step
from tests.heated_room import (
    CYCLE_SECONDS,
    LEARNING_OPENINGS_PERCENT,
    PASSIVE_KELVIN_PER_MIN,
    TARGET,
    HeatedRoom,
)

CYCLE_MINUTES = CYCLE_SECONDS / 60.0


def _rest(
    room: HeatedRoom,
    *,
    minutes: float,
    residual_kelvin_per_min: float,
    disturbance_kelvin_per_min: float,
) -> list[HeatSourceStrength]:
    """Keep the valve shut while the room moves at its passive rate plus a residual."""
    strengths: list[HeatSourceStrength] = []
    for _ in range(round(minutes / CYCLE_MINUTES)):
        room.cycle(
            valve_percent=0.0,
            room_temperature=room.room_temperature
            + (PASSIVE_KELVIN_PER_MIN + residual_kelvin_per_min) * CYCLE_MINUTES,
            disturbance_kelvin_per_min=disturbance_kelvin_per_min,
        )
        strengths.append(room.tracker.heat_source_strength)
    return strengths


def _quiet_room() -> HeatedRoom:
    """Return a room that cooled at its passive rate for four hours of rest."""
    room = HeatedRoom()
    _rest(
        room, minutes=240, residual_kelvin_per_min=0.0, disturbance_kelvin_per_min=0.0
    )
    assert room.tracker.source_reading is SourceReading.LIVE
    assert room.tracker.heat_source_strength is HeatSourceStrength.NONE
    return room


def test_a_gain_the_cooling_room_does_not_show_is_no_source() -> None:
    """A deviation above the strong threshold flags nothing while the room cools passively."""
    room = _quiet_room()

    strengths = _rest(
        room, minutes=360, residual_kelvin_per_min=0.0, disturbance_kelvin_per_min=0.03
    )

    assert set(strengths) == {HeatSourceStrength.NONE}


def test_a_gain_the_room_confirms_is_a_source_until_the_room_cools_again() -> None:
    """The flag starts with both readings and ends with the room's, deviation or not."""
    room = _quiet_room()

    held = _rest(
        room,
        minutes=180,
        residual_kelvin_per_min=0.006,
        disturbance_kelvin_per_min=0.012,
    )
    assert held[-1] is HeatSourceStrength.WEAK

    cooling = _rest(
        room, minutes=120, residual_kelvin_per_min=0.0, disturbance_kelvin_per_min=0.012
    )
    assert cooling[-1] is HeatSourceStrength.NONE


def test_a_source_ends_when_the_deviation_is_gone() -> None:
    """The deviation keeps its own release, whatever the room does."""
    room = _quiet_room()
    _rest(
        room,
        minutes=180,
        residual_kelvin_per_min=0.006,
        disturbance_kelvin_per_min=0.012,
    )
    assert room.tracker.heat_source_active

    strengths = _rest(
        room, minutes=240, residual_kelvin_per_min=0.006, disturbance_kelvin_per_min=0.0
    )

    assert strengths[-1] is HeatSourceStrength.NONE


@pytest.mark.parametrize(
    ("residual", "started", "held"),
    [(0.0070, True, True), (0.0042, False, True), (0.0, False, False)],
)
def test_the_residual_has_a_band_between_start_and_release(
    residual: float, started: bool, held: bool
) -> None:
    """A residual between 0.003 and 0.0055 K/min starts no source and ends none."""
    fresh = _quiet_room()
    _rest(
        fresh,
        minutes=240,
        residual_kelvin_per_min=residual,
        disturbance_kelvin_per_min=0.012,
    )
    assert fresh.tracker.heat_source_active is started

    flagged = _quiet_room()
    _rest(
        flagged,
        minutes=180,
        residual_kelvin_per_min=0.008,
        disturbance_kelvin_per_min=0.012,
    )
    assert flagged.tracker.heat_source_active
    _rest(
        flagged,
        minutes=240,
        residual_kelvin_per_min=residual,
        disturbance_kelvin_per_min=0.02,
    )
    assert flagged.tracker.heat_source_active is held


def test_two_days_of_heating_and_passive_rest_flag_no_heat_source() -> None:
    """The room of ticket 09: its baseline stands low at rest, the room only cools."""
    room = HeatedRoom()

    for _ in range(12):
        for start in range(24):
            room.cycle(
                valve_percent=LEARNING_OPENINGS_PERCENT[
                    start // 4 % len(LEARNING_OPENINGS_PERCENT)
                ],
                room_temperature=TARGET,
            )
            assert not room.tracker.heat_source_active
        for _ in range(24):
            room.cycle(
                valve_percent=0.0,
                room_temperature=room.room_temperature
                + PASSIVE_KELVIN_PER_MIN * CYCLE_MINUTES,
            )
            assert not room.tracker.heat_source_active

    assert room.now == pytest.approx(48 * 3600.0)


@pytest.mark.parametrize("phase_minutes", range(0, 45, 5))
def test_a_room_that_rises_by_two_kelvin_in_an_hour_is_found_in_half_an_hour(
    phase_minutes: int,
) -> None:
    """The rise starts anywhere between two steps of the 0.1 K sensor."""
    room = _quiet_room()
    _rest(
        room,
        minutes=phase_minutes,
        residual_kelvin_per_min=0.0,
        disturbance_kelvin_per_min=0.0,
    )

    rise = 2.0 / 60.0
    _rest(
        room,
        minutes=30,
        residual_kelvin_per_min=rise - PASSIVE_KELVIN_PER_MIN,
        disturbance_kelvin_per_min=rise,
    )

    assert room.tracker.heat_source_active


def test_a_strong_source_needs_a_residual_a_weak_one_does_not_reach() -> None:
    """The strong deviation alone grades a weakly confirmed gain as weak."""
    weak = _quiet_room()
    strengths = _rest(
        weak,
        minutes=240,
        residual_kelvin_per_min=0.0095,
        disturbance_kelvin_per_min=0.03,
    )
    assert strengths[-1] is HeatSourceStrength.WEAK
    assert HeatSourceStrength.STRONG not in strengths

    strong = _quiet_room()
    strengths = _rest(
        strong,
        minutes=240,
        residual_kelvin_per_min=0.016,
        disturbance_kelvin_per_min=0.03,
    )
    assert strengths[-1] is HeatSourceStrength.STRONG


def test_a_strong_source_weakens_when_the_room_slows_down() -> None:
    """Below its residual release a strong source is a weak one."""
    room = _quiet_room()
    _rest(
        room,
        minutes=240,
        residual_kelvin_per_min=0.016,
        disturbance_kelvin_per_min=0.03,
    )
    assert room.tracker.heat_source_strength is HeatSourceStrength.STRONG

    assert (
        _rest(
            room,
            minutes=120,
            residual_kelvin_per_min=0.0115,
            disturbance_kelvin_per_min=0.03,
        )[-1]
        is HeatSourceStrength.STRONG
    )
    assert (
        _rest(
            room,
            minutes=120,
            residual_kelvin_per_min=0.005,
            disturbance_kelvin_per_min=0.03,
        )[-1]
        is HeatSourceStrength.WEAK
    )


def test_an_unknown_cooling_residual_starts_no_source() -> None:
    """Without a committed hour of room readings nothing confirms the gain."""
    tracker = AnomalyEvidenceTracker()

    for index in range(96):
        record_observer_step(
            tracker,
            now_monotonic=index * CYCLE_SECONDS,
            disturbance_kelvin_per_min=0.03,
            commanded_valve_percent=0.0,
        )

    assert tracker.source_reading is SourceReading.LIVE
    assert tracker.heat_source_reading is SourceReading.HELD
    assert tracker.heat_source_strength is HeatSourceStrength.NONE


def test_an_open_contact_holds_the_source_that_was_found() -> None:
    """The residual is unknown while a contact is open, so the flag keeps its value."""
    room = _quiet_room()
    _rest(
        room,
        minutes=180,
        residual_kelvin_per_min=0.006,
        disturbance_kelvin_per_min=0.012,
    )
    assert room.tracker.heat_source_reading is SourceReading.LIVE

    record_observer_step(
        room.tracker,
        now_monotonic=room.now + CYCLE_SECONDS,
        disturbance_kelvin_per_min=0.0,
        commanded_valve_percent=0.0,
        contact_open=True,
    )

    assert room.tracker.heat_source_strength is HeatSourceStrength.WEAK
    assert room.tracker.heat_source_reading is SourceReading.HELD


def test_the_loss_flag_reads_the_deviation_alone() -> None:
    """A loss at rest shows in a room that cools at its passive rate, as before."""
    room = _quiet_room()

    _rest(
        room, minutes=180, residual_kelvin_per_min=0.0, disturbance_kelvin_per_min=-0.01
    )
    assert room.tracker.cool_source_active

    unread = AnomalyEvidenceTracker()
    for index in range(96):
        record_observer_step(
            unread,
            now_monotonic=index * CYCLE_SECONDS,
            disturbance_kelvin_per_min=-0.01,
            commanded_valve_percent=0.0,
        )
    assert unread.cool_source_active
