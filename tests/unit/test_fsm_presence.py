"""When a room counts as away: persons, presence sensors and their mix."""

from datetime import UTC, datetime, timedelta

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
    """A room whose sources report and whose region is asked every minute."""

    def __init__(self, *, persons=None, sensors=None, params=PARAMS) -> None:
        self.now = START
        self.persons = dict(persons or {})
        self.sensors = dict(sensors or {})
        self.params = params
        self.state = PresenceState()
        self.step()

    def step(self) -> PresencePhase:
        """Let the region see the sources and decide."""
        self.state = advance(
            observe(
                self.state, persons=self.persons, sensors=self.sensors, now=self.now
            ),
            now=self.now,
            params=self.params,
        )
        return self.state.phase

    def report(self, **answers) -> PresencePhase:
        """Take new answers of the sources, named by their object id."""
        for name, answer in answers.items():
            for sources in (self.persons, self.sensors):
                for entity_id in sources:
                    if entity_id.endswith(f".{name}"):
                        sources[entity_id] = answer
        return self.step()

    def wait(self, minutes: int) -> PresencePhase:
        """Let ``minutes`` pass, with a tick each minute."""
        for _ in range(minutes):
            self.now += timedelta(minutes=1)
            self.step()
        return self.state.phase


def test_all_persons_gone_for_the_delay_make_the_room_away():
    room = Room(persons={ANNA: True, BEN: True})

    room.report(anna=False)
    assert room.wait(60) == PresencePhase.PRESENT
    room.report(ben=False)
    assert room.wait(9) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY
    assert room.report(anna=True) == PresencePhase.PRESENT


def test_an_absence_starts_when_the_last_source_went_away():
    room = Room(persons={ANNA: True, BEN: True})
    room.report(anna=False)
    room.wait(20)
    room.report(ben=False)
    left_at = room.now

    room.wait(10)

    assert room.state.started_at == left_at


def test_a_room_with_a_sensor_goes_away_while_a_person_is_home():
    room = Room(persons={ANNA: True}, sensors={MOTION: True})

    room.report(office_motion=False)
    assert room.wait(29) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY
    assert room.report(office_motion=True) == PresencePhase.PRESENT


def test_a_room_with_a_sensor_alone_goes_away():
    room = Room(sensors={MOTION: False})

    assert room.wait(29) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY


def test_a_return_starts_the_room_delay_anew():
    """Whoever comes home warms the room for at least the room delay."""
    room = Room(persons={ANNA: True}, sensors={MOTION: False})
    room.report(anna=False)
    assert room.wait(30) == PresencePhase.AWAY

    assert room.report(anna=True) == PresencePhase.PRESENT
    returned_at = room.now
    assert room.wait(29) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY
    assert room.state.started_at == returned_at


def test_a_second_person_ends_the_absence_of_the_room():
    room = Room(persons={ANNA: True, BEN: False}, sensors={MOTION: False})
    assert room.wait(30) == PresencePhase.AWAY

    assert room.report(ben=True) == PresencePhase.PRESENT


def test_a_detection_keeps_the_room_present_while_all_persons_are_gone():
    """A guest in the room keeps it warm."""
    room = Room(persons={ANNA: True}, sensors={MOTION: True})

    room.report(anna=False)

    assert room.wait(600) == PresencePhase.PRESENT
    room.report(office_motion=False)
    assert room.wait(29) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY


@pytest.mark.parametrize("source", ["person", "sensor"])
def test_a_dropout_neither_starts_nor_ends_an_absence(source):
    kind, name = (
        ("persons", "anna") if source == "person" else ("sensors", "office_motion")
    )
    entity_id = ANNA if source == "person" else MOTION
    there = Room(**{kind: {entity_id: True}})
    there.report(**{name: None})
    assert there.wait(600) == PresencePhase.PRESENT

    away = Room(**{kind: {entity_id: False}})
    assert away.wait(30) == PresencePhase.AWAY
    away.report(**{name: None})
    assert away.wait(600) == PresencePhase.AWAY
    assert away.report(**{name: False}) == PresencePhase.AWAY


def test_a_source_that_never_had_a_state_counts_as_there():
    assert Room(persons={ANNA: False, BEN: None}).wait(600) == PresencePhase.PRESENT
    assert Room(sensors={MOTION: None}).wait(600) == PresencePhase.PRESENT
    assert (
        Room(persons={ANNA: False}, sensors={MOTION: None}).wait(600)
        == PresencePhase.PRESENT
    )


def test_the_first_answer_of_a_source_is_no_return():
    """A person first heard of at home ends the wait of nobody."""
    room = Room(persons={ANNA: None}, sensors={MOTION: False})
    room.wait(20)

    room.report(anna=True)

    assert room.wait(10) == PresencePhase.AWAY


def test_a_visit_between_two_decisions_ends_the_absence():
    """The decision can wait for a TRV's report; the visit is not forgotten."""
    room = Room(sensors={MOTION: False})
    assert room.wait(30) == PresencePhase.AWAY
    for answer in (True, False):
        room.state = observe(
            room.state, persons={}, sensors={MOTION: answer}, now=room.now
        )

    assert room.step() == PresencePhase.PRESENT


def test_an_absence_without_any_source_is_over():
    """The sources were taken out of the settings."""
    room = Room(persons={ANNA: False})
    assert room.wait(10) == PresencePhase.AWAY
    room.persons.clear()

    assert room.step() == PresencePhase.PRESENT


def test_a_longer_delay_does_not_end_a_running_absence():
    room = Room(persons={ANNA: False})
    assert room.wait(10) == PresencePhase.AWAY
    room.params = PresenceParams(person_delay_seconds=3600, room_delay_seconds=1800)

    assert room.wait(1) == PresencePhase.AWAY


def test_a_clock_set_back_does_not_prolong_the_delay():
    """The delay counts from the present at the latest."""
    room = Room(persons={ANNA: True})
    room.report(anna=False)
    room.now -= timedelta(hours=5)
    room.step()

    assert room.wait(9) == PresencePhase.PRESENT
    assert room.wait(1) == PresencePhase.AWAY


def test_a_clock_set_back_does_not_put_the_start_of_an_absence_ahead():
    room = Room(persons={ANNA: False})
    assert room.wait(10) == PresencePhase.AWAY
    room.now -= timedelta(hours=5)

    room.step()

    assert room.state.phase == PresencePhase.AWAY
    assert room.state.started_at == room.now
