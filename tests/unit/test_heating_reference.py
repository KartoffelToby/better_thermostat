"""The heating reference the anomaly evidence tracker learns.

While a room heats, the observer disturbance carries the error of the
radiator model: in the measured room with two TRVs about -0.03 K/min per
full valve opening on top of the baseline. The tracker learns that
heating shortfall and publishes the heating reference, the disturbance the
room usually reads at the opening in effect, with the observer reading. The
observer's disturbance at a step describes the interval that just ended, so
it reads the opening commanded at the step before.

Once learned, the shortfall learns only while the sustained loss watch read
`monitoring` on the last committed cycle; the tests of its holds start from
a room that reads it.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.core.snapshot import HeatingReference
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.dob import (
    DobParams,
)
from tests.factories import OBSERVER_STEP_SECONDS, make_snapshot, record_observer_step
from tests.heated_room import TARGET, HeatedRoom, Watch

SHORTFALL_KELVIN_PER_MIN = -0.03
DISTURBANCE_BOUND_KELVIN_PER_MIN = DobParams().max_abs_K_per_min
LEARNING_STEPS = round(6 * 3600.0 / OBSERVER_STEP_SECONDS) + 1

openings = st.floats(min_value=10.0, max_value=100.0, allow_nan=False)


def _heating_reference(tracker: AnomalyEvidenceTracker, now: float) -> HeatingReference:
    """Return the heating reference the tracker publishes with the observer reading."""
    evidence, _ = tracker.observe_snapshot(
        now_monotonic=now,
        room_temperature=20.0,
        room_temperature_filtered=20.0,
        outdoor_temperature=5.0,
        temperature_slope_kelvin_per_min=0.0,
        heat_loss_rate_kelvin_per_min=0.025,
        cooling_time_constant_minutes=None,
        trv_raw_temperatures={},
    )
    assert evidence.observer is not None
    reference = evidence.observer.heating_reference
    assert reference is not None
    return reference


def _heat(
    tracker: AnomalyEvidenceTracker,
    now: float,
    valve_percent: float,
    valve_percent_in_effect: float,
) -> float:
    """Record one heating step of a room whose shortfall is the fed one.

    The step commands ``valve_percent``; its disturbance reads the opening
    in effect. Returns the disturbance it fed.
    """
    disturbance = (
        tracker.disturbance_baseline_kelvin_per_min
        + SHORTFALL_KELVIN_PER_MIN * valve_percent_in_effect / 100.0
    )
    record_observer_step(
        tracker,
        now_monotonic=now,
        disturbance_kelvin_per_min=disturbance,
        commanded_valve_percent=valve_percent,
        learning_held=False,
    )
    return disturbance


@settings(max_examples=40, deadline=None)
@given(
    learning=st.lists(openings, min_size=LEARNING_STEPS, max_size=LEARNING_STEPS),
    probes=st.lists(openings, min_size=1, max_size=10),
)
def test_six_hours_of_heating_learn_the_disturbance_at_every_opening(
    learning: list[float], probes: list[float]
) -> None:
    """After 6 hours of heating steps the reference meets the fed disturbance.

    The openings change from step to step, between 10 % and 100 %.
    """
    tracker = AnomalyEvidenceTracker()
    now = 0.0
    in_effect = learning[0]
    for valve_percent in [learning[0], *learning]:
        now += OBSERVER_STEP_SECONDS
        _heat(tracker, now, valve_percent, in_effect)
        in_effect = valve_percent

    for valve_percent in probes:
        now += OBSERVER_STEP_SECONDS
        disturbance = _heat(tracker, now, valve_percent, in_effect)
        in_effect = valve_percent
        reference = _heating_reference(tracker, now + 1.0)

        assert reference.learned
        assert abs(reference.disturbance_kelvin_per_min - disturbance) <= 0.003


def _learned_tracker() -> tuple[AnomalyEvidenceTracker, float]:
    """Return a tracker after 6 hours of heating steps between 10 % and 100 %."""
    tracker = AnomalyEvidenceTracker()
    now = 0.0
    in_effect = 10.0
    for index in range(LEARNING_STEPS + 1):
        now += OBSERVER_STEP_SECONDS
        valve_percent = 10.0 + 90.0 * (index % 7) / 6.0
        _heat(tracker, now, valve_percent, in_effect)
        in_effect = valve_percent
    return tracker, now


def test_at_rest_the_heating_reference_is_the_baseline() -> None:
    """A shut valve in effect leaves nothing of the shortfall in the reference.

    The first step that commands it still reads the last opening; the next
    one reads the shut valve.
    """
    tracker, now = _learned_tracker()
    for _ in range(2):
        now += OBSERVER_STEP_SECONDS
        record_observer_step(
            tracker,
            now_monotonic=now,
            disturbance_kelvin_per_min=0.004,
            commanded_valve_percent=0.0,
            learning_held=False,
        )

    reference = _heating_reference(tracker, now + 1.0)

    assert reference.learned
    assert reference.heating_shortfall_kelvin_per_min < -0.02
    assert reference.disturbance_kelvin_per_min == (
        tracker.disturbance_baseline_kelvin_per_min
    )


def test_less_than_six_hours_of_heating_leave_the_reference_learning() -> None:
    """Short of 6 hours of heating steps the reference is the baseline alone."""
    tracker = AnomalyEvidenceTracker()
    now = 0.0
    for _ in range(LEARNING_STEPS - 2):
        now += OBSERVER_STEP_SECONDS
        _heat(tracker, now, 80.0, 80.0)

    reference = _heating_reference(tracker, now + 1.0)

    assert not reference.learned
    assert reference.heating_shortfall_kelvin_per_min < -0.02
    assert reference.disturbance_kelvin_per_min == (
        tracker.disturbance_baseline_kelvin_per_min
    )


def _found_loss(tracker: AnomalyEvidenceTracker, now: float) -> None:
    """Commit a cycle on which the sustained loss is found."""
    tracker.commit_cycle(
        make_snapshot(now_monotonic=now),
        AnomalyState(
            parasitic_loss=FaultSlot(phase=FaultPhase.ACTIVE, active_since=now)
        ),
        addressed_trvs=(),
        anomaly_detection=True,
        learning_held=True,
    )


def _monitoring_tracker() -> tuple[AnomalyEvidenceTracker, float]:
    """Return the tracker of a learned room whose last cycle read `monitoring`.

    The room heated and rested for 16 hours and was then held at its
    target. The steps the tests record after it commit no cycle, so the
    watch stays as it read.
    """
    room = HeatedRoom().learn()
    room.run(2.0, valve_percent=lambda _: 40.0, room_temperature=lambda _: TARGET)
    assert room.watches[-1] is Watch.MONITORING
    return room.tracker, room.now


def _heat_with(
    tracker: AnomalyEvidenceTracker,
    now: float,
    *,
    learning_held: bool,
    contact_open: bool = False,
    shortfall_kelvin_per_min: float = 1.5 * SHORTFALL_KELVIN_PER_MIN,
) -> float:
    """Record 2 hours of heating steps at 60 % with another shortfall."""
    for _ in range(24):
        now += OBSERVER_STEP_SECONDS
        tracker.record_mpc_v2_diagnostics(
            now_monotonic=now,
            room_temperature_hat=20.0,
            radiator_temperature_hat=40.0,
            disturbance_kelvin_per_min=tracker.disturbance_baseline_kelvin_per_min
            + shortfall_kelvin_per_min * 0.6,
            disturbance_at_bound=False,
            normalised_innovation=0.0,
            room_time_constant_minutes=480.0,
            k_rad_room_per_min=0.001,
            k_loss_per_min=1.0 / 480.0,
            learning_held=learning_held,
            commanded_valve_percent=60.0,
            room_temperature=20.0,
            contact_open=contact_open,
        )
    return now


def test_a_learned_shortfall_holds_while_a_loss_is_found() -> None:
    """The heat a found loss takes is not learned as the radiator's shortfall."""
    tracker, now = _monitoring_tracker()
    before = tracker.heating_shortfall_kelvin_per_min
    _found_loss(tracker, now)

    _heat_with(tracker, now, learning_held=False)

    assert tracker.heating_shortfall_kelvin_per_min == before


