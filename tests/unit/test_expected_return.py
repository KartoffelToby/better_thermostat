"""When somebody is expected back, learned from past absences."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.expected_return import (
    AbsenceSample,
    expected_return,
    kept_samples,
    sample_of,
)

BERLIN = ZoneInfo("Europe/Berlin")
MONDAY = datetime(2026, 2, 2, tzinfo=BERLIN)


def _sample(weeks_ago: int, began: str, returned: str, *, weekday=0) -> AbsenceSample:
    """Return an absence on a weekday; ``+1`` puts the return on the next day."""
    day = (MONDAY - timedelta(weeks=weeks_ago) + timedelta(days=weekday)).date()
    next_day = returned.endswith("+1")
    start = datetime.fromisoformat(f"{day}T{began}")
    end = datetime.fromisoformat(f"{day}T{returned.removesuffix('+1')}")
    end += timedelta(days=next_day)
    return AbsenceSample(start, (end - start).total_seconds() / 60)


def _expected(samples, began="08:00", *, day=MONDAY, after=timedelta(hours=1)):
    hour, minute = map(int, began.split(":"))
    start = day.replace(hour=hour, minute=minute)
    expected = expected_return(samples, start, start + after)
    return None if expected is None else expected.strftime("%a %H:%M")


def test_three_absences_on_the_weekday_give_their_median():
    samples = [
        _sample(1, "08:00", "17:00"),
        _sample(2, "07:30", "17:40"),
        _sample(3, "08:20", "17:10"),
    ]

    assert _expected(samples) == "Mon 17:10"
    assert _expected(samples[:2]) is None


def test_only_absences_begun_at_a_similar_time_compare():
    samples = [_sample(week, "08:00", "17:00") for week in (1, 2, 3)]

    assert _expected(samples, "10:00") == "Mon 17:00"
    assert _expected(samples, "10:01") is None
    assert _expected(samples, "06:00") == "Mon 17:00"


def test_five_absences_from_monday_to_friday_stand_in_for_the_weekday():
    samples = [
        _sample(1, "08:00", f"17:{minute}", weekday=weekday)
        for weekday, minute in enumerate(("00", "05", "10", "15", "20"))
    ]

    assert _expected(samples) == "Mon 17:10"
    assert _expected(samples[:4]) is None


def test_a_weekend_does_not_stand_in_for_a_weekday():
    weekend = [
        _sample(week, "08:00", "12:00", weekday=weekday)
        for week in (1, 2, 3)
        for weekday in (5, 6)
    ]
    saturday = MONDAY + timedelta(days=5)

    assert _expected(weekend) is None
    assert _expected(weekend[:5], day=saturday) == "Sat 12:00"


@pytest.mark.parametrize(
    ("last_return", "expected"), [("18:30", "Mon 17:00"), ("18:32", None)]
)
def test_returns_that_spread_give_no_expectation(last_return, expected):
    """The middle half of 17:00, 17:00, 17:00, x, x spreads by x minus 17:00."""
    samples = [_sample(week, "08:00", "17:00") for week in (1, 2, 3)]
    samples += [_sample(week, "08:00", last_return) for week in (4, 5)]

    assert _expected(samples) == expected


def test_an_absence_of_more_than_a_day_gives_no_expectation():
    samples = [_sample(week, "08:00", "17:00") for week in (1, 2, 3)]

    assert _expected(samples, after=timedelta(hours=24)) == "Mon 17:00"
    assert _expected(samples, after=timedelta(hours=24, minutes=1)) is None


def test_an_absence_past_midnight():
    samples = [_sample(week, "22:00", "06:30+1") for week in (1, 2, 3)]

    assert _expected(samples, "22:30") == "Tue 06:30"


@pytest.mark.parametrize(
    ("change_on", "utc_hour"), [("2026-03-28", 7), ("2026-10-24", 8)]
)
def test_the_change_of_the_clocks_moves_no_return(change_on, utc_hour):
    """The clocks change in the night from Saturday to Sunday."""
    saturday = datetime.fromisoformat(f"{change_on}T22:00").replace(tzinfo=BERLIN)
    samples = [
        AbsenceSample(saturday.replace(tzinfo=None) - timedelta(weeks=week), 11 * 60)
        for week in (1, 2, 3)
    ]

    expected = expected_return(samples, saturday, saturday)

    assert expected is not None
    assert expected.strftime("%a %H:%M") == "Sun 09:00"
    assert expected.astimezone(UTC).hour == utc_hour


def test_a_sample_holds_local_times_over_the_change_of_the_clocks():
    left = datetime(2026, 3, 28, 22, 0, tzinfo=BERLIN)
    returned = datetime(2026, 3, 29, 9, 0, tzinfo=BERLIN)

    assert sample_of(left, returned) == AbsenceSample(
        datetime(2026, 3, 28, 22, 0), 11 * 60
    )


@pytest.mark.parametrize(
    ("minutes", "counts"), [(59, False), (60, True), (1440, True), (1441, False)]
)
def test_what_length_makes_a_sample(minutes, counts):
    left = MONDAY.replace(hour=8)

    sample = sample_of(left, left + timedelta(minutes=minutes))

    assert (sample is not None) == counts


def test_old_samples_and_all_beyond_two_hundred_are_dropped():
    now = MONDAY.replace(hour=12)
    eight_weeks_old = _sample(8, "12:00", "14:00")
    older = _sample(8, "11:59", "14:00")
    assert kept_samples([older, eight_weeks_old], now) == (eight_weeks_old,)

    many = [
        AbsenceSample(datetime(2026, 1, 20) + timedelta(hours=hour), 60)
        for hour in range(250)
    ]
    assert kept_samples(many, now) == tuple(many[-200:])


starts = st.datetimes(min_value=datetime(2026, 1, 1), max_value=datetime(2026, 12, 31))


@settings(max_examples=400, deadline=None)
@given(
    began=starts,
    samples=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=55),
            st.integers(min_value=-150, max_value=150),
            st.floats(min_value=60, max_value=1440),
        ),
        max_size=40,
    ),
    waited=st.integers(min_value=0, max_value=1500),
)
def test_an_expectation_lies_within_a_day_after_the_start(began, samples, waited):
    start = began.replace(tzinfo=BERLIN)
    past = [
        AbsenceSample(began - timedelta(days=days, minutes=shift), length)
        for days, shift, length in samples
    ]

    expected = expected_return(past, start, start + timedelta(minutes=waited))

    if expected is not None:
        assert (
            timedelta(0)
            <= expected.astimezone(UTC) - start.astimezone(UTC)
            <= timedelta(hours=24)
        )
