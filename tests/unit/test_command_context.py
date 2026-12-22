"""The contexts Better Thermostat writes under."""

from unittest.mock import patch

from homeassistant.core import Context
from homeassistant.helpers.entity import CONTEXT_RECENT_TIME_SECONDS, Entity

from custom_components.better_thermostat.utils.command_context import (
    OWN_CONTEXT_MEMORY,
    CommandContexts,
    call_context,
    derive_context,
    pass_call_context,
)
from custom_components.better_thermostat.utils.helpers import is_own_context
from tests.factories import ThermostatStandIn

_NOW = 1_000_000.0


def _entity_answering(context: Context | None, set_at: float | None) -> Entity:
    entity = Entity()
    entity._context = context
    entity._context_set = set_at
    return entity


class TestDeriveContext:
    def test_a_derived_context_names_its_origin_and_carries_no_user(self):
        """A write under a user's id would be held to that user's rights."""
        origin = Context(user_id="a-user")
        derived = derive_context(origin)
        assert derived.parent_id == origin.id
        assert derived.user_id is None
        assert derived.id != origin.id

    def test_without_an_origin_the_context_has_neither(self):
        derived = derive_context(None)
        assert derived.parent_id is None
        assert derived.user_id is None


class TestCallContext:
    def test_a_recent_call_is_the_cause(self):
        call = Context(user_id="a-user")
        entity = _entity_answering(call, _NOW - 1.0)
        with patch("time.time", return_value=_NOW):
            assert call_context(entity) is call

    def test_a_call_older_than_home_assistant_traces_is_no_cause(self):
        entity = _entity_answering(Context(), _NOW - CONTEXT_RECENT_TIME_SECONDS - 0.1)
        with patch("time.time", return_value=_NOW):
            assert call_context(entity) is None

    def test_an_entity_that_never_answered_a_call_has_no_cause(self):
        assert call_context(Entity()) is None

    def test_a_call_is_handed_on_to_the_thermostat(self):
        call = Context(user_id="a-user")
        switch = _entity_answering(call, _NOW - 1.0)
        thermostat = Entity()
        with patch("time.time", return_value=_NOW):
            pass_call_context(switch, thermostat)
        assert thermostat._context is call

    def test_nothing_is_handed_on_without_a_call(self):
        thermostat = Entity()
        pass_call_context(Entity(), thermostat)
        assert thermostat._context is None


class TestCommandContexts:
    def test_a_cycle_answers_the_latest_cause(self):
        contexts = CommandContexts()
        first, latest = Context(), Context(user_id="a-user")
        contexts.note_origin(first)
        contexts.note_origin(latest)
        contexts.note_origin(None)
        opened = contexts.open()
        assert opened.parent_id == latest.id

    def test_an_older_cause_noted_later_leaves_the_newer_one(self):
        """A retry naming an earlier cause does not displace a newer call."""
        contexts = CommandContexts()
        older = Context(id="01KC0000000000000000000000")
        newer = Context(id="01KC0000010000000000000000")
        contexts.note_origin(newer)
        contexts.note_origin(older)
        assert contexts.open().parent_id == newer.id

    def test_the_cause_is_consumed_by_the_cycle_that_answers_it(self):
        contexts = CommandContexts()
        contexts.note_origin(Context())
        contexts.open()
        assert contexts.open().parent_id is None

    def test_each_cycle_writes_under_a_context_of_its_own(self):
        contexts = CommandContexts()
        first, second = contexts.open(), contexts.open()
        assert first.id != second.id
        assert first in contexts
        assert second in contexts

    def test_an_unrelated_context_leaves_the_cause_for_the_next_cycle(self):
        contexts = CommandContexts()
        cause = Context()
        contexts.note_origin(cause)
        between = contexts.open_unrelated()
        assert between.parent_id is None
        assert between in contexts
        assert contexts.open().parent_id == cause.id

    def test_a_report_under_the_cycles_context_names_the_cause_it_answered(self):
        contexts = CommandContexts()
        cause = Context(user_id="a-user")
        contexts.note_origin(cause)
        cycle = contexts.open()

        contexts.note_origin(cycle)

        assert contexts.open().parent_id == cause.id

    def test_a_report_under_an_earlier_cycles_context_names_no_cause(self):
        contexts = CommandContexts()
        contexts.note_origin(Context(user_id="a-user"))
        earlier = contexts.open()
        contexts.open_unrelated()

        contexts.note_origin(earlier)

        assert contexts.open().parent_id is None

    def test_a_foreign_context_is_not_one_of_bts(self):
        contexts = CommandContexts()
        contexts.open()
        assert Context() not in contexts
        assert "not a context" not in contexts

    def test_only_the_latest_contexts_are_kept(self):
        contexts = CommandContexts()
        oldest = contexts.open()
        for _ in range(OWN_CONTEXT_MEMORY):
            contexts.open()
        assert oldest not in contexts


class TestIsOwnContext:
    def test_the_current_context_is_bts(self):
        current = Context()
        bt = ThermostatStandIn(context=current)
        assert is_own_context(bt, current)

    def test_an_earlier_cycles_context_is_bts(self):
        contexts = CommandContexts()
        earlier = contexts.open()
        bt = ThermostatStandIn(context=contexts.open(), command_contexts=contexts)
        assert is_own_context(bt, earlier)

    def test_a_foreign_context_is_not_bts(self):
        contexts = CommandContexts()
        bt = ThermostatStandIn(context=contexts.open(), command_contexts=contexts)
        assert not is_own_context(bt, Context())