def test_a_learned_shortfall_holds_while_a_contact_is_open() -> None:
    """An open window or door teaches the shortfall nothing."""
    tracker, now = _monitoring_tracker()
    before = tracker.heating_shortfall_kelvin_per_min

    _heat_with(tracker, now, learning_held=False, contact_open=True)

    assert tracker.heating_shortfall_kelvin_per_min == before


def test_a_learned_shortfall_holds_while_learning_is_paused() -> None:
    """The user's pause of learning holds the shortfall too."""
    tracker, now = _monitoring_tracker()
    before = tracker.heating_shortfall_kelvin_per_min

    _heat_with(tracker, now, learning_held=True)

    assert tracker.heating_shortfall_kelvin_per_min == before


def test_a_learned_shortfall_follows_the_room_otherwise() -> None:
    """Without a reason to hold, the shortfall keeps learning."""
    tracker, now = _monitoring_tracker()
    before = tracker.heating_shortfall_kelvin_per_min

    _heat_with(tracker, now, learning_held=False)

    assert tracker.heating_shortfall_kelvin_per_min < before


def test_while_learning_the_shortfall_learns_whatever_the_detector_reads() -> None:
    """In the first 6 hours a found loss, and the hold it puts on learning, do not stop it.

    In a room where each heating cycle reads as a loss, a shortfall that
    waited for a room without one would never learn.
    """
    tracker = AnomalyEvidenceTracker()
    now = _heat_with(
        tracker,
        0.0,
        learning_held=False,
        shortfall_kelvin_per_min=SHORTFALL_KELVIN_PER_MIN,
    )
    before = tracker.heating_shortfall_kelvin_per_min
    _found_loss(tracker, now)

    _heat_with(tracker, now, learning_held=True)

    assert not tracker.heating_reference_learned
    assert tracker.heating_shortfall_kelvin_per_min != before


@settings(max_examples=60, deadline=None)
@given(
    steps=st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=100.0, allow_nan=False),
            st.floats(
                min_value=-DISTURBANCE_BOUND_KELVIN_PER_MIN,
                max_value=DISTURBANCE_BOUND_KELVIN_PER_MIN,
                allow_nan=False,
            ),
        ),
        min_size=1,
        max_size=150,
    )
)
def test_the_shortfall_stays_inside_the_observer_bound(
    steps: list[tuple[float, float]],
) -> None:
    """No opening and no disturbance carries the shortfall past the bound.

    The observer keeps its disturbance inside a bound of at least
    0.05 K/min. A deviation divided by a small opening would leave it.
    """
    tracker = AnomalyEvidenceTracker()
    for index, (valve_percent, disturbance) in enumerate(steps, start=1):
        record_observer_step(
            tracker,
            now_monotonic=index * OBSERVER_STEP_SECONDS,
            disturbance_kelvin_per_min=disturbance,
            commanded_valve_percent=valve_percent,
            learning_held=False,
        )

        assert (
            abs(tracker.heating_shortfall_kelvin_per_min)
            <= DISTURBANCE_BOUND_KELVIN_PER_MIN
        )
