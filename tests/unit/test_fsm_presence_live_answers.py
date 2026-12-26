"""An absence starts on live answers only, and knows whether its end was seen.

The last known answer of a silent source keeps a running absence going. It
starts none: a motion sensor whose battery dies after its last "off" does not
cool an occupied room.
"""

from datetime import UTC, datetime, timedelta

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm.presence import (
    PresenceParams,
    PresencePhase,
    PresenceState,
    advance,
    observe,
)

START = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)
PARAMS = PresenceParams(person_delay_seconds=600, room_delay_seconds=1800)
ANNA = "person.anna"
BEN = "person.ben"
MOTION = "binary_sensor.office_motion"


class Room:
    """A room that is asked every minute; ``states`` holds what sources report."""

    def __init__(self, **states) -> None:
        self.now = START
        self.persons = states.get("persons", {})
        self.sensors = states.get("sensors", {})
        self.state = PresenceState()
        self.seen = self.state
        self.step()

    def step(self) -> PresencePhase:
        self.seen = observe(
            self.state, persons=self.persons, sensors=self.sensors, now=self.now
        )
        self.state = advance(self.seen, now=self.now, params=PARAMS)
        return self.state.phase

    def wait(self, minutes: int) -> PresencePhase:
        for _ in range(minutes):
            self.now += timedelta(minutes=1)
            self.step()
        return self.state.phase


def test_a_motion_sensor_that_dies_after_off_cools_no_room():
    """Anna is at home the whole time, and comes home again later."""
    room = Room(persons={ANNA: True}, sensors={MOTION: False})
    room.wait(5)
    room.sensors[MOTION] = None
    assert room.wait(600) == PresencePhase.PRESENT

    room.persons[ANNA] = False
    room.wait(60)
    room.persons[ANNA] = True
    assert room.wait(600) == PresencePhase.PRESENT


def test_a_sensor_that_dies_during_an_absence_starts_none_after_the_return():
    room = Room(persons={ANNA: False}, sensors={MOTION: False})
    assert room.wait(30) == PresencePhase.AWAY
    room.sensors[MOTION] = None
    assert room.wait(600) == PresencePhase.AWAY

    room.persons[ANNA] = True

    assert room.wait(600) == PresencePhase.PRESENT


@pytest.mark.parametrize(
    ("kind", "source", "delay"), [("persons", ANNA, 10), ("sensors", MOTION, 30)]
)
def test_the_delay_starts_anew_when_a_source_answers_again(kind, source, delay):
    room = Room(**{kind: {source: False}})
    room.wait(delay - 1)
    getattr(room, kind)[source] = None
    assert room.wait(delay * 2) == PresencePhase.PRESENT

    getattr(room, kind)[source] = False
    room.step()
    assert room.wait(delay - 1) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY


def test_an_absence_of_all_persons_waits_for_the_room_delay():
    """A guest moves once in a while, and an ordinary sensor clears between."""
    room = Room(persons={ANNA: False}, sensors={MOTION: True})
    room.wait(60)

    for _ in range(6):
        room.sensors[MOTION] = False
        assert room.wait(29) == PresencePhase.PRESENT
        room.sensors[MOTION] = True
        assert room.wait(1) == PresencePhase.PRESENT
    room.sensors[MOTION] = False
    room.step()
    assert room.wait(30) == PresencePhase.AWAY


def test_both_delays_count_when_everybody_leaves_an_empty_room():
    room = Room(persons={ANNA: True}, sensors={MOTION: True})
    room.sensors[MOTION] = False
    room.step()
    room.wait(25)
    room.persons[ANNA] = False
    room.step()

    assert room.wait(4) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY


@pytest.mark.parametrize(
    ("answers", "seen"),
    [
        ([True], True),
        ([None, True], False),
        ([None, None, True], False),
        ([None, False, True], True),
    ],
)
@pytest.mark.parametrize(("kind", "source"), [("persons", ANNA), ("sensors", MOTION)])
def test_a_return_is_seen_only_if_the_source_answered_before(
    kind, source, answers, seen
):
    room = Room(**{kind: {source: False}})
    assert room.wait(30) == PresencePhase.AWAY

    for answer in answers:
        getattr(room, kind)[source] = answer
        room.wait(1)

    assert room.state.phase == PresencePhase.PRESENT
    assert room.seen.return_seen == seen


def test_the_first_answer_after_a_restart_is_no_return_that_was_seen():
    room = Room(persons={ANNA: False, BEN: False})
    room.wait(10)
    room.state = PresenceState(
        phase=room.state.phase,
        persons=room.state.persons,
        persons_gone_since=room.state.persons_gone_since,
        started_at=room.state.started_at,
    )
    room.persons[ANNA] = True

    assert room.step() == PresencePhase.PRESENT
    assert room.seen.return_seen is False


answers = st.sampled_from([True, False, False, None])


@settings(max_examples=400, deadline=None)
@given(
    persons=st.integers(min_value=0, max_value=1),
    sensors=st.integers(min_value=0, max_value=1),
    sequence=st.lists(
        st.tuples(answers, answers, st.integers(min_value=-60, max_value=60)),
        max_size=40,
    ),
)
def test_no_absence_starts_while_a_source_it_rests_on_is_silent(
    persons, sensors, sequence
):
    """The room's sensors all say no, or without any the persons are all gone."""
    room = Room(
        persons=dict.fromkeys([ANNA][:persons]),
        sensors=dict.fromkeys([MOTION][:sensors]),
    )
    for person, sensor, minutes in sequence:
        room.now += timedelta(minutes=minutes)
        room.persons = dict.fromkeys(room.persons, person)
        room.sensors = dict.fromkeys(room.sensors, sensor)
        was_present = room.state.phase is PresencePhase.PRESENT
        if room.step() is PresencePhase.AWAY and was_present:
            resting_on = room.sensors or room.persons
            assert set(resting_on.values()) == {False}
