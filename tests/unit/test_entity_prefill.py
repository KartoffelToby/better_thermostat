"""The choice of the entity a new entry suggests from the existing entries."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

from hypothesis import given, strategies as st

from custom_components.better_thermostat.utils.entity_prefill import suggested_entity

POOL = ["sensor.a", "sensor.b", "sensor.c", "sensor.d"]
START = datetime(2026, 1, 1, tzinfo=UTC)


def _at(day: int) -> datetime:
    return START + timedelta(days=day)


def test_no_stored_value_suggests_nothing():
    assert suggested_entity([], lambda _: True) is None


def test_the_value_used_by_the_most_entries_wins():
    stored = [
        ("sensor.a", _at(1)),
        ("sensor.b", _at(9)),
        ("sensor.a", _at(2)),
        ("sensor.a", _at(3)),
    ]

    assert suggested_entity(stored, lambda _: True) == "sensor.a"


def test_a_tie_goes_to_the_most_recently_created_entry():
    stored = [("sensor.a", _at(5)), ("sensor.b", _at(7)), ("sensor.c", _at(1))]

    assert suggested_entity(stored, lambda _: True) == "sensor.b"


def test_a_missing_entity_is_not_a_candidate():
    stored = [("sensor.a", _at(1)), ("sensor.a", _at(2)), ("sensor.b", _at(3))]

    assert suggested_entity(stored, lambda entity_id: entity_id != "sensor.a") == (
        "sensor.b"
    )


def test_an_unset_or_malformed_value_is_not_a_candidate():
    stored = [(None, _at(4)), ("", _at(3)), (7, _at(2)), ("sensor.a", _at(1))]

    assert suggested_entity(stored, lambda _: True) == "sensor.a"


stored_values = st.lists(
    st.tuples(
        st.one_of(st.sampled_from(POOL), st.none(), st.just(""), st.integers()),
        st.datetimes(
            min_value=datetime(2020, 1, 1),
            max_value=datetime(2030, 1, 1),
            timezones=st.just(UTC),
        ),
    ),
    max_size=12,
)
existing_ids = st.sets(st.sampled_from(POOL))


@given(stored=stored_values, existing=existing_ids)
def test_the_suggestion_is_a_stored_value_that_still_exists_or_nothing(
    stored, existing
):
    suggestion = suggested_entity(stored, existing.__contains__)

    candidates = {value for value, _ in stored if value in existing}
    if candidates:
        assert suggestion in candidates
    else:
        assert suggestion is None


@given(stored=stored_values, existing=existing_ids)
def test_no_other_candidate_beats_the_suggestion(stored, existing):
    suggestion = suggested_entity(stored, existing.__contains__)

    usable = [(value, at) for value, at in stored if value in existing]
    if not usable:
        return
    uses = Counter(value for value, _ in usable)
    newest = {
        value: max(at for other, at in usable if other == value) for value in uses
    }
    assert all(
        (uses[suggestion], newest[suggestion]) >= (uses[value], newest[value])
        for value in uses
    )
