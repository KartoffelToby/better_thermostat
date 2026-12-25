"""Absences that begin around midnight compare across it."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.expected_return import (
    AbsenceSample,
    expected_return,
)

BERLIN = ZoneInfo("Europe/Berlin")
TUESDAY = datetime(2026, 2, 3, tzinfo=BERLIN)


def _nights(clock: str, returned: str, dates: list[int]) -> list[AbsenceSample]:
    """Return absences begun in January at ``clock``, back at the next ``returned``."""
    samples = []
    for day in dates:
        began = datetime.fromisoformat(f"2026-01-{day:02}T{clock}")
        ended = datetime.fromisoformat(f"2026-01-{day:02}T{returned}")
        if ended <= began:
            ended += timedelta(days=1)
        samples.append(AbsenceSample(began, (ended - began).total_seconds() / 60))
    return samples


def _expected(samples, hour, minute, *, day=TUESDAY):
    start = day.replace(hour=hour, minute=minute)
    expected = expected_return(samples, start, start + timedelta(minutes=30))
    return None if expected is None else expected.strftime("%a %H:%M")


def test_a_start_after_midnight_belongs_to_the_evening_before():
    """Three Wednesdays at 00:10 are the nights of three Tuesdays."""
    wednesdays = _nights("00:10", "06:30", [7, 14, 21])

    assert _expected(wednesdays, 23, 45) == "Wed 06:30"
    assert _expected(wednesdays, 23, 45, day=TUESDAY - timedelta(days=1)) is None


def test_a_start_before_midnight_belongs_to_the_day_after():
    """Three Mondays at 23:45 are what a Tuesday at 00:10 compares with."""
    mondays = _nights("23:45", "06:30", [5, 12, 19])

    assert _expected(mondays, 0, 10) == "Tue 06:30"
    assert _expected(mondays, 0, 10, day=TUESDAY + timedelta(days=1)) is None


@pytest.mark.parametrize(
    ("clock", "compares"), [("01:45", True), ("01:46", False), ("21:45", True)]
)
def test_two_hours_are_measured_around_the_clock(clock, compares):
    dates = [7, 14, 21] if clock < "12" else [6, 13, 20]

    assert (_expected(_nights(clock, "06:30", dates), 23, 45) is not None) == compares


def test_the_group_shifts_with_the_weekday():
    """Saturday at 00:10 is a Friday night, and Monday at 00:10 a Sunday one."""
    friday_nights = _nights("00:10", "07:00", [6, 7, 8, 9, 10])
    assert _expected(friday_nights, 23, 45) == "Wed 07:00"

    with_a_weekend_night = _nights("00:10", "07:00", [6, 7, 8, 9, 12])
    assert _expected(with_a_weekend_night, 23, 45) is None


@settings(max_examples=400, deadline=None)
@given(
    began=st.datetimes(datetime(2026, 1, 1), datetime(2026, 12, 31)),
    samples=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=55),
            st.integers(min_value=-1440, max_value=1440),
            st.floats(min_value=60, max_value=1500),
        ),
        max_size=40,
    ),
)
def test_an_expectation_lies_within_a_day_after_any_start(began, samples):
    start = began.replace(tzinfo=BERLIN)
    past = [
        AbsenceSample(began - timedelta(days=days, minutes=shift), length)
        for days, shift, length in samples
    ]

    expected = expected_return(past, start, start)

    if expected is not None:
        elapsed = expected.astimezone(UTC) - start.astimezone(UTC)
        assert timedelta(0) <= elapsed <= timedelta(hours=24)
