"""Properties of the presence region over sequences of events.

Two rules hold whatever the sources do. A presence sensor that reports
somebody, and the return of a person, rule out an absence. A person at home
rules it out as well in a room without a presence sensor; with one, the room
itself decides.
"""

from datetime import UTC, datetime, timedelta

from hypothesis import given, settings, strategies as st

from custom_components.better_thermostat.core.fsm.presence import (
    PresenceParams,
    PresencePhase,
    PresenceState,
    advance,
    observe,
)

START = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)
PERSONS = ("person.anna", "person.ben")
SENSORS = ("binary_sensor.motion", "binary_sensor.desk")

answers = st.sampled_from([True, False, False, None])
readings = st.tuples(
    st.lists(answers, min_size=2, max_size=2),
    st.lists(answers, min_size=2, max_size=2),
    st.integers(min_value=-120, max_value=120),
)


@settings(max_examples=500, deadline=None)
@given(
    persons=st.integers(min_value=0, max_value=2),
    sensors=st.integers(min_value=0, max_value=2),
    person_delay=st.sampled_from([0, 60, 600]),
    room_delay=st.sampled_from([0, 60, 1800]),
    sequence=st.lists(readings, max_size=40),
)
def test_no_room_is_away_while_a_source_reports_somebody(
    persons, sensors, person_delay, room_delay, sequence
):
    """Minutes pass between the readings, and the clock may be set back."""
    params = PresenceParams(
        person_delay_seconds=person_delay, room_delay_seconds=room_delay
    )
    state = PresenceState()
    now = START
    known: dict[str, bool] = {}
    for person_answers, sensor_answers, minutes in sequence:
        now += timedelta(minutes=minutes)
        person_readings = dict(zip(PERSONS[:persons], person_answers, strict=False))
        sensor_readings = dict(zip(SENSORS[:sensors], sensor_answers, strict=False))
        returned = any(
            answer is True and known.get(person) is False
            for person, answer in person_readings.items()
        )
        was_away = state.phase is not PresencePhase.PRESENT

        state = advance(
            observe(state, persons=person_readings, sensors=sensor_readings, now=now),
            now=now,
            params=params,
        )

        known |= {
            source: answer
            for source, answer in (person_readings | sensor_readings).items()
            if answer is not None
        }
        if state.phase is PresencePhase.PRESENT:
            assert state.started_at is None
            continue
        assert persons or sensors
        assert not any(known.get(sensor, True) for sensor in sensor_readings)
        assert sensors or not any(known.get(person, True) for person in person_readings)
        assert not (returned and (was_away or room_delay))
        assert state.started_at is not None
        assert state.started_at <= now
