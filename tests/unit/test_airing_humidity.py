"""An airing ends when the moisture is out of the room."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
import math

from hypothesis import given, strategies as st
import pytest

from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringObservation,
    AiringParams,
    AiringPhase,
    AiringReason,
    AiringState,
    step as airing_step,
)

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
ROOM = 24.0
FREEZING = 0.0
MILD = 15.0


def step(state: AiringState, observation: AiringObservation) -> AiringState:
    """Step the region of a room that may cool as far as it likes."""
    return airing_step(
        state, observation, AiringParams(temperature_drop_kelvin=math.inf)
    )


def _saturation(temperature: float) -> float:
    """Return the water vapour in g/m³ that saturates air of this temperature."""
    pressure = 6.112 * math.exp(17.62 * temperature / (243.12 + temperature))
    return 216.7 * pressure / (273.15 + temperature)


def _relative(absolute: float, temperature: float = ROOM) -> float:
    """Return the relative humidity a sensor shows for this much vapour."""
    return 100.0 * absolute / _saturation(temperature)


def _seen(
    seconds: float,
    relative_humidity: float | None,
    *,
    window_open: bool | None = None,
    room_temperature: float | None = ROOM,
    outdoor_temperature: float | None = FREEZING,
) -> AiringObservation:
    """Return what the thermostat sees right after its humidity sensor reported."""
    now = OPENED_AT + timedelta(seconds=seconds)
    return AiringObservation(
        now=now,
        now_monotonic=seconds,
        would_heat=True,
        window_open=window_open,
        room_temperature=room_temperature,
        relative_humidity=relative_humidity,
        humidity_reported_at=now,
        outdoor_temperature=outdoor_temperature,
    )


def _air(observations: Iterable[AiringObservation]) -> AiringState:
    """Return the region after an airing the observations describe."""
    state: AiringState = AiringClosed()
    for observation in observations:
        state = step(state, observation)
    return state


def _minutes(
    course: Callable[[int], float | None],
    until: int,
    outdoor_temperature: float | None = FREEZING,
) -> list[AiringObservation]:
    """Return one observation a minute of a room whose vapour takes a course."""
    observations: list[AiringObservation] = []
    for minute in range(until + 1):
        absolute = course(minute)
        observations.append(
            _seen(
                minute * 60.0,
                None if absolute is None else _relative(absolute),
                window_open=True if minute == 0 else None,
                outdoor_temperature=outdoor_temperature,
            )
        )
    return observations


def _finished_after(state: AiringState) -> float:
    assert isinstance(state, AiringFinished)
    return (state.finished_at - state.started_at).total_seconds() / 60.0


def test_a_room_whose_moisture_is_out_is_finished():
    """The airing is over within eight minutes after the fall has ended."""
    state = _air(_minutes(lambda minute: max(9.0, 17.0 - 0.8 * minute), 18))

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.HUMIDITY
    assert 10 <= _finished_after(state) <= 18


def test_moisture_that_still_leaves_outlasts_the_time_limit():
    """At 0 °C ten minutes would end an airing whose humidity tells nothing."""
    state = _air(_minutes(lambda minute: 17.0 - 0.5 * minute, 20))

    assert state.phase is AiringPhase.AIRING


@pytest.mark.parametrize(
    "course",
    [
        lambda minute: max(9.1, 10.0 - 0.3 * minute),
        lambda minute: 10.0,
        lambda minute: None,
        lambda minute: 10.0 + 0.2 * minute,
    ],
    ids=["small_fall", "no_report", "no_sensor", "damper_outside"],
)
def test_a_humidity_that_tells_nothing_leaves_the_time_limit(course):
    """The time limit decides for a room without a clear fall in humidity."""
    assert _air(_minutes(course, 9)).phase is AiringPhase.AIRING

    state = _air(_minutes(course, 10))

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TIME


def test_a_sensor_that_drops_out_leaves_the_time_limit():
    """The fall seen before says nothing about a room nobody measures any more."""
    state = _air(
        _minutes(lambda minute: 17.0 - 0.5 * minute if minute < 12 else None, 12)
    )

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TIME


def test_a_missing_room_temperature_is_no_humidity_reading():
    """The vapour in the air cannot be told from the relative humidity alone."""
    state = _air(
        _seen(
            minute * 60.0,
            80.0 - 4.0 * minute,
            window_open=True if minute == 0 else None,
            room_temperature=None,
        )
        for minute in range(11)
    )

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TIME


def test_a_fall_counts_from_the_highest_humidity_of_the_airing():
    """After a shower the humidity still rises while the window is open."""

    def shower(minute: int) -> float:
        if minute <= 5:
            return 10.0 + minute
        return max(10.0, 15.0 - (minute - 5))

    running = _air(_minutes(shower, 10, outdoor_temperature=MILD))
    assert running.phase is AiringPhase.AIRING

    state = _air(_minutes(shower, 20, outdoor_temperature=MILD))
    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.HUMIDITY


def test_the_last_airing_leaves_no_humidity_behind():
    """The fall of a second airing counts from the air it starts with."""
    first = _minutes(lambda minute: 17.0 - 0.5 * minute, 6)
    closed = _seen(400.0, _relative(9.0), window_open=False)
    second = [
        _seen(
            500.0 + 60.0 * minute,
            _relative(9.0),
            window_open=True if minute == 0 else None,
        )
        for minute in range(10)
    ]

    assert _air([*first, closed, *second]).phase is AiringPhase.AIRING


@given(
    samples=st.lists(st.integers(min_value=20, max_value=95), min_size=45, max_size=45),
    phase_seconds=st.integers(min_value=1, max_value=59),
    outdoor_temperature=st.sampled_from([FREEZING, 7.5, MILD]),
)
def test_a_sensor_that_reports_on_change_gives_the_same_result(
    samples, phase_seconds, outdoor_temperature
):
    """A sensor in steps of 1 % repeats itself or stays silent between two steps."""

    def result(reports_on_change: bool) -> AiringState:
        state = step(
            AiringClosed(),
            _seen(
                0.0,
                samples[0],
                window_open=True,
                outdoor_temperature=outdoor_temperature,
            ),
        )
        shown = samples[0]
        for minute, sample in enumerate(samples[1:]):
            if sample != shown or not reports_on_change:
                state = step(
                    state,
                    _seen(
                        60.0 * minute + phase_seconds,
                        sample,
                        outdoor_temperature=outdoor_temperature,
                    ),
                )
            shown = sample
            state = step(
                state,
                _seen(
                    60.0 * (minute + 1), shown, outdoor_temperature=outdoor_temperature
                ),
            )
        return state

    every_minute, on_change = result(False), result(True)

    assert every_minute.phase is on_change.phase
    if isinstance(every_minute, AiringFinished):
        assert isinstance(on_change, AiringFinished)
        assert on_change.reason is every_minute.reason
        later = on_change.finished_at - every_minute.finished_at
        assert timedelta(0) <= later < timedelta(minutes=1)


@given(
    readings=st.lists(
        st.tuples(
            st.none() | st.floats(min_value=0, max_value=100),
            st.none() | st.floats(min_value=-10, max_value=40),
        ),
        min_size=181,
        max_size=181,
    ),
    outdoor_temperature=st.none() | st.floats(min_value=-30, max_value=40),
)
def test_every_airing_is_finished_within_three_hours(readings, outdoor_temperature):
    """No course of the readings keeps an airing going."""
    state = _air(
        _seen(
            minute * 60.0,
            humidity,
            window_open=True if minute == 0 else None,
            room_temperature=temperature,
            outdoor_temperature=outdoor_temperature,
        )
        for minute, (humidity, temperature) in enumerate(readings)
    )

    assert state.phase is AiringPhase.FINISHED


def test_a_fall_that_speeds_up_all_the_time_is_finished_within_three_hours():
    """The slowest end there is: a 40 °C room that dries ever faster to 0 %."""
    hot = 40.0
    full = _saturation(hot)

    def drying(minute: int) -> float:
        if minute == 0:
            return full
        return max(0.0, full - 1.01 * 1.27 ** ((minute - 30) / 8))

    states = [
        _air(
            _seen(
                minute * 60.0,
                min(100.0, _relative(drying(minute), hot)),
                window_open=True if minute == 0 else None,
                room_temperature=hot,
                outdoor_temperature=MILD,
            )
            for minute in range(until + 1)
        )
        for until in (120, 180)
    ]

    assert [state.phase for state in states] == [
        AiringPhase.AIRING,
        AiringPhase.FINISHED,
    ]
